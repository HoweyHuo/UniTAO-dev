# data_converter/

通用的 source -> Inventory data_type 转换引擎,`converter.py` 一个文件,不发网络请求、不认识任何
具体 data_type、也不关心 source 数据是怎么取得的。调用方负责:

- 提供 source 数据(dict,已经在手上,不管是现查的还是别人落盘的)
- 从 Data Service / Inventory Service 的 `GET /schema/{type}` 实时拉取 target schema
- 提供一份声明式的 mapping(JSON,见各 adapter 下的 `mappings/*.json`),描述 source/param 怎么
  映射到 target 的字段

好处:外部系统的数据格式变了,改 mapping 文件就行,不用改 Python 代码;target schema 升级(字段、
`__ver`)也是实时拉取,不会像写死版本号那样随时间漂移报 404。

**`converter.py` 本身不碰网络**,"怎么拿到 source 数据"完全是调用方的事,这个引擎不关心、也不应该
关心(2026-12-31 定下来的方向)——以前每接一个新的第三方数据源,都要照着 `adopt_vm.py` 的样子抄一遍
整段"发 HTTP 请求 + 解析命令行参数"的壳子,新增数据源的成本并没有真正降到"只写一份 mapping"。
`import_package.py`(见下面「数据包」一节)是在这个方向上补的通用导入工具:source 数据不再现查,
改成读本地已经落盘的"数据包"目录,新增数据源这边就彻底不用写 Python 了。`adopt_kvm_host.py`/
`adopt_vm.py` 这两个脚本(自己发请求 + 转换一步做完)暂时还留着,给还没有数据包生成工具的场景用;
等第三方系统(如 UniTao-KVM)自己能按数据包格式落盘,这两个脚本就可以退休,统一换成
"第三方的落盘工具 + `import_package.py`"这个组合。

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

## mapping 文件的 `instance_param` / `depends_on`(给 `import_package.py` 用)

`convert_record`(单条 source -> 单条 target,`adopt_*.py` 那种用法)不需要这两个字段。
`import_package.py`(见下一节)按它们做两件事:

- `instance_param`:一个 source_type 下可能有多个实例(比如多台 VM),每个实例文件名(去掉 `.json`)
  就是它的 id,导入时会以 `ctx["param"][instance_param] = 文件名` 的方式注入——配合 operations 里
  已有的 `{"op": "param", "param": "<同一个名字>", ...}`。
- `depends_on`:这条记录(经 CMT)引用的其它 target_type 列表,没有就是 `[]`。`import_package.py`
  按它做拓扑排序,保证被引用的记录先写入(比如 `kvm_host` 必须先于引用它的 `unitao_kvm_vm`),不用
  调用方自己记顺序。

## 数据包(`import_package.py`)

`import_package.py` 是比 `adopt_*.py` 更"纯"的用法:不发任何请求去第三方系统,只读一个本地目录
(数据包),按目录里已经落好的数据跑转换、按依赖顺序写入 Inventory。数据包的格式:

```
<package>/
  manifest.json             {"params": {...所有 mapping 共用、不在 source 数据里的值...}}
  <source_type>/
    schema.json             这份 source 数据自己的 JSON Schema(标准 JSON Schema,供人看、也用来做
                             轻量的版本漂移提醒;不强制按它校验数据内容)
    <instance_id>.json      实际数据,一个 source_type 下可以有多个实例(如多台 VM),
                             文件名(去掉 .json)就是这个实例的 id
```

`source_type` 跟 mapping 文件里的 `source_type` 字段对应;数据包里没有某个 mapping 对应的
`source_type` 文件夹时,这份 mapping 直接跳过(说明这次没打算导入这类数据,不是错误)。

### schema 伴生原则(递归)

上面这个"一个 `source_type` 文件夹配一份 `schema.json` + 若干 `<instance_id>.json`"只是
"schema 跟数据放在一起"这条原则用在**包的顶层(文件夹层面)**的特例。真正的原则是:**schema
不抽取、不上提,它在数据的哪一层,就陪在哪一层**——文件夹层面的"陪在一起"是兄弟文件
(`schema.json` 挨着 `<instance_id>.json`),到了单个 JSON 文件内部、数据往下嵌套时,"陪在
一起"就是兄弟 key。

典型场景:`kvm_host.vms/<vm_id>.json` 里某台 VM 自己的 `inventory` 字段(kvm_host 透传的、VM
内部代理写的文件)可能嵌套着另一个完全独立的领域(如 wireguard 场景的网络状态),它有自己的、
跟 kvm_host 无关的 schema。这种情况**不需要**把它拆到包顶层另起一个 `source_type` 文件夹——
照抄 kvm_host 自己已经在用的"`{"data": ..., "timestamp": ...}` 包一层"的做法,在数据本来所在
的位置再放一个 `schema` 当它的兄弟 key 就行:

```json
{
  "name": "wireguard01",
  "inventory": {
    "wireguard_network.json": {
      "schema": { "...": "wireguard agent 自己的 schema,跟 kvm_host 无关" },
      "data": { "public_keys": {...}, "network": {...} },
      "timestamp": "..."
    }
  }
}
```

这个包法可以递归:`data` 底下如果还嵌着别的独立领域,就在那一层再放一对 `schema`/`data`
兄弟 key,层层往下,不限制深度,也不要求整条链路必须在某一层"拆出去"才能表达。

对 mapping 的 `operations` 来说这完全透明——`schema`/`data` 就是路径上跟别的 key 一样的一段,
要取 `public_keys.primary` 照样写 `.../wireguard_network.json/data/public_keys/primary`,
`resolve_path`/`apply_mapping` 不需要、也没有对 `schema`/`data` 做任何特殊处理。这份嵌套的
`schema` 目前纯粹是给人看、给以后可能的校验用的元数据,`import_package.py` 的
`check_source_version` 现在只检查包顶层 `<source_type>/schema.json` 这一份,不会递归扫描
数据内部嵌套的 `schema`(见下面"已知限制")。

用法:

```bash
python3 import_package.py --package /path/to/kvm-host-package \
    --mappings-dir ../kvm_host/mappings --ds http://localhost:8011/local
```

**生成数据包这一步不是这个工具的职责**——按约定格式把第三方系统的数据落盘,应该由第三方系统自己
(或者专门给它写一个独立的小工具)完成,`import_package.py` 只管"数据包已经在那了,接下来怎么变成
Inventory 记录"。

## 已知限制

- 只做 source -> target 的单向映射,不支持一对多展开(如按数组元素各生成一条独立记录)。
- `validate_record` 按 UniTAO 自己的 schema 方言校验(属性默认必填,除非 `"required": false`;
  按 `type` 检查基本类型),不是完整的 JSON Schema 校验器,不管 `contentMediaType` 引用是否存在
  (那是 Data Service 自己在 PUT 时做的事)。
- 不会按 source 自己的 schema 校验 source 数据内容——数据包里的 `schema.json` 现在只用来做版本
  漂移提醒(`import_package.py` 的 `check_source_version`),不会真的拿它校验每个字段;真要做完整
  校验,留到以后有需要再加。
- `check_source_version` 只看包顶层 `<source_type>/schema.json` 这一份,不会递归扫描数据内部
  按"schema 伴生原则"嵌套在深处的 `schema` key 并逐层比对版本——这些嵌套 schema 目前纯粹是给人看
  的文档,没有任何代码会读取它们。
