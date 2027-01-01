#!/usr/bin/env python3
"""示例:把 kvm_host(UniTao-KVM)自己的 REST API 导出成一份 `data_converter/import_package.py`
能读的"数据包"目录——这是"Part 1"(见 `adapters/README.md` "定位"一节:按模板生成外部数据和它们的
schema)的参考实现,给其它第三方数据源接入 UniTAO 时照着写自己的导出工具用。

这个脚本只关心"怎么从 kvm_host 的 API 里拿到数据、按约定格式落盘",不关心这些数据最终怎么变成
Inventory 记录——那是 `data_converter`(Part 2)的事,跟这个脚本没有任何耦合:kvm_host 的数据格式
变了,改的是这边;Inventory 的 schema 变了,改的是 `mappings/*.json`,两边互不牵连。

产出的数据包结构(与 `../data_converter/README.md` "数据包" 一节一致):

    <out>/
      manifest.json       {"params": {"kvm_endpoint": ..., "vm_host": ..., "kvm_host_id": ...}}
                           这三个值是 kvm_host.json / unitao_kvm_vm.json 两份 mapping 共用的参数,
                           不在任何一条 source 数据里,所以放在包顶层的 manifest 而不是某个实例文件里。
      kvm_host.info/
        schema.json        GET /api/v1/schema/data/info(取不到就跳过,不阻断导出)
        <name>.json         GET /api/v1/info 的 data,文件名(= --name)就是这条 kvm_host 记录的 id
      kvm_host.vms/
        schema.json        GET /api/v1/schema/data/vms
        <vm-id>.json        GET /api/v1/vms/<vm-id> 的 data,文件名就是这条 unitao_kvm_vm 记录的 id

    每台 VM 自己的 `inventory` 字段(kvm_host 透传、VM 内部代理自己写的文件,比如 wireguard 场景的
    网络状态)原样写进 `<vm-id>.json`,不做任何改写或拆分——那份数据如果自带了跟 kvm_host 无关的
    独立 schema,会以 `{"schema": ..., "data": ...}` 的形式直接嵌在它自己所在的位置,这个导出脚本
    不需要、也不应该去理解或重新包装它("schema 伴生"原则,见 `../data_converter/README.md`)。

用法:
    python3 unitao_kvm_export.py --kvm-endpoint http://wg-kvm-sim:5000/kvm-main-01 \
        --name kvm-main-01 --out /tmp/kvm-main-01-package

    # 只导出指定的几台 VM,而不是这台宿主上的全部 VM:
    python3 unitao_kvm_export.py --kvm-endpoint http://wg-kvm-sim:5000/kvm-main-01 \
        --name kvm-main-01 --vm legacy-vm-01 --vm legacy-vm-02 --out /tmp/kvm-main-01-package

落好包之后,交给 import_package.py 导入:
    python3 ../data_converter/import_package.py --package /tmp/kvm-main-01-package \
        --mappings-dir mappings --ds http://localhost:8011/local

地址都是命令行参数直接传入,不连 MongoDB、不依赖任何 Modeling 角色的 environment 配置。
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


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


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def export_schema(endpoint, resource, dest_dir):
    """落盘 GET /api/v1/schema/data/<resource> 到 <dest_dir>/schema.json;这个 resource 没有
    data.schema.json(404)时只警告、不阻断导出——schema.json 是给人看、辅助版本漂移提醒用的,
    不是数据包的必需品(见 import_package.py 的 check_source_version)。"""
    status, payload, ok = call("GET", f"{endpoint}/api/v1/schema/data/{resource}")
    if not ok:
        log(f"warning: no schema for resource [{resource}] ({status}), package will have no schema.json under it")
        return
    write_json(os.path.join(dest_dir, "schema.json"), payload["data"])


def export_info(endpoint, name, package_dir):
    info = must("GET", f"{endpoint}/api/v1/info")["data"]
    dest_dir = os.path.join(package_dir, "kvm_host.info")
    export_schema(endpoint, "info", dest_dir)
    write_json(os.path.join(dest_dir, f"{name}.json"), info)
    return info


def list_vm_ids(endpoint):
    vms = must("GET", f"{endpoint}/api/v1/vms")["data"]["vms"]
    return [v["name"] for v in vms]


def export_vms(endpoint, package_dir, vm_ids):
    dest_dir = os.path.join(package_dir, "kvm_host.vms")
    export_schema(endpoint, "vms", dest_dir)
    for vm_id in vm_ids:
        vm_data = must("GET", f"{endpoint}/api/v1/vms/{vm_id}")["data"]
        write_json(os.path.join(dest_dir, f"{vm_id}.json"), vm_data)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kvm-endpoint", required=True, help="kvm_host 的地址,如 http://wg-kvm-sim:5000/kvm-main-01")
    parser.add_argument("--name", required=True,
                         help="这台宿主在数据包里的 id(kvm_host.info/<name>.json),同时作为 kvm_host_id 写进 "
                              "manifest,给同一个包里的 unitao_kvm_vm 记录做 CMT 引用")
    parser.add_argument("--vm-host", help="写进 manifest 的 vm_host 参数,默认同 --name")
    parser.add_argument("--vm", action="append", help="只导出指定的 VM(可重复);不传则导出这台宿主上的全部 VM")
    parser.add_argument("--out", required=True, help="数据包输出目录")
    args = parser.parse_args()

    endpoint = args.kvm_endpoint.rstrip("/")
    info = export_info(endpoint, args.name, args.out)
    vm_ids = args.vm if args.vm else list_vm_ids(endpoint)
    export_vms(endpoint, args.out, vm_ids)

    # hostApiUrl 没配置时是 null;不把 null 喂给 kvm_endpoint(非 nullable),退回调用方实际访问这台
    # 主机用的地址——跟 adopt_kvm_host.py 的取法一致,而且这里是 kvm_host.json 和 unitao_kvm_vm.json
    # 共用的同一个值,两条记录的 kvm_endpoint 天然保持一致(adopt_vm.py 单独跑时反而没有这层保证)。
    kvm_endpoint = info.get("hostApiUrl") or endpoint
    manifest = {"params": {
        "kvm_endpoint": kvm_endpoint,
        "vm_host": args.vm_host or args.name,
        "kvm_host_id": args.name,
    }}
    write_json(os.path.join(args.out, "manifest.json"), manifest)
    log(f"wrote package to {args.out} ({len(vm_ids)} vm(s): {', '.join(vm_ids) if vm_ids else '(none)'})")


if __name__ == "__main__":
    main()
