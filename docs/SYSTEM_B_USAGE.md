# SYSTEM_B 离线装配与 B 槽验收

在 Windows 项目根目录 `E:/Gao_Ji/ThinkReality_VRX/analysis_quest/rom_v74_vrx/aaquest_pro_to_vrx` 下执行以下 PowerShell 命令。A、B 是两组独立构建，两者的目标均为 **B 槽 `system_b` 基础层**。本流程不连接设备、不合并 COW 快照、不生成刷写包。文末的两文件 TAR 供组件核对使用。

## 2026-12-19 离线验收结果

**两份候选通过统一验收，退出码为 0。** A、B 相互比较及各自与 2026-12-18 手工回读基础层比较，三次均完整覆盖 1,291,124,736 字节，未发现差异。两组 V152 和 V161 均命中下表摘要。两份候选的文件树和共享块关系均与参考一致，最终 `e2fsck -fn` 均退出 0。

| 参考树指标 | 数量 | SHA-256 |
| --- | ---: | --- |
| 文件系统路径 | 2,930 | `59544e18149709a4bb116ad532686b4216e81de284e0db86e640a2d677a97a6d` |
| 共享块组 | 9,878 | `8ae24133ec173909736e8e94c28e701dcb817bf2f2d2fe9e3013b7a8682b649b` |

本机保留了 [A 组装配回执](../out/system_b/source-a1/result.json)、[B 组装配回执](../out/system_b/source-a2/result.json)、[统一验收 JSON](../out/system_b/pair-source-a1-a2/verify.json) 和[进程日志](../out/system_b/pair-source-a1-a2/timeline.log)。这些文件位于 Git 忽略的 `out/system_b/` 下。下文使用本次运行名，原目录已存在时须另选新名称。

## 装配前检查

- 每组需要 [V2 底板](SYSTEM_V2_USAGE.md)、[源码修改的 services.jar](../recipes/images/system_services_jar/build_services_jar.py) 以及各自同目录的 `result.json`。两种输入须来自对应的 `out/system_v2/` 和 `out/system_services_jar/`。
- 等待该组的两个 `out/system_art/<运行名>/receipt.json` 都写完。可查看同级的 `<运行名>.stdout.log`、`<运行名>.stderr.log`。进程退出且没有回执时，报告失败并保留日志，不自动重启。下列命令只消费已有编译结果。
- [装配配方](../recipes/images/system_b/build_system_b.py) 核验原厂输入标识、ART 配方与编译命令、成员集合、大小和 SHA-256。拒绝重叠的 ART 输出。仅用 VRX 1154 原厂 SYSTEM 核对 `watchdogd.rc` 缺失。历史记录只用于核对配方与目标摘要，手工回读只在验收阶段读取。
- 使用项目锁定的 Python 3.10、`toolchain/local/ext4` 和 `toolchain/local/python-ext4`。测试还需要现有的 Unicorn 环境。输出须为 `out/system_b/` 下的新目录，复跑时为每组更换输出名并同步修改验收路径。

```powershell
python -I -B recipes/images/system_b/test_system_b.py -v
```

## 分组装配

A 组使用 `services-a3` 和 `ethernet-a2`。

```powershell
python -I -B recipes/images/system_b/build_system_b.py `
  --system-v2 out/system_v2/source-system-v2-exact-a4/system.v2.img `
  --jar out/system_services_jar/source-services-jar-exact-a2/services.jar `
  --art-runs out/system_art/services-a3 out/system_art/ethernet-a2 `
  --output out/system_b/source-a1
```

B 组使用 `services-b2` 和 `ethernet-b2`。

```powershell
python -I -B recipes/images/system_b/build_system_b.py `
  --system-v2 out/system_v2/exact-a3/system.v2.img `
  --jar out/system_services_jar/exact-a1/services.jar `
  --art-runs out/system_art/services-b2 out/system_art/ethernet-b2 `
  --output out/system_b/source-a2
```

配方只在 V2 的临时副本上运行 `debugfs`。V152 先删除六份原文件，再依次写入 `services.art`、`services.odex`、`services.vdex`、`ethernet-service.odex`、`ethernet-service.vdex` 和 `services.jar`。其中 Ethernet VDEX 的内容与底板相同，仍需重写以复现时间。五份 ART 文件位于 `/system/framework/oat/arm64/`，JAR 位于 `/system/framework/`。沿用属主和属组 `0:0`、权限 `0644` 及原 SELinux 标签。V161 仅删除 `/system/etc/init/watchdogd.rc`。

| 阶段 | 预期 SHA-256 |
| --- | --- |
| V2 底板 | `ad596d8e1056a292d38934cef95167c3d3f0b514b1261703db9fbe4710924fb4` |
| services.jar | `ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5` |
| V152 整图 | `84d088bc0c3a1ff4e6d524328062d184019d161065974cd0c457a7f8ee821fe3` |
| V161 最终整图 | `375c8a9351ea6107a2d8fbbb6a0ebafd88853fd99ea6cdd191d994acc5b94884` |

