#!/usr/bin/env python3
"""接手已存在、或不可由 Modeling 创建的物理 VM(第 7 步,plan/feature-resource/step7-draft.md,
2026-12-17 维护者提出),转成一条 unitao_kvm_vm Inventory 记录。

独立工具,不经过任何 Modeling 角色(不是 REST 端点)——登记库存 resource 不是这个工具的职责(已经有现成的
执行程序/端点做这件事,见 plan/feature-resource/README.md 的 unitao-resource 一节:
PUT /pool/{id}/item/{item})。

只做这一件事:读 kvm_host 的 GET /api/v1/vms/{id},写这台 VM 的基本信息(cpu/memory/image/ip_address/...)
成 unitao_kvm_vm 记录。字段映射规则是声明式的,放在 mappings/unitao_kvm_vm.json(改映射不用改代码);
target schema(字段、__ver)实时从 --ds 拉取,不写死版本号。转换引擎本身在 ../data_converter/(不认识任何
具体 data_type,给以后新增数据源复用)。

认领到的这台 VM 如果要接入某个 wireguard 网络(wg_interface / wg_vm_local / wg_peer_config 三条记录),
接着跑同目录下的 adopt_wg_vm.py——它需要这里先写出的 unitao_kvm_vm 记录已经存在(IS 会校验引用是否存在)。

用法:
    python3 adopt_vm.py --kvm-endpoint http://wg-kvm-sim:5000/kvm-main-01 \
        --kvm-vm-id legacy-vm-01 --vm-host kvm-main-01 --ds http://localhost:8001/local \
        [--kvm-host-id kvm-main-01]

--kvm-host-id 可选:这台物理宿主的 kvm_host Inventory 记录 id(同一个 --ds 下,须已用 adopt_kvm_host.py
写过),写入 unitao_kvm_vm 的 kvm_host_id 字段(CMT 引用,见该 schema 属性的 contentMediaType);
不传就不写这个字段(字段本身 required:false),保持跟没有这个参数时一样的行为。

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
    """实时拉取 target schema(DS 的 GET /{vDS}/schema/{type}),返回 schema 的 data(含 version/properties)。
    不缓存、不写死版本号:schema 升级后这里自动拿到新版本,PUT 时的 __ver 也跟着变。"""
    payload = must("GET", f"{ds.rstrip('/')}/schema/{item_type}")
    return payload["data"]


def load_mapping(item_type):
    """加载 adapters/kvm_host/mappings/{item_type}.json;见 converter.py 顶部 docstring 里的文件结构"""
    with open(os.path.join(MAPPINGS_DIR, f"{item_type}.json")) as f:
        return json.load(f)


def cmd_unitao_kvm_vm(args):
    """source schema:kvm_host 的 GET /api/v1/vms/{id}(managedVmResponse,UniTao-KVM 自己在
    /api/v1/schema/data 实时暴露,这里按约定路径读取,不强依赖该端点存在)。
    target schema:实时从 target DS 拉取 unitao_kvm_vm 的 schema,字段映射规则不认识 kvm_host 返回的
    具体结构,只是按 mappings/unitao_kvm_vm.json 里的路径去取;kvm_host 的数据格式变了,改这份
    mapping 文件就行,不用改这段代码。"""
    vm_data = must("GET", f"{args.kvm_endpoint}/api/v1/vms/{args.kvm_vm_id}")["data"]
    schema = fetch_schema(args.ds, "unitao_kvm_vm")
    mapping = load_mapping("unitao_kvm_vm")
    drift = converter.check_target_version(mapping, schema["version"])
    if drift:
        log(f"warning: {drift}")
    params = {"kvm_vm_id": args.kvm_vm_id, "vm_host": args.vm_host, "kvm_endpoint": args.kvm_endpoint}
    if args.kvm_host_id:
        params["kvm_host_id"] = args.kvm_host_id
    ctx = {"source": vm_data, "param": params}
    data = converter.apply_mapping(ctx, mapping["operations"])
    errors = converter.validate_record(data, schema["properties"])
    if errors:
        raise SystemExit("generated unitao_kvm_vm record failed schema validation:\n  " + "\n  ".join(errors))
    put_record(args.ds, "unitao_kvm_vm", args.kvm_vm_id, schema["version"], data)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kvm-endpoint", required=True, help="kvm_host 的地址,如 http://wg-kvm-sim:5000/kvm-main-01")
    parser.add_argument("--kvm-vm-id", required=True, help="VM 在 kvm_host 里真实的名字,同时作为这条记录的占位 id")
    parser.add_argument("--vm-host", required=True, help="这台物理宿主(写入记录的 vm_host 字段)")
    parser.add_argument("--kvm-host-id", help="这台物理宿主的 kvm_host Inventory 记录 id(可选,CMT 引用)")
    parser.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8001/local")
    args = parser.parse_args()
    cmd_unitao_kvm_vm(args)


if __name__ == "__main__":
    main()
