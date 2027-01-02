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

一对多展开("children"):一份 source 实例里嵌套的数组,如果数组的每个元素都要单独生成一条别的
target_type 记录、再把这些记录的 id 填回本记录的某个 CMT 数组字段(如 wg_vm_local 的 peer_configs
引用多条 wg_peer_config),在 mapping 里加:
    "children": [
        {
            "from": "<path>",        ctx 里取数组的路径,取不到(这份 source 没有这份数据)时跳过,
                                      父记录对应字段保持不写,不是错误;取到的不是数组才报错
            "target_type": "<type>", 生成的子记录类型,要在 --mappings-dir 下有自己的 mapping
                                      (用它的 operations,不需要 instance_param/depends_on)
            "id_template": "<tpl>",  子记录的 __id,用生成出来的子记录字段做 "{field}" 占位符
                                      (Python str.format,占位符必须是子记录自己 operations 产出的字段)
            "to": "<field>"          子记录 id 列表写回父记录的哪个字段
        }
    ]
子记录的 ctx 是 {"source": 数组元素, "param": 跟父记录同一份 params}——父记录 manifest 里的共享
参数、instance_param 对子记录同样可见。子记录按数组顺序先于父记录写入(父记录的 CMT 字段引用它们,
必须先存在),子记录各自也要经过 validate_record 校验。

默认导入 --mappings-dir 下的全部 mapping;传一个或多个 --type <target_type> 时,只导入这些
target_type 以及它们(递归)depends_on 到的类型,其余 mapping 忽略不跑。

缺字段兜底:apply_mapping 按 operations 跑完后,target schema 里要求的字段仍可能没填上(mapping
没声明这个字段的 operation、source 没这份数据、也没有对应的 param)。这种字段按 schema 是否必填
(properties 里 "required" 默认为 true,跟 converter.validate_record 的口径一致)分两条路径处理
(fill_missing_fields),而不是直接让 validate_record 报错中断:
    - 必填:交互式问人类要这个值(本工具就是手工导入工具,不是全自动流水线,中断问人是合理的)。
    - 非必填:现有 Inventory 记录(按同一个 __id)已经存在就保留它现有的值——Inventory 里的数据
      允许比这次导入算出来的多;不存在就留空,交给人后续直接去 Inventory 里补,不强行用空值覆盖。
这条规则同样适用于 children 展开出来的子记录。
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


def fetch_existing(ds, item_type, item_id):
    """查询这条记录现在 Inventory 里的 data,不存在返回 None;非 404 的失败直接中断(跟 must 一致)。"""
    status, payload, success = call("GET", f"{ds.rstrip('/')}/{item_type}/{item_id}")
    if status == 404:
        return None
    if not success:
        raise SystemExit(f"GET {ds}/{item_type}/{item_id} -> {status}: {str(payload)[:400]}")
    return payload.get("data", {})


def prompt_required(item_type, item_id, field_name, spec):
    """必填字段缺失时交互式问人类要这个值;按 schema 声明的类型尝试把输入的文本解析成对应类型
    (整数/浮点/布尔/array/object 当 JSON 解析,解析失败就原样当字符串),没声明类型就直接当字符串。"""
    expected_type = spec.get("type")
    hint = f" (type: {expected_type})" if expected_type else ""
    raw = input(f"[{item_type}/{item_id}] missing required field '{field_name}'{hint}, enter value: ")
    if expected_type in ("integer", "number", "boolean", "array", "object"):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass
    return raw


def fill_missing_fields(ds, item_type, item_id, data, properties):
    """apply_mapping(以及 children 展开)跑完后,target schema 要求的字段仍可能没填上——按字段是否
    必填分两条路径补上(设计背景见本文件模块 docstring「缺字段兜底」一节):必填交互式问人类;
    非必填则现存 Inventory 记录有就原样保留,没有就留空。就地修改并返回 data。"""
    existing, existing_loaded = None, False
    for field_name, spec in properties.items():
        if field_name in data:
            continue
        if spec.get("required", True):
            data[field_name] = prompt_required(item_type, item_id, field_name, spec)
            continue
        if not existing_loaded:
            existing = fetch_existing(ds, item_type, item_id)
            existing_loaded = True
        if existing and field_name in existing:
            data[field_name] = existing[field_name]
    return data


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


