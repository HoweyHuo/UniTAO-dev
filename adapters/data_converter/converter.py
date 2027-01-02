#!/usr/bin/env python3
"""通用的 source -> Inventory data_type 转换引擎。

不认识任何具体 data_type。调用方(各 adapter)提供:
  - source 数据(已经是 dict,调用方自己去读外部系统)
  - param:不在 source 里、由调用方(通常是命令行参数)提供的值,如目标记录的 id、外部系统的地址
  - mapping:一份声明式的 operations 列表,描述 source/param -> 目标 data_type 字段 的映射
  - target schema 的 properties(调用方自己从 Data Service / Inventory Service 的
    `GET /schema/{type}` 实时拉取,见 import_package.py 的 fetch_schema 用法;
    本模块不发任何网络请求)

把 source 数据改成别的形状不需要改代码,改 mapping 的 JSON 文件就行;target schema 升级后字段
required/type 变化,也是重新拉取 schema 后自动生效,不用改 mapping。

Path 语法(resolve_path):"/" 分隔的多段路径,在 {"source": ..., "param": ...} 这个统一的 context
上取值,如 "source/request.json/cpu"、"param/kvm_vm_id"。某一段里可以写 "{other/path}" 做一层间接
引用(段内先把 {...} 换成 resolve_path 另算出来的值,再按普通字符串当 key/下标用),如
"source/net-{source/request.json/bridge}.json/gateway4" 表示:先算出 bridge 的值(如 "br0"),
拼成字符串 key "net-br0.json",再去 source 里取。只支持一层间接,{...} 内部不能再嵌 {...}。

mapping operations,每条一个 dict,必有 "op" 与 "to"(目标字段路径,同样 "/" 分隔,支持嵌套写
"network/assigned_ip"):
  {"op": "set", "to": "...", "value": <字面量>}            常量
  {"op": "param", "to": "...", "param": "<name>"}          取 param 里的值
  {"op": "copy", "to": "...", "from": "<path>"}            按 path 从 context 取值原样搬过去
  {"op": "transform", "to": "...", "from": "<path>", "func": "<name>"}  取值后经 TRANSFORMS[name] 处理

copy/transform 的 from 路径在 context 里找不到(缺字段、kvm_host 还没上传这份数据等)时,
这条 operation 直接跳过、不写目标字段 —— 缺的是不是必填,不在这里判断,这里不重复定义"必填"
的概念。调用方(import_package.py 的 fill_missing_fields)在 apply_mapping 跑完后按 target
schema 补一轮:必填的交互式问人类,非必填的从现存 Inventory 记录继承或留空,最后才是
validate_record 兜底校验。取到的值是 None(source 显式存了 null)时按同一个规则处理,也跳过
不写——源头通常拿 null 表示"尚未设置"(如 wg_agent 上报的 listen_port),跟"没这个字段"是
一回事。

mapping 文件(各 adapter 的 mappings/*.json)整份是一个 dict,除了 "operations" 以外还记录这份映射
是按哪个 source/target schema 版本写的,供人工复查、也供 check_target_version 在版本漂移时提醒:
  {
    "source_type": "...", "source_schema_version": "...",   纯文档,source 没有活的 schema 可比对时
                                                              (如本例的 kvm_host)只是留给人看
    "target_type": "...", "target_schema_version": "...",   跟实时拉到的 target schema 版本比对
    "operations": [...]
  }
"""

import re

TRANSFORMS = {
    "gb_to_mb": lambda v: v * 1024,
    "cidr_ip": lambda v: split_cidr(v)[0],
    "cidr_prefix": lambda v: split_cidr(v)[1],
}

_TYPE_CHECKS = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}


def split_cidr(cidr):
    """把 "192.168.10.50/24" 拆成 ("192.168.10.50", 24);没有 "/" 时前缀长度为 0"""
    if not cidr or "/" not in cidr:
        return cidr or "", 0
    ip, prefix = cidr.split("/", 1)
    try:
        return ip, int(prefix)
    except ValueError:
        return ip, 0


def _split_path(path):
    """按 "/" 分段,"{...}" 内部的 "/" 不算分隔符(里面是另一条完整路径)"""
    segments, current, depth = [], [], 0
    for ch in path:
        if ch == "{":
            depth += 1
            current.append(ch)
        elif ch == "}":
            depth -= 1
            current.append(ch)
        elif ch == "/" and depth == 0:
            segments.append("".join(current))
            current = []
        else:
            current.append(ch)
    segments.append("".join(current))
    return segments


def resolve_path(ctx, path):
    """按 "/" 分段在 ctx 上取值,段内 "{...}" 先递归解析成字符串再拼进该段。取不到就抛 KeyError。"""
    node = ctx
    for raw_segment in _split_path(path):
        segment = re.sub(r"\{([^{}]+)\}", lambda m: str(resolve_path(ctx, m.group(1))), raw_segment)
        if isinstance(node, dict):
            if segment not in node:
                raise KeyError(path)
            node = node[segment]
        elif isinstance(node, list):
            node = node[int(segment)]
        else:
            raise KeyError(path)
    return node


def set_path(out, path, value):
    node = out
    segments = path.split("/")
    for segment in segments[:-1]:
        node = node.setdefault(segment, {})
    node[segments[-1]] = value


def apply_mapping(ctx, operations):
    """按 mapping 的 operations 顺序构造并返回目标记录的 data(不含信封字段)"""
    out = {}
    for op in operations:
        kind = op["op"]
        if kind == "set":
            value = op["value"]
        elif kind == "param":
            params = ctx.get("param", {})
            if op["param"] not in params:
                continue
            value = params[op["param"]]
        elif kind in ("copy", "transform"):
            try:
                value = resolve_path(ctx, op["from"])
            except (KeyError, IndexError, TypeError):
                continue
            if value is None:
                # source 显式存了 null,跟取不到一样跳过——这类来源(如 wg_agent 上报的
                # listen_port)自己的惯例就是拿 null 表示"尚未设置",不是"值为 null"。
                continue
            if kind == "transform":
                value = TRANSFORMS[op["func"]](value)
        else:
            raise ValueError(f"unknown mapping op {kind!r}")
        set_path(out, op["to"], value)
    return out


def check_target_version(mapping, live_version):
    """mapping(convert_record 读到的整份 mapping dict)里记的 target_schema_version 跟实时拉到的
    live_version 对不上,返回一句提醒文字;对得上返回 None。只是提醒 mapping 可能要跟着 schema 的改动
    复查一遍,不是硬校验——版本号变了不代表字段真的不兼容,真正兜底的是 validate_record。"""
    mapped_version = mapping.get("target_schema_version")
    if mapped_version is None or mapped_version == live_version:
        return None
    target_type = mapping.get("target_type", "?")
    return (
        f"mapping for '{target_type}' was written against schema version {mapped_version}, "
        f"live schema is {live_version} — mapping may need review"
    )


def validate_record(data, properties):
    """按 UniTAO 的 schema 方言(属性默认必填,除非 "required": false)校验 data,
    返回错误信息列表(类型名以外的 contentMediaType 等引用校验留给 Data Service 自己做)"""
    errors = []
    for name, spec in properties.items():
        if name not in data:
            if spec.get("required", True):
                errors.append(f"missing required field '{name}'")
            continue
        expected_type = spec.get("type")
        check = _TYPE_CHECKS.get(expected_type)
        if check is not None and not check(data[name]):
            errors.append(f"field '{name}' expect type '{expected_type}', got {type(data[name]).__name__}")
    return errors
