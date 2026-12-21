# 项目内原厂系统与设备资料

| 目录 | 原件 | 使用范围 |
| --- | --- | --- |
| [quest2_v74](quest2_v74/) | Quest 2 v74 · 51421800165500150 | 四路 OV7251、JEDI 带环追踪、地面与引导资源对照，追踪组件候选。见[来源锁](../manifests/quest2-reference.lock.json) |
| [quest3_v74](quest3_v74/) | Quest 3 v74 · 50709660195100510 | 双彩色透视与硬件差异研究，双路 MR 组件候选 |
| [quest_pro_v74](quest_pro_v74/) | Quest Pro v74 · 50658080129300330 | Quest 框架、XR、原生服务、Guardian、应用及交互 |
| [vrx_1154](vrx_1154/) | GeekFlashTool_Readback_20261116195558772 | VRX 正式硬件基线，使用 B 槽 |
| [vrx_1188](vrx_1188/) | GeekFlashTool_Readback_20261201193600923 | userdebug 对照，原厂有效槽为 A，默认构建不使用 |

候选组件按[装配规则](../docs/architecture/01-build.md)核实来源和依赖，在实际测量后确定是否纳入。保留一套运行系统。

每套系统的 `original/` 保存完整 OTA 或联想回读。Quest 的 OTA 拆包内容保存在 `original/ota/`。独立镜像放在 `partitions/`，联想分区表放在 `partitions/layout/`，Quest XR 包的展开镜像放在 `partitions/apex/`。`filesystem/` 保存解出的普通文件。Linux 元数据、软链接、文件清单和逆向分析见[资料目录](../reference/README.md)。

## 设备与依赖

- `device/vrx_1154/` 保存本机 persist 和两份密钥分区。S1188 的校准另存在 `device/vrx_1188/`，不能替代本机校准。
- `device/quest_pro_v74/` 保存 CompanionServer 的两份原始资源。`device/rom_runtime_dev_keys/` 保存本地开发签名材料。
- `dependencies/` 保存已批准的 Google VNDK 30 APEX 和工具链头文件。现有资料不自动成为运行依赖。编译环境位于工程根目录的 `toolchain/local/`。
- 手动回读只作历史参考，不作为固件输入。

## 迁移与使用

五套系统、设备资料和依赖不进入 Git。复制工程时需保留完整目录和 Windows ACL，特别是 `device/` 和两套联想的 `original/`。请勿公开分享这些原件。原始回读包含设备私有分区。

用 [资料索引](../reference/README.md)查找原厂文件。密钥材料由 `tools/archive_device_keystores.ps1` 独立管理。离线对照 `tools/compare_adb_builds.py` 从原厂镜像读取调试相关配置，不连接设备。
