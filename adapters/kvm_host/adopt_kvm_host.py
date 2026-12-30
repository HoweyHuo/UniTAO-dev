#!/usr/bin/env python3
"""把 kvm_host 自己的身份信息(GET /api/v1/info)转成一条 kvm_host Inventory 记录。

独立工具,跟 adopt_vm.py 同一个套路:source 数据来自 kvm_host 的 GET /api/v1/info,字段映射是
声明式的(mappings/kvm_host.json,data_converter 用),target schema 实时从 --ds 拉取。转换引擎
在 ../data_converter/(不认识任何具体 data_type,给以后新增数据源复用)。

背景:`kvm_host` 这个 Inventory 类型(R69 接管场景新增,UniTao-Modeling 仓库
plan/real-scenarios/wireguard_network_deploy_sim.md 第 8 节)原来的字段
(vm_host/kvm_endpoint/bridge/gateway4/prefix_len)来自"vm_host 资源条目的附加属性"那套手工维护的
静态数据,跟任何一台真实 kvm_host 没有活的对应关系。UniTao-KVM 新增 GET /api/v1/info(+
GET /api/v1/info/schema,2026-12-30)后,这台主机的身份信息(hostname/hostApiUrl 等)第一次有了
可以实时读取的来源,这个脚本把它接上,免得这条记录只能靠手工 PUT。

已知限制:GET /api/v1/info 本身没有 bridge/gateway4/prefix_len 这三个"这台宿主上 VM 默认用什么网络
参数"的标准字段——这些是 Modeling 这边的概念,不是 kvm_host 的。这里假设运维如果想让某台 kvm_host
参与这个转换时带上这三个值,会把它们作为 identity 的扩展字段加进 info.json/schema_info.json(key
跟 kvm_host Inventory schema 同名:bridge/gateway4/prefix_len,真实 kvm_host 的 identity 本来就是
"加字段不用改代码"的 additionalProperties:true 对象);没有扩展这几个字段时,转换出来的记录就没有
这三个可选字段(kvm_host schema 里它们都是 required:false),不是错误。

用法:
    python3 adopt_kvm_host.py --kvm-endpoint http://wg-kvm-sim:5000/kvm-tty-01 \
        --name kvm-tty-01 --ds http://localhost:8011/local

地址都是命令行参数直接传入,不连 MongoDB、不依赖任何 Modeling 角色的 environment 配置。
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "data_converter"))
import converter  # noqa: E402

MAPPINGS_DIR = os.path.join(os.path.dirname(__file__), "mappings")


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


def load_mapping(item_type):
    with open(os.path.join(MAPPINGS_DIR, f"{item_type}.json")) as f:
        return json.load(f)


def cmd_kvm_host(args):
    info = must("GET", f"{args.kvm_endpoint}/api/v1/info")["data"]
    schema = fetch_schema(args.ds, "kvm_host")
    mapping = load_mapping("kvm_host")
    drift = converter.check_target_version(mapping, schema["version"])
    if drift:
        log(f"warning: {drift}")
    # hostApiUrl 没配置时是 null;不把 null 喂给 kvm_endpoint(非 nullable),退回调用方实际访问这台主机用的地址
    kvm_endpoint = info.get("hostApiUrl") or args.kvm_endpoint
    ctx = {"source": info, "param": {"name": args.name, "kvm_endpoint": kvm_endpoint}}
    data = converter.apply_mapping(ctx, mapping["operations"])
    errors = converter.validate_record(data, schema["properties"])
    if errors:
        raise SystemExit("generated kvm_host record failed schema validation:\n  " + "\n  ".join(errors))
    put_record(args.ds, "kvm_host", args.name, schema["version"], data)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kvm-endpoint", required=True, help="kvm_host 的地址,如 http://wg-kvm-sim:5000/kvm-tty-01")
    parser.add_argument("--name", required=True, help="这条 kvm_host 记录的 id(同时写入记录的 name 字段)")
    parser.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8011/local")
    args = parser.parse_args()
    cmd_kvm_host(args)


if __name__ == "__main__":
    main()
