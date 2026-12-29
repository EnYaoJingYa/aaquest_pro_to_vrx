# 本地构建输入

| 目录 | 原件 | 使用范围 |
| --- | --- | --- |
| [quest3_v74](quest3_v74/) | Quest 3 v74 · 50709660195100510 | 硬件与控制器研究 |
| [quest_pro_v74](quest_pro_v74/) | Quest Pro v74 · 50658080129300330 | SYSTEM、SYSTEM_EXT 和 PRODUCT 的 Quest 底板 |
| [vrx_1154](vrx_1154/) | GeekFlashTool_Readback_20261116195558772 | VRX 正式硬件基线，使用 B 槽 |
| [vrx_1188](vrx_1188/) | GeekFlashTool_Readback_20261201193600923 | userdebug 对照，原厂有效槽为 A，默认构建不使用 |

每套系统的 `original/` 保存完整 OTA 或联想回读。Quest 的 OTA 拆包内容保存在 `original/ota/`。独立镜像放在 `partitions/`，联想分区表放在 `partitions/layout/`，Quest XR 包的展开镜像放在 `partitions/apex/`。`filesystem/` 保存解出的普通文件。Linux 元数据、软链接、文件清单和逆向分析见[资料目录](../reference/README.md)。

## 设备与依赖

- `device/vrx_1154/` 保存本机 persist 和两份密钥分区。S1188 的校准另存在 `device/vrx_1188/`，不能替代本机校准。
- `device/quest_pro_v74/` 保存 CompanionServer 的两份原始资源。`device/rom_runtime_dev_keys/` 保存本地开发签名材料。
- `dependencies/` 保存获准使用的 Google VNDK 30 APEX、工具链头文件及获准保留的 APK。编译环境位于工程根目录的 `toolchain/local/`。
- 相机构建产物在 `out/camera/`。12 月 18 日回读在 `reference/local/acceptance/20261218/`，仅用于验收。

## 开发资源包与迁移

`inputs/device/` 的设备校准、开发签名材料、keystore 镜像和 CompanionServer 资源提交在当前公开 GitHub 仓库中。它们只适用于开发调试；上传、分发或用于非开发环境前应重新评估设备私有数据和签名凭据风险。原始回读仍包含设备私有分区，不应公开分享。

五张开发镜像使用的 `quest_pro_v74`、`vrx_1154` 分区、必要原厂文件、`dependencies/`、`toolchain/local/` 和确认版逆向资料保存在 `aaquest_pro_to_vrx_dev_assets.zip`。克隆仓库后运行 `.\vrx.ps1 import-assets -Archive <压缩包路径>`，脚本按 `manifests/developer-assets.json` 校验并导入。Quest 2、Quest 3 完整树、S1188、完整 OTA 和验收用 12 月 18 日回读不在精简包中。

在项目根目录用 PowerShell 7 执行 `.\vrx.ps1 plan` 查看构建计划。通过 `.\tools\archive_device_keystores.ps1` 检查密钥材料与权限。固件和密钥补缺脚本直接从本项目的 `inputs/vrx_1154/original/` 读取。调试对照工具使用 `tools/compare_adb_builds.py --system <候选镜像>`，不更改系统或设备。