def topo_order(mappings, roots=None):
    """按 depends_on 把 mapping 的 target_type 排出导入顺序;有环直接报错。
    roots 非空时,只排这些 target_type 以及它们(递归)depends_on 到的类型,其余忽略;
    为 None(默认)时排 mappings 里的全部 target_type——跟以前的行为一致。"""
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

    for t in (mappings if roots is None else roots):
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


def expand_children(ds, ctx, params, child, child_mapping, child_schema):
    """按 mapping 的 children 展开:从 ctx 里按 child["from"] 取出数组,对每个元素单独套
    child_mapping["operations"] 生成一条 child["target_type"] 记录并 PUT(先于父记录,父记录的 CMT
    字段要引用这些 id,必须先存在)。数组路径取不到(这份 source 没有这份数据,如 wg_agent 从没
    上报过)时返回 None,父记录对应字段保持不写——跟其它缺失字段一样,不是错误;取到的不是数组
    才是配置错误,直接报错。"""
    try:
        items = converter.resolve_path(ctx, child["from"])
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(items, list):
        raise SystemExit(
            f"children [{child['target_type']}] 'from' path [{child['from']}] expected an array, "
            f"got {type(items).__name__}")

    generated_ids = []
    for item in items:
        item_ctx = {"source": item, "param": params}
        item_data = converter.apply_mapping(item_ctx, child_mapping["operations"])
        try:
            item_id = child["id_template"].format(**item_data)
        except KeyError as e:
            raise SystemExit(
                f"children id_template {child['id_template']!r} for [{child['target_type']}] references "
                f"missing field {e} in generated record")
        fill_missing_fields(ds, child["target_type"], item_id, item_data, child_schema["properties"])
        item_errors = converter.validate_record(item_data, child_schema["properties"])
        if item_errors:
            raise SystemExit(
                f"generated {child['target_type']} (child from [{child['from']}]) failed schema validation:\n  "
                + "\n  ".join(item_errors))
        put_record(ds, child["target_type"], item_id, child_schema["version"], item_data)
        generated_ids.append(item_id)
    return generated_ids


def import_one(ds, package_dir, mapping, mappings):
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

    children = mapping.get("children", [])
    child_schemas = {}
    for child in children:
        if child["target_type"] not in mappings:
            raise SystemExit(
                f"{mapping['target_type']}'s children references target_type [{child['target_type']}] "
                f"which has no mapping in --mappings-dir")
        child_schemas[child["target_type"]] = fetch_schema(ds, child["target_type"])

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

        for child in children:
            generated_ids = expand_children(
                ds, ctx, params, child, mappings[child["target_type"]], child_schemas[child["target_type"]])
            if generated_ids is not None:
                converter.set_path(data, child["to"], generated_ids)

        fill_missing_fields(ds, mapping["target_type"], instance_id, data, schema["properties"])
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
    parser.add_argument("--type", action="append", dest="types", metavar="TARGET_TYPE",
                         help="只导入这个 target_type 以及它 depends_on 的类型(可重复传多次指定多个);"
                              "不传则导入 mappings-dir 下全部 mapping(原来的行为)")
    args = parser.parse_args()
    mappings = load_mappings(args.mappings_dir)
    if args.types:
        missing = [t for t in args.types if t not in mappings]
        if missing:
            raise SystemExit(f"no mapping for target_type {missing} in {args.mappings_dir}")
    for target_type in topo_order(mappings, args.types):
        import_one(args.ds, args.package, mappings[target_type], mappings)


if __name__ == "__main__":
    main()
