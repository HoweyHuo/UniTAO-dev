#!/usr/bin/env python3
"""通用的"数据包 -> Inventory"导入工具:不认识任何具体第三方系统,不发任何请求去第三方系统取数据——
只认一个本地目录(数据包),里面已经是第三方自己(或别的工具)落好的数据文件 + 它们自己的 schema。

设计背景:data_converter 的 mapping 只管"怎么把 source 数据的字段对应到 target(Inventory)的字段",
不管 source 数据是怎么来的——以前每接一个新的第三方数据源,都要照着 adopt_vm.py 的样子抄一遍整个
HTTP 请求 + CLI 参数的壳子(call/must/log/put_record/fetch_schema 这几个函数在 adopt_kvm_host.py/
adopt_vm.py/adopt_wg_vm.py 里逐字重复)。现在把"怎么拿到 source 数据"这件事整个挪出去,交给第三方
系统自己(或者给它写一个独立的小工具)按约定的目录格式落盘,这边只管读文件、转换、按依赖顺序写入
Inventory——新增一个第三方数据源不用再写 Python,只要第三方那边能按格式落一份数据包出来,加一份
mapping 文件就行。生成数据包这一步(怎么把 kvm_host 的 API 落成这个格式)留给对应的第三方系统自己做,
不是这个工具的职责。

数据包格式:

    <package>/
      manifest.json             {"params": {...所有 mapping 共用、不在 source 数据里的值...}}
      <source_type>/
        schema.json             这份 source 数据自己的 JSON Schema(标准 JSON Schema,供人看、也用来做
                                 轻量的版本漂移提醒;不强制按它校验数据内容)
        <instance_id>.json      实际数据,一个 source_type 下可以有多个实例(如多台 VM),
                                 文件名(去掉 .json)就是这个实例的 id

    source_type 下除了 schema.json,其余 *.json 文件都当成一个实例读取。

mapping 文件(在调用方指定的 --mappings-dir 下,原有的 source_type/target_type/operations 不变)
还要声明:
    "instance_param": "<name>"   这个 source_type 下每个实例文件的 id,注入到 ctx["param"] 时用的
                                  参数名(配合 operations 里已有的 {"op": "param", "param": "<name>", ...})
    "depends_on": ["<target_type>", ...]   这条记录(经 CMT)引用的其它 target_type,必须先导入;
                                            没有依赖就是 []

导入顺序按 depends_on 做拓扑排序;数据包里没有某个 mapping 对应的 source_type 文件夹时直接跳过这份
mapping(说明这次没打算导入这类数据,不是错误)。
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
import converter  # noqa: E402


def call(method, url, body=None, ok=(200, 201, 202, 204)):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status, text = resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode()
    try:
        payload = json.loads(text) if text else None
    except json.JSONDecodeError:
        payload = text
    return status, payload, status in ok


def must(method, url, body=None, ok=(200, 201, 202, 204)):
    status, payload, success = call(method, url, body, ok)
    if not success:
        raise SystemExit(f"{method} {url} -> {status}: {str(payload)[:400]}")
    return payload


def log(msg):
    print(msg, flush=True)


def put_record(ds, item_type, item_id, version, data):
    ds = ds.rstrip("/")
    must("PUT", f"{ds}/{item_type}/{item_id}",
         {"__id": item_id, "__type": item_type, "__ver": version, "data": data})
    log(f"wrote {item_type}/{item_id}")


def fetch_schema(ds, item_type):
    """实时拉取 target schema(DS 的 GET /{vDS}/schema/{type}),返回 schema 的 data(含 version/properties)。"""
    payload = must("GET", f"{ds.rstrip('/')}/schema/{item_type}")
    return payload["data"]


def load_mappings(mappings_dir):
    """加载目录下所有 *.json mapping 文件,按 target_type 建索引"""
    mappings = {}
    for fname in sorted(os.listdir(mappings_dir)):
        if not fname.endswith(".json"):
            continue
        with open(os.path.join(mappings_dir, fname)) as f:
            m = json.load(f)
        mappings[m["target_type"]] = m
    return mappings


def topo_order(mappings):
    """按 depends_on 把 mapping 的 target_type 排出导入顺序;有环直接报错"""
    order, visiting, visited = [], set(), set()

    def visit(t):
        if t in visited or t not in mappings:
            return
        if t in visiting:
            raise SystemExit(f"circular depends_on involving [{t}]")
        visiting.add(t)
        for dep in mappings[t].get("depends_on", []):
            visit(dep)
        visiting.discard(t)
        visited.add(t)
        order.append(t)

    for t in mappings:
        visit(t)
    return order


def check_source_version(mapping, source_dir):
    """source_dir/schema.json 存在、且自己声明了 version 时,跟 mapping 记的 source_schema_version 比对,
    对不上只提醒、不阻断(跟 converter.check_target_version 对 target 的态度一致)"""
    schema_path = os.path.join(source_dir, "schema.json")
    mapped_version = mapping.get("source_schema_version")
    if not mapped_version or not os.path.isfile(schema_path):
        return
    with open(schema_path) as f:
        live_version = (json.load(f) or {}).get("version")
    if live_version and live_version != mapped_version:
        log(f"warning: mapping for '{mapping['target_type']}' was written against source "
            f"'{mapping['source_type']}' schema version {mapped_version}, package has {live_version} — "
            f"mapping may need review")


def import_one(ds, package_dir, mapping):
    source_dir = os.path.join(package_dir, mapping["source_type"])
    if not os.path.isdir(source_dir):
        log(f"skip {mapping['target_type']}: package has no [{mapping['source_type']}] data")
        return

    manifest_path = os.path.join(package_dir, "manifest.json")
    base_params = {}
    if os.path.isfile(manifest_path):
        with open(manifest_path) as f:
            base_params = json.load(f).get("params", {})

    check_source_version(mapping, source_dir)
    schema = fetch_schema(ds, mapping["target_type"])
    drift = converter.check_target_version(mapping, schema["version"])
    if drift:
        log(f"warning: {drift}")

    instance_param = mapping.get("instance_param")
    for fname in sorted(os.listdir(source_dir)):
        if fname == "schema.json" or not fname.endswith(".json"):
            continue
        instance_id = fname[:-len(".json")]
        with open(os.path.join(source_dir, fname)) as f:
            instance_data = json.load(f)
        params = dict(base_params)
        if instance_param:
            params[instance_param] = instance_id
        ctx = {"source": instance_data, "param": params}
        data = converter.apply_mapping(ctx, mapping["operations"])
        errors = converter.validate_record(data, schema["properties"])
        if errors:
            raise SystemExit(
                f"generated {mapping['target_type']}/{instance_id} failed schema validation:\n  " + "\n  ".join(errors))
        put_record(ds, mapping["target_type"], instance_id, schema["version"], data)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--package", required=True, help="数据包目录(见本文件 docstring 的格式说明)")
    parser.add_argument("--mappings-dir", required=True, help="mapping 文件所在目录,如 ../kvm_host/mappings")
    parser.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8011/local")
    args = parser.parse_args()
    mappings = load_mappings(args.mappings_dir)
    for target_type in topo_order(mappings):
        import_one(args.ds, args.package, mappings[target_type])


if __name__ == "__main__":
    main()
