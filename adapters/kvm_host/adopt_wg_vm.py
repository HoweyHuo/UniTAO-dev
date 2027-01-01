#!/usr/bin/env python3
"""在 adopt_vm.py 认领出一台 unitao_kvm_vm 记录之后,接着把这台 VM 接入 wireguard_network 场景——
写 wg_vm_local / wg_peer_config 两条 Inventory 记录。

独立工具,不经过任何 Modeling 角色(不是 REST 端点)。两条记录各自是一个独立的子命令,可以单独执行:

    wg_vm_local     读 kvm_host 的 GET /api/v1/vms/{id}(跟 adopt_vm.py 认领 unitao_kvm_vm 用的同一个
                    端点),取其中 inventory/wireguard_network.json(VM 内 wg_agent 主动上传的 WireGuard
                    状态:公钥、隧道地址、监听端口)。字段映射是声明式的,放在
                    mappings/wg_vm_local.json(改映射不用改代码),target schema 实时从 --ds 拉取。
                    wg_agent 从未上传过这份数据时,相应字段缺省为可选(schema 里都是 required:false),
                    不阻断这条记录写入。
    wg_peer_config  读同一份 wireguard_network.json 里 data.network.peers 数组,按每个 peer 反向生成一条
                    wg_peer_config 记录(member/network_id 由调用方提供,client_id/wg_ip/public_key 取自 peer;
                    domain/port 只有 hub 场景才有,这里不填,留给 schema 的可选默认值)

两条记录用同一个 id(VM 在 kvm_host 里的名字,与 adopt_vm.py 的 --kvm-vm-id 一致)互相链接:

    wg_vm_local ──vm──> unitao_kvm_vm(adopt_vm.py 写的,必须已存在)

0.0.2(2027-01-01):wg_vm_local 的 target schema 升到 0.0.2 后并掉了原来单独的 wg_interface 记录
类型——assigned_ip/listen_port/public_key 这几个原来嵌在 wg_interface.network/status 对象下的字段,
拍平成 wg_vm_local 自己的顶层字段,这里的 wg_interface 子命令也跟着删掉,字段映射一并迁移到
../data_converter/ 的声明式引擎(mappings/wg_vm_local.json)。wg_peer_config 需要按 peer 数组
一对多展开出多条记录,data_converter 目前只做单向映射、不支持这种展开(见其 README.md"已知限制"),
所以还是旧的硬编码写法。

这个 id 只是占位值,不是最终的 vm_id(wg-vm-{site}@{vm_host});等这台 VM 真正接入某个 wg_network、第一次
制图施工时,wg_vm_local 的 build_policy 会用 MergeRecord 把这条记录覆盖成最终值。wg_vm_local 的记录里
引用了 unitao_kvm_vm 的 id,IS 会校验这个引用目标是否存在,所以必须先跑完 adopt_vm.py(重新执行一次、
顺序不对重跑一次都没问题,PUT 本身是幂等的)。

已知限制(维护者已确认接受):wg_vm_local 下面真正对应物理 VM 的子节点(unitao_kvm_vm 这个 Model 节点,不要与
这里的 unitao_kvm_vm Inventory 记录混淆)没有认领机制,真正制图时它还是会自己生成一个新的 kvm_vm_id、在
kvm_host 上另建一台 VM,不会接管这里导入的那台。

用法(接着上面 adopt_vm.py 的例子跑):
    python3 adopt_wg_vm.py wg_vm_local --kvm-endpoint http://wg-kvm-sim:5000/kvm-main-01 \
        --kvm-vm-id legacy-vm-01 --ds http://localhost:8001/local
    python3 adopt_wg_vm.py wg_peer_config --kvm-endpoint http://wg-kvm-sim:5000/kvm-main-01 \
        --kvm-vm-id legacy-vm-01 --member legacy-vm-01 --network-id wg-net-01 --ds http://localhost:8001/local

地址都是命令行参数直接传入,不连 MongoDB、不依赖任何 Modeling 角色的 environment 配置。
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from adopt_vm import call, must, log, put_record, fetch_schema, load_mapping  # noqa: E402  同目录,复用小型 HTTP helper,避免重复定义

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "data_converter"))
import converter  # noqa: E402

split_cidr = converter.split_cidr


# ---------------------------------------------------------------- wg_vm_local

def get_kvm_vm_wireguard_content(kvm_endpoint, kvm_vm_id):
    """读这台 VM 的 wireguard_network.json(VM 内 wg_agent 主动上传的应用层状态);
    没有运行 wg_agent、从未应用过配置时 404,直接报错,不编造"""
    status, payload, ok = call("GET", f"{kvm_endpoint}/api/v1/vms/{kvm_vm_id}/inventory/wireguard_network.json")
    if not ok:
        raise SystemExit(
            f"vm [{kvm_vm_id}] has no WireGuard state (not running wg_agent / never applied a config?): "
            f"{status}: {str(payload)[:400]}"
        )
    return payload["data"]["content"]["data"]


def cmd_wg_vm_local(args):
    """source:kvm_host 的 GET /api/v1/vms/{id}——跟 adopt_vm.py 的 unitao_kvm_vm 同一份数据,
    这里只取其中 inventory/wireguard_network.json。字段映射规则不认识这份数据的具体结构,只是按
    mappings/wg_vm_local.json 里的路径去取;kvm_host 的数据格式变了,改这份 mapping 文件就行。"""
    vm_data = must("GET", f"{args.kvm_endpoint}/api/v1/vms/{args.kvm_vm_id}")["data"]
    schema = fetch_schema(args.ds, "wg_vm_local")
    mapping = load_mapping("wg_vm_local")
    drift = converter.check_target_version(mapping, schema["version"])
    if drift:
        log(f"warning: {drift}")
    ctx = {"source": vm_data, "param": {"kvm_vm_id": args.kvm_vm_id}}
    data = converter.apply_mapping(ctx, mapping["operations"])
    errors = converter.validate_record(data, schema["properties"])
    if errors:
        raise SystemExit("generated wg_vm_local record failed schema validation:\n  " + "\n  ".join(errors))
    put_record(args.ds, "wg_vm_local", args.kvm_vm_id, schema["version"], data)


# ------------------------------------------------------------- wg_peer_config

def get_kvm_vm_wireguard_peers(kvm_endpoint, kvm_vm_id):
    content_data = get_kvm_vm_wireguard_content(kvm_endpoint, kvm_vm_id)
    return (content_data.get("network") or {}).get("peers") or []


def cmd_wg_peer_config(args):
    """不做跨实体协调:peers 数组本来就在这台 VM 自己的 wireguard_network.json 里,
    member/network_id 是调用方视角的信息(VM 数据里没有),由命令行传入"""
    peers = get_kvm_vm_wireguard_peers(args.kvm_endpoint, args.kvm_vm_id)
    if not peers:
        raise SystemExit(f"vm [{args.kvm_vm_id}] has no WireGuard peers in wireguard_network.json")
    for peer in peers:
        client_id = peer["id"]
        wg_ip, _ = split_cidr(peer.get("ip", ""))
        data = {
            "member": args.member, "network_id": args.network_id, "client_id": client_id,
            "wg_ip": wg_ip, "public_key": peer.get("publicKey", ""),
        }
        put_record(args.ds, "wg_peer_config", f"wg-peer-{args.member}-{client_id}", "0.0.1", data)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="scene", required=True)

    p2 = sub.add_parser("wg_vm_local", help="读 kvm_host 的 WireGuard 状态,写 wg_vm_local 记录")
    p2.add_argument("--kvm-endpoint", required=True, help="kvm_host 的地址,如 http://wg-kvm-sim:5000/kvm-main-01")
    p2.add_argument("--kvm-vm-id", required=True, help="VM 在 kvm_host 里真实的名字,同时作为这条记录的占位 id")
    p2.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8001/local")
    p2.set_defaults(func=cmd_wg_vm_local)

    p3 = sub.add_parser("wg_peer_config", help="读 kvm_host 的 WireGuard peers,按每个 peer 写一条 wg_peer_config 记录")
    p3.add_argument("--kvm-endpoint", required=True, help="kvm_host 的地址,如 http://wg-kvm-sim:5000/kvm-main-01")
    p3.add_argument("--kvm-vm-id", required=True, help="VM 在 kvm_host 里真实的名字")
    p3.add_argument("--member", required=True, help="本端成员 id(site id 或设备名)")
    p3.add_argument("--network-id", required=True, help="所属网络的 id")
    p3.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8001/local")
    p3.set_defaults(func=cmd_wg_peer_config)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
