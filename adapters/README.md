# adapters/

把无法按 UniTAO schema 直接写入、描述物理世界的外部数据源,转换/导入成 Inventory 记录的工具集合。

## 定位

- **外部工具,不是 UniTAO 的一部分。** 不加入 `go.work`,不被 `docker/unitao` 镜像编译或打包,只是给使用 UniTAO
  的人在集成某个外部系统时按需运行。各子目录可以用任何语言实现,目前都是自包含的 Python 脚本,不依赖
  UniTAO 代码库,只通过 Inventory/Data Service 的 REST API 与 UniTAO 交互。
- **转换规则是 schema driven、通用的;怎么拿到数据是 domain specific 的。** `data_converter/` 是通用的
  "source -> Inventory"转换引擎,不认识任何具体 data_type,也不关心 source 数据是怎么来的
  (2026-12-31 定下来的分工)。新增一个第三方数据源,只需要写一份声明式的 mapping(JSON),不用再
  写转换代码;"怎么拿到这份 source 数据"——现查(`adopt_*.py` 这类脚本)还是读第三方自己按约定格式
  落好的"数据包"(`data_converter/import_package.py`)——才是 domain specific 的那部分,留给各
  `kvm_host/` 这样的子目录处理。

## 目录结构

```
adapters/
  README.md
  data_converter/
    converter.py       # 通用的 source -> Inventory data_type 转换引擎(声明式 mapping + 实时拉取
                        # target schema 校验),不认识任何具体 data_type、不发网络请求;见其 README.md
    import_package.py  # 通用的"数据包(本地已落盘的 source 数据 + schema)-> Inventory"导入工具,
                        # 按 mapping 的 depends_on 排序导入;数据包格式见 data_converter/README.md
  kvm_host/
    adopt_vm.py       # 把 kvm_host(物理/模拟 VM 管理服务)上已存在的 VM,转成一条 unitao_kvm_vm
                       # Inventory 记录;只做这一件事。已接到 data_converter(mappings/unitao_kvm_vm.json),
                       # 字段映射是声明式的,target schema 实时拉取,用法见脚本内 docstring
    adopt_wg_vm.py     # 在 adopt_vm.py 之后接着跑:把已认领的 VM 接入 wireguard_network 场景,写
                       # wg_interface / wg_vm_local / wg_peer_config 三条记录;依赖 adopt_vm.py 先写出的
                       # unitao_kvm_vm 记录。字段映射还是旧的硬编码写法(含写死的 __ver),尚未迁移
    adopt_kvm_host.py  # 把 kvm_host 自己的身份信息(GET /api/v1/info)转成一条 kvm_host Inventory
                       # 记录(物理宿主本身,不是某台 VM)。同样接到 data_converter,用法见脚本内 docstring
    unitao_kvm_export.py  # "Part 1"(按模板生成外部数据和它们的 schema)的参考实现:把 kvm_host 的
                       # REST API 导出成 import_package.py 能读的"数据包"目录,不认识 Inventory schema、
                       # 也不碰转换逻辑——给其它第三方数据源写自己的导出工具时参考这个套路
    mappings/
      unitao_kvm_vm.json  # unitao_kvm_vm 的声明式字段映射,给 data_converter 用
      kvm_host.json       # kvm_host 的声明式字段映射,source 是 GET /api/v1/info
```

2026-12-29:新增 `data_converter/` 通用转换引擎,`kvm_host/adopt_vm.py` 的 `unitao_kvm_vm` 转换第一个
接入——目标是上面"长期方向"提到的那个通用转换引擎。原来 `adopt_vm.py` 里 wireguard 相关的三个子命令
(`wg_interface`/`wg_vm_local`/`wg_peer_config`)拆到新文件 `adopt_wg_vm.py`,`adopt_vm.py` 现在
只做"认领 VM、写 unitao_kvm_vm"这一件事;两个脚本按顺序接力(先 adopt_vm.py,再 adopt_wg_vm.py)。
wg 三件套待后续逐步迁移到 data_converter。

`kvm_host/adopt_vm.py` 迁移自 UniTAO-Modeling 仓库的 `model-example/wireguard_network/adopt_vm.py`
(2026-12-17);`adopt_wg_vm.py` 是从中拆出来的(2026-12-29)。

2026-12-30:新增 `adopt_kvm_host.py` + `mappings/kvm_host.json`——UniTao-KVM 新加
`GET /api/v1/info`(主机身份)后,第二个接入 data_converter 的转换,source 不再是某台 VM 而是
kvm_host 自己。`kvm_host` Inventory 记录原来的 `vm_host`/`kvm_endpoint`/`bridge`/`gateway4`/
`prefix_len` 这几个字段跟任何真实主机没有活的对应关系,这个脚本把 `vm_host`/`kvm_endpoint` 接上了
实时数据;`bridge`/`gateway4`/`prefix_len` 这三个 kvm_host 没有的字段,靠运维把它们加进
`info.json` 的 `identity` 扩展对象(同名 key)来传递,没加的话转换出来的记录就没有这三个可选字段。

2026-12-31:发现 `adopt_kvm_host.py`/`adopt_vm.py`/`adopt_wg_vm.py` 三个脚本里 `call`/`must`/`log`/
`put_record`/`fetch_schema` 这几个 HTTP 壳子逐字重复——每接一个新数据源还是要抄一遍整段 Python,
"新增数据源只写一份映射配置"这个长期方向并没有真正做到。确定分工:`data_converter` 只管"source 数据
-> Inventory 记录"这一段转换,不管 source 数据是怎么拿到的;"怎么拿到"全权交给各第三方系统自己(按
约定的"数据包"目录格式落盘,见 `data_converter/README.md`),新增
`data_converter/import_package.py` 作为这一段的通用导入工具,`mappings/*.json` 加了
`instance_param`/`depends_on` 两个字段配合它工作。`adopt_kvm_host.py`/`adopt_vm.py` 这两个"自己发
请求 + 转换一步做完"的脚本暂时保留(第三方系统目前都还没有按数据包格式落盘的工具),等它们有了对应的
落盘工具就可以退休。

2027-01-01:新增 `kvm_host/unitao_kvm_export.py`,作为"Part 1"(按模板生成外部数据和它们的
schema)的参考实现——把 kvm_host 的 `GET /api/v1/info`/`GET /api/v1/vms`/`GET /api/v1/vms/<id>`
导出成 `import_package.py` 能读的数据包(`manifest.json` + `kvm_host.info/`、`kvm_host.vms/`
两个 source_type 文件夹),已用 kvm-sim 跑通"导出 -> import_package.py 导入"的完整链路,写出的
`kvm_host`/`unitao_kvm_vm` 记录跟之前手工用 `adopt_kvm_host.py`/`adopt_vm.py` 认领出来的一致。
这是 UniTao-KVM 自己接入数据包格式前的占位/参照,不是它最终要用的工具——真正"Part 1"该由
UniTao-KVM 按这个套路自己实现并维护。
