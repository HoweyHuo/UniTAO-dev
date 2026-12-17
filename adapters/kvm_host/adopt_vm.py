#!/usr/bin/env python3
"""接手已存在、或不可由 Modeling 创建的 entity(第 7 步,plan/feature-resource/step7-draft.md,2026-12-17 维护者提出)。

独立工具,不经过任何 Modeling 角色(不是 REST 端点),只负责把一台已存在的物理 VM 转成 Inventory 记录——
登记库存 resource 不是这个工具的职责(已经有现成的执行程序/端点做这件事,见 plan/feature-resource/README.md
的 unitao-resource 一节:PUT /pool/{id}/item/{item})。

四条记录各自是一个独立的子命令,可以单独执行:

    unitao_kvm_vm   读 kvm_host 的 GET /api/v1/vms/{id},写这台 VM 的基本信息(cpu/memory/image/ip_address/...)
    wg_interface    读 kvm_host 的 GET /api/v1/vms/{id}/inventory/wireguard_network.json(VM 内 wg_agent
                    主动上传的 WireGuard 状态:公钥、监听端口),读不到(没运行 wg_agent/从未应用过配置)就报错退出
    wg_vm_local     不连 kvm_host,只是把上面两条记录的 id 拼成这条聚合记录(interface、vm 都指向同一个 id)
    wg_peer_config  读同一份 wireguard_network.json 里 data.network.peers 数组,按每个 peer 反向生成一条
                    wg_peer_config 记录(member/network_id 由调用方提供,client_id/wg_ip/public_key 取自 peer;
                    domain/port 只有 hub 场景才有,这里不填,留给 schema 的可选默认值)

三条记录用同一个 id(VM 在 kvm_host 里的名字)互相链接:

    wg_vm_local ──interface──> wg_interface
         │                          │
         └───────────vm─────────────┴──> unitao_kvm_vm

这个 id 只是占位值,不是最终的 vm_id(wg-vm-{site}@{vm_host});等这台 VM 真正接入某个 wg_network、第一次
制图施工时,wg_vm_local 的 build_policy 会用 MergeRecord 把三条记录都覆盖成最终值。wg_interface 与
wg_vm_local 的记录里引用了 unitao_kvm_vm 的 id,IS 会校验这个引用目标是否存在,所以三个子命令虽然各自独立,
仍需按 unitao_kvm_vm → wg_interface → wg_vm_local 的顺序先跑完前面的再跑后面的(重新执行某一条、顺序不对
重跑一次都没问题,PUT 本身是幂等的)。

已知限制(维护者已确认接受):wg_vm_local 下面真正对应物理 VM 的子节点(unitao_kvm_vm 这个 Model 节点,不要与
这里的 unitao_kvm_vm Inventory 记录混淆)没有认领机制,真正制图时它还是会自己生成一个新的 kvm_vm_id、在
kvm_host 上另建一台 VM,不会接管这里导入的那台。

用法:
    python3 adopt_vm.py unitao_kvm_vm --kvm-endpoint http://wg-kvm-sim:5000/kvm-main-01 \
        --kvm-vm-id legacy-vm-01 --vm-host kvm-main-01 --ds http://localhost:8001/local
    python3 adopt_vm.py wg_interface --kvm-endpoint http://wg-kvm-sim:5000/kvm-main-01 \
        --kvm-vm-id legacy-vm-01 --ds http://localhost:8001/local
    python3 adopt_vm.py wg_vm_local --vm-id legacy-vm-01 --ds http://localhost:8001/local
    python3 adopt_vm.py wg_peer_config --kvm-endpoint http://wg-kvm-sim:5000/kvm-main-01 \
        --kvm-vm-id legacy-vm-01 --member legacy-vm-01 --network-id wg-net-01 --ds http://localhost:8001/local

地址都是命令行参数直接传入,不连 MongoDB、不依赖任何 Modeling 角色的 environment 配置。
"""

import argparse
import json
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


def put_record(ds, item_type, item_id, version, data):
    ds = ds.rstrip("/")
    must("PUT", f"{ds}/{item_type}/{item_id}",
         {"__id": item_id, "__type": item_type, "__ver": version, "data": data})
    log(f"wrote {item_type}/{item_id}")


def split_cidr(cidr):
    """把 "192.168.10.50/24" 拆成 ("192.168.10.50", 24);没有 "/" 时前缀长度为 0"""
    if not cidr or "/" not in cidr:
        return cidr or "", 0
    ip, prefix = cidr.split("/", 1)
    try:
        return ip, int(prefix)
    except ValueError:
        return ip, 0


# ---------------------------------------------------------------- unitao_kvm_vm