两阶段均要求 `debugfs` 和 `e2fsck -fn` 退出码为 0，整图摘要命中锁值。输出目录同时包含 `system_b.img` 和 `result.json`。出现阶段摘要偏差时，按首个失败阶段查 V152 或 V161 的写入顺序、时间和元数据，不从参考镜像取字节修补。

## 整分区验收

两份候选和各自的 `result.json` 就绪后，在项目根目录执行一次[统一验收器](../tools/verify_b_image_pair.py)。

```powershell
python -I -B tools/verify_b_image_pair.py system_b out/system_b/source-a1 out/system_b/source-a2
if ($LASTEXITCODE) { throw 'SYSTEM_B pair verification failed' }
```

验收器先检查两个独立输出目录和回执，直接比较 A 与 B，再以只读方式校验 2026-12-18 手工回读的分区表和 B 槽线性范围。参考树只读取一次。每份候选都要与参考整分区逐字节比较（含空闲区域和尾部），核对文件内容、链接、权限、扩展属性、时间及共享块关系，并通过 `e2fsck -fn`。无需另跑单份树审计。

通过时退出码为 0，JSON 中的 `status` 为 `verified`。检查以下结果。

- `pair` 和两项 `outputs[].vs_reference` 各比较 1,291,124,736 字节，`matches_bytes` 均为 `true`，`first_difference` 均为 `null`。
- 两项 `outputs[]` 的 `result_json_verified` 和 `matches_tree_and_sharing` 均为 `true`，`e2fsck_exit` 均为 0，`sha256` 均等于 V161 目标。
- 按[树与共享块锁](../tests/v365/system_tree_delta.lock.json)核对 `reference_tree` 的 2,930 条路径和 9,878 组共享块。回读含 COW，`cow_read` 和 `runtime_validated` 均为 `false`，验收范围仅限基础层。

## 附录 · 两文件 TAR

打开 [SYSTEM_B 两文件 TAR](../out/system_overlay/unified-system-overlay-1/system-b-ordinary-overlay.tar)。这是已生成并核验的组件，不是完整的 `system_b.img`。

- 路径：`out/system_overlay/unified-system-overlay-1/system-b-ordinary-overlay.tar`
- 大小：114,790,400 字节
- SHA-256：`33bd00b1837a9f64d330173a8c0ca2efb827c3a54293022fd590034b864102c3`

从工程目录查看包的校验值和已有比较结果，不会重读镜像：

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath '.\out\system_overlay\unified-system-overlay-1\system-b-ordinary-overlay.tar'
Get-Content -Raw -LiteralPath '.\out\system_overlay\unified-system-overlay-1\compare-b-base.json'
```

### TAR 比较范围

[已有比较回执](../out/system_overlay/unified-system-overlay-1/compare-b-base.json) 的状态是 `allowlisted_system_b_overlay_matches`。它比较的是 2026-12-18 手工回读 `super.img` 中的 `system_b` 基础层，不是 V152、A 槽或运行时合并结果。若另有一份单独的旧 B 镜像，这份回执不能视为已核对那份镜像。

| 包内文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| `system/apex/com.android.vndk.v30.apex` | 114,774,647 | `cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a` |
| `system/etc/vintf/compatibility_matrix.device.xml` | 7,815 | `1b84502b151dbc33121db0cd03158e593deabdf342aa6c3ed00cd3cbf78bd4cd` |

两个文件的 `matches_archive` 都是 `true`：内容、大小、权限 `0644`（JSON 中为 `420`）及属主/属组 `0:0` 对上。没有验收整分区、扩展属性、签名或实机功能。此 TAR 不可刷写。

### TAR 构建入口和锁定输入

现有 [两文件构建说明](../recipes/images/system_overlay/README.md) 记录了 `recipes/images/system_overlay/build_system_overlay.py` 的正式入口及输出位置。[构建清单](../out/system_overlay/unified-system-overlay-1/manifest.json) 锁定以下输入和 Composer、VNDK 两个配方的具体 SHA-256：

| 工程输入 | SHA-256 |
| --- | --- |
| `inputs/blobs/quest_pro_v74/quest_system.img` | `9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf` |
| `inputs/blobs/vrx_1154/vrx_vendor_b.img` | `684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b` |
| `inputs/blobs/android_12l_gsi/gsi_vndk_v30.apex` | `cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a` |

旧包和手工回读均不得作为构建输入。以上 TAR 核对记录独立于完整镜像验收。

### services.jar 参考副本

[services.jar 只读提取说明](SERVICES_JAR_REFERENCE.md) 和 [现存参考副本](../out/reference-services-vrx-20261218-9bc8/services.jar) 不属于这个 TAR，也不能当作 JAR 修改源码或整镜像构建输入。
