# data_converter/

通用的 source -> Inventory data_type 转换引擎,`converter.py` 一个文件,不发网络请求、不认识任何
具体 data_type。调用方(各 adapter 的脚本)负责:

- 自己读外部系统拿到 source 数据(dict)
- 自己从 Data Service / Inventory Service 的 `GET /schema/{type}` 实时拉取 target schema
- 提供一份声明式的 mapping(JSON,见各 adapter 下的 `mappings/*.json`),描述 source/param 怎么
  映射到 target 的字段

好处:外部系统的数据格式变了,改 mapping 文件就行,不用改 Python 代码;target schema 升级(字段、
`__ver`)也是实时拉取,不会像写死版本号那样随时间漂移报 404。

## 用法

```python
import converter

ctx = {"source": vm_data, "param": {"kvm_vm_id": "legacy-vm-01", ...}}
mapping = json.load(open("mappings/unitao_kvm_vm.json"))

drift = converter.check_target_version(mapping, schema["version"])  # schema 从 target 实时拉取
if drift:
    log(f"warning: {drift}")  # 非致命,只是提醒 mapping 可能要跟着 schema 的改动复查

data = converter.apply_mapping(ctx, mapping["operations"])

errors = converter.validate_record(data, schema["properties"])
if errors:
    raise SystemExit("\n".join(errors))
```

## mapping 文件结构

每个 adapter 的 `mappings/*.json` 整份是一个 dict,不是裸的 operations 数组:

```json
{
    "source_type": "kvm_host.vms",
    "source_schema_version": "0.0.1",
    "target_type": "unitao_kvm_vm",
    "target_schema_version": "0.0.4",
    "operations": [ ... ]
}
```

`source_schema_version` 纯文档用途:记这份映射是按外部系统当时的哪个版本写的,给人工复查用——
source 一般没有活的 schema 可实时比对(kvm_host 虽有 `/api/v1/schema/data`,这里没接,见下面"已知
限制")。`target_schema_version` 会在运行时经 `check_target_version` 跟实时拉到的 target schema
版本比对,对不上就提醒"mapping 可能要跟着复查"——这只是提醒,不是硬校验:版本号变了不代表字段真的
不兼容,真正兜底、决定能不能写入的还是 `validate_record`。

## operations 语法

每条 operation 一个 dict,`"op"` 决定取值方式,`"to"` 是目标字段路径(`/` 分隔,支持嵌套,如
`"network/assigned_ip"`):

| op | 字段 | 说明 |
|----|------|------|
| `set` | `value` | 字面量常量 |
| `param` | `param` | 取 `ctx["param"][name]` |
| `copy` | `from` | 按 path 原样取值 |
| `transform` | `from`, `func` | 取值后经 `TRANSFORMS[func]` 处理(如单位换算、拆 CIDR) |

`from`/`to` 的 path 是 `/` 分隔的多段,在 `{"source": ..., "param": ...}` 这个统一 context 上取值,
如 `"source/request.json/cpu"`、`"param/kvm_vm_id"`。某一段可以写 `"{other/path}"` 做一层间接引用
(段内先把 `{...}` 换成另算出来的值再当字面 key/下标用),如:

```
"source/net-{source/request.json/bridge}.json/gateway4"
```

表示先算出 `bridge` 字段的值(如 `"br0"`),拼成 key `"net-br0.json"`,再去 source 里取
`gateway4`。只支持一层间接,`{...}` 内部不能再嵌 `{...}`。

`copy`/`transform` 的 `from` 在 context 里找不到时,这条 operation 直接跳过、不写目标字段——缺的
字段是不是必填,交给 `validate_record` 用 target schema 判断,mapping 本身不重复定义"必填"。

## 已知限制

- 只做 source -> target 的单向映射,不支持一对多展开(如按数组元素各生成一条独立记录)。
- `validate_record` 按 UniTAO 自己的 schema 方言校验(属性默认必填,除非 `"required": false`;
  按 `type` 检查基本类型),不是完整的 JSON Schema 校验器,不管 `contentMediaType` 引用是否存在
  (那是 Data Service 自己在 PUT 时做的事)。
- 不会反过来校验 source 数据本身的 schema(有些外部系统,如 UniTao-KVM 的 kvm_host,在
  `GET /api/v1/schema/data` 自己暴露了 source 的 JSON Schema;接不接这一段留到以后有需要再做)。
