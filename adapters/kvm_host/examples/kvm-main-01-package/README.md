# kvm-main-01-package

一份手工写好的示例"数据包"(格式见 `../../../data_converter/README.md`"数据包"一节),不依赖任何
真实或模拟的 kvm_host 服务——给想看"数据包长什么样、`import_package.py` 怎么用"的人直接参考/试跑,
也是 `unitao_kvm_export.py` 产出格式的一个落地例子。

## 内容

- `manifest.json` —— 三个 mapping 共用的参数:`kvm_endpoint`、`vm_host`、`kvm_host_id`(均指向
  `kvm-main-01`)。
- `kvm_host.info/kvm-main-01.json` —— 一台物理宿主 `kvm-main-01` 的身份信息,`identity` 下带了
  `bridge`/`gateway4`/`prefix_len` 三个扩展字段(见 `adopt_kvm_host.py` 的已知限制说明)。
- `kvm_host.vms/legacy-vm-01.json` —— 这台宿主上的一台 VM `legacy-vm-01`:创建请求(`request.json`)、
  所在网桥的网络参数(`net-br0.json`)、运行态(`vm-legacy-vm-01.json`),以及它自己上传的
  `inventory/wireguard_network.json`(按"schema 伴生原则"嵌了两层 `{"data": ..., "timestamp": ...}`:
  外层是 kvm_host 自己的传输包法,内层是 wg_agent 上报内容自带的 `{"schema": ..., "data": ..., "timestamp": ...}`)。
- 两个 `schema.json` —— 纯文档,标注这份 source 数据是按哪个版本写的,配合 `import_package.py` 的
  版本漂移提醒,不会被用来真的校验数据内容。

对应 `../mappings/` 下的三份 mapping,导入顺序(按 `depends_on`)是
`kvm_host -> unitao_kvm_vm -> wg_vm_local`,全部用同一个 `kvm-main-01`/`legacy-vm-01` 串起来,
写出的 `unitao_kvm_vm`/`wg_vm_local` 记录互相能通过 CMT 引用校验。

## 用法

```bash
python3 ../../../data_converter/import_package.py \
    --package . \
    --mappings-dir ../mappings \
    --ds http://localhost:8011/local
```

(以上路径假设在这个目录下执行;`--ds` 换成实际能访问的 Data Service local vDS 地址。)

## 已知限制

这份数据是手工编的,不是真的从某个 kvm_host/kvm-sim 导出的,`legacy-vm-01` 的公钥、IP 等值都是占位
数据,没有对应的真实网络。想看真实导出流程,用 `unitao_kvm_export.py` 对着一个跑起来的 kvm-sim 跑。
