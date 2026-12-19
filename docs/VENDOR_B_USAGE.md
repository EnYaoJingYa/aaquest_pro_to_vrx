# VENDOR_B 离线重建与验收说明

在 Windows 工程根目录执行：

`E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx\aaquest_pro_to_vrx`

## 当前结果：2026-12-18 B 基础层已精确重建

配方从锁定的联想 ThinkReality VRX 1154 原厂 `vrx_vendor_b.img` 直接生成：

- 大小：**874,868,736 字节**
- SHA-256：`03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb`
- 与 2026-12-18 手动回读的 `vendor_b` 基础层：整范围 SHA-256 与逐字节比较均一致
- 每个构建阶段与最终镜像：`e2fsck -fn` 退出码 `0`

对应源码入口：

- [配方](../recipes/images/vendor_b/build_vendor_b.py)
- [说明](../recipes/images/vendor_b/README.md)
- [读回比较工具](../tests/vendor/compare_vendor_b_candidate.py)

这只验收 **VENDOR_B 基础镜像字节一致**。它不是 COW 合并态、A/B/super、五分区
整包、启动或实机功能验收。

## 输入与历史规则链

唯一镜像底板是锁定原厂 VRX 1154 `vrx_vendor_b.img`：

- `inputs/blobs/vrx_1154/vrx_vendor_b.img`
- SHA-256 `684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b`

Quest Pro v74 原厂 `quest_vendor.img` 只用于验证 CVP 与 DisplayConfig 标签规则
的来源，不复制进候选：

- `inputs/blobs/quest_pro_v74/quest_vendor.img`
- SHA-256 `9566f0befd444d8bfc591d5b40abdee7044fb005d3cd8c9e114ee14599b4fa84`

源码按顺序重放四段规则：

1. **CVP 与 Nordic 标签**：`2026-11-17T21:15:17Z`，阶段 SHA-256
   `97a8ef83f24327f68046e5c20cdf1da55b2682a8c94b43507e72e77732ad959a`。
2. **DisplayConfig 标签**：`2026-11-18T02:46:35Z`，阶段 SHA-256
   `5e2f759f71b0c190ff7ff264bad5f15ab0d2833eeb6e5643244ce74eac439f45`。
3. **DisplayConfig 依赖闭包**：`2026-11-18T02:55:01Z`，阶段 SHA-256
   `06f096517288d408e2e6c46f2e978710727c1a9c4247e5707616d09c418405a6`。
4. **禁用可选 poweropt 服务**：`2026-11-19T17:15:25Z`，最终 SHA-256
   `03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb`。

前三个时间秒数与历史阶段目录中 `vendor.debugfs.txt` 的 UTC 写入时间及对应 ext4
`s_wtime`/重写 inode 时间逐秒一致；最终阶段的秒数来自历史
`offline_vrx_poweropt_disabled_v208/vendor.img` 的 ext4 簿记，并位于旧构建文件的
创建—完成区间内。配方显式写入这些固定秒数，不读取历史父镜像。

## 整树差分

从原厂 VRX 1154 到最终 VENDOR_B，只允许 11 条路径变化：

- 9 个二进制文件只改变 `security.selinux` 扩展属性，文件内容字节保持不变：
  四个 CVP 库、Nordic 服务、两架构 `libdisplayconfig.qti.so`、两架构
  `vendor.display.config@2.0.so`。
- `/etc/selinux/vendor_file_contexts` 和 `/etc/init/poweropt-service.rc`
  只改变内容与大小，UID/GID/mode/xattr 保持原厂值。
- 没有新增或删除路径，尾部字节不变，镜像长度不变。

## 运行与复验

```powershell
python -I -B recipes/images/vendor_b/build_vendor_b.py `
  --source inputs/blobs/vrx_1154/vrx_vendor_b.img `
  --donor inputs/blobs/quest_pro_v74/quest_vendor.img `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --output out/vendor_b/exact-b-check
```

统一源码入口也可单独编译本 lane：

```powershell
python -I -B tools/build_sources.py --lanes vendor-b --run-name vendor-check
```

生成后与锁定的 2026-12-18 手动回读比较（只读，且只打开已登记的 `vendor_b`
物理范围）：

```powershell
python -I -B tests/vendor/compare_vendor_b_candidate.py `
  out/vendor_b/exact-b-check/vendor.candidate.img
```

独立比较必须输出 `full_extent_byte_equal=true`、`differing_bytes=0` 和一致的两个
SHA-256。该比较不把回读写入构建流程。
