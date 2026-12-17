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
  kvm_host/
    adopt_vm.py   # 把 kvm_host(物理/模拟 VM 管理服务)上已存在的 VM,转成 unitao_kvm_vm / wg_interface /
                   # wg_vm_local 三类 Inventory 记录;用法见脚本内 docstring
```

`kvm_host/adopt_vm.py` 迁移自 UniTAO-Modeling 仓库的 `model-example/wireguard_network/adopt_vm.py`
(2026-12-17)。
