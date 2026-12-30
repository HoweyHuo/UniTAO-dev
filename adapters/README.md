# adapters/

把无法按 UniTAO schema 直接写入、描述物理世界的外部数据源,转换/导入成 Inventory 记录的工具集合。

## 定位

- **外部工具,不是 UniTAO 的一部分。** 不加入 `go.work`,不被 `docker/unitao` 镜像编译或打包,只是给使用 UniTAO
  的人在集成某个外部系统时按需运行。各子目录可以用任何语言实现,目前都是自包含的 Python 脚本,不依赖
  UniTAO 代码库,只通过 Inventory/Data Service 的 REST API 与 UniTAO 交互。
- **现阶段是 domain specific 的。** 每个子目录对应一个外部数据源,知道怎么读它的数据、怎么拼成目标 Record。
- **长期方向是 schema driven 通用化。** 等出现足够多的同类需求后,应该抽出一个通用的转换引擎(按某种映射配置
  把外部数据转成 Record),让新增数据源只需要写一份映射配置,而不是整段专用脚本。在那之前,新数据源先按
  domain specific 的方式落地,不要为了"通用"而过度设计。

## 目录结构

```
adapters/
  README.md
  data_converter/
    converter.py  # 通用的 source -> Inventory data_type 转换引擎(声明式 mapping + 实时拉取
                   # target schema 校验),不认识任何具体 data_type;见其 README.md
  kvm_host/
    adopt_vm.py       # 把 kvm_host(物理/模拟 VM 管理服务)上已存在的 VM,转成一条 unitao_kvm_vm
                       # Inventory 记录;只做这一件事。已接到 data_converter(mappings/unitao_kvm_vm.json),
                       # 字段映射是声明式的,target schema 实时拉取,用法见脚本内 docstring
    adopt_wg_vm.py     # 在 adopt_vm.py 之后接着跑:把已认领的 VM 接入 wireguard_network 场景,写
                       # wg_interface / wg_vm_local / wg_peer_config 三条记录;依赖 adopt_vm.py 先写出的
                       # unitao_kvm_vm 记录。字段映射还是旧的硬编码写法(含写死的 __ver),尚未迁移
    adopt_kvm_host.py  # 把 kvm_host 自己的身份信息(GET /api/v1/info)转成一条 kvm_host Inventory
                       # 记录(物理宿主本身,不是某台 VM)。同样接到 data_converter,用法见脚本内 docstring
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