def get_kvm_vm_info(kvm_endpoint, kvm_vm_id):
    """读 kvm_host 里这台 VM 的基本信息(GET /api/v1/vms/{id})"""
    payload = must("GET", f"{kvm_endpoint}/api/v1/vms/{kvm_vm_id}")
    data = payload["data"]
    request_json = data.get("request.json")
    if request_json is None:
        raise SystemExit(f"vm [{kvm_vm_id}] has no request.json")
    bridge = request_json.get("bridge", "")
    net_data = data.get(f"net-{bridge}.json") or {}
    vm_data = data.get(f"vm-{kvm_vm_id}.json") or {}
    ip_address, prefix_len = split_cidr(net_data.get("ip4"))
    return {
        "cpu": request_json.get("cpu"),
        "memory": (request_json.get("ramInGB") or 0) * 1024,
        "image": request_json.get("osImage"),
        "bridge": bridge,
        "ip_address": ip_address,
        "prefix_len": prefix_len,
        "gateway4": net_data.get("gateway4"),
        "state": vm_data.get("vmState"),
    }


def cmd_unitao_kvm_vm(args):
    vm = get_kvm_vm_info(args.kvm_endpoint, args.kvm_vm_id)
    data = {
        "vm_id": args.kvm_vm_id, "kvm_vm_id": args.kvm_vm_id, "vm_host": args.vm_host,
        "cpu": vm["cpu"], "memory": vm["memory"], "image": vm["image"], "ip_address": vm["ip_address"],
        "state": vm["state"], "kvm_endpoint": args.kvm_endpoint, "bridge": vm["bridge"],
        "gateway4": vm["gateway4"], "prefix_len": vm["prefix_len"], "desired_state": "present",
    }
    put_record(args.ds, "unitao_kvm_vm", args.kvm_vm_id, "0.0.3", data)


# ---------------------------------------------------------------- wg_interface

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


def get_kvm_vm_wireguard_config(kvm_endpoint, kvm_vm_id):
    content_data = get_kvm_vm_wireguard_content(kvm_endpoint, kvm_vm_id)
    assigned_ip, _ = split_cidr((content_data.get("network") or {}).get("assigned_ip"))
    return {
        "public_key": (content_data.get("public_keys") or {}).get("primary", ""),
        "assigned_ip": assigned_ip,
        "listen_port": (content_data.get("network") or {}).get("listen_port", 0),
    }


def cmd_wg_interface(args):
    wg = get_kvm_vm_wireguard_config(args.kvm_endpoint, args.kvm_vm_id)
    data = {
        "vm_id": args.kvm_vm_id, "vm": args.kvm_vm_id,
        "network": {"assigned_ip": wg["assigned_ip"], "listen_port": wg["listen_port"]},
        "status": {"public_key": wg["public_key"]},
        "peer_configs": [],
    }
    put_record(args.ds, "wg_interface", args.kvm_vm_id, "0.0.3", data)


# ---------------------------------------------------------------- wg_vm_local

def cmd_wg_vm_local(args):
    """不连 kvm_host:只是把 unitao_kvm_vm / wg_interface 的 id 拼成这条聚合记录"""
    data = {"vm_id": args.vm_id, "interface": args.vm_id, "vm": args.vm_id, "peer_configs": []}
    put_record(args.ds, "wg_vm_local", args.vm_id, "0.0.1", data)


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

    p1 = sub.add_parser("unitao_kvm_vm", help="读 kvm_host 的 VM 基本信息,写 unitao_kvm_vm 记录")
    p1.add_argument("--kvm-endpoint", required=True, help="kvm_host 的地址,如 http://wg-kvm-sim:5000/kvm-main-01")
    p1.add_argument("--kvm-vm-id", required=True, help="VM 在 kvm_host 里真实的名字,同时作为这条记录的占位 id")
    p1.add_argument("--vm-host", required=True, help="这台物理宿主(写入记录的 vm_host 字段)")
    p1.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8001/local")
    p1.set_defaults(func=cmd_unitao_kvm_vm)

    p2 = sub.add_parser("wg_interface", help="读 kvm_host 的 WireGuard 状态,写 wg_interface 记录")
    p2.add_argument("--kvm-endpoint", required=True, help="kvm_host 的地址,如 http://wg-kvm-sim:5000/kvm-main-01")
    p2.add_argument("--kvm-vm-id", required=True, help="VM 在 kvm_host 里真实的名字,同时作为这条记录的占位 id")
    p2.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8001/local")
    p2.set_defaults(func=cmd_wg_interface)

    p3 = sub.add_parser("wg_vm_local", help="不连 kvm_host,把前两条记录的 id 拼成聚合记录")
    p3.add_argument("--vm-id", required=True, help="这台 VM 的占位 id(与 unitao_kvm_vm/wg_interface 用的一致)")
    p3.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8001/local")
    p3.set_defaults(func=cmd_wg_vm_local)

    p4 = sub.add_parser("wg_peer_config", help="读 kvm_host 的 WireGuard peers,按每个 peer 写一条 wg_peer_config 记录")
    p4.add_argument("--kvm-endpoint", required=True, help="kvm_host 的地址,如 http://wg-kvm-sim:5000/kvm-main-01")
    p4.add_argument("--kvm-vm-id", required=True, help="VM 在 kvm_host 里真实的名字")
    p4.add_argument("--member", required=True, help="本端成员 id(site id 或设备名)")
    p4.add_argument("--network-id", required=True, help="所属网络的 id")
    p4.add_argument("--ds", required=True, help="本地 vDS 的地址,如 http://localhost:8001/local")
    p4.set_defaults(func=cmd_wg_peer_config)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
