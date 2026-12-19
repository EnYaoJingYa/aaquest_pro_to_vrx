# Quest Pro v74 → ThinkReality VRX

在 Windows x64 上使用 PowerShell 7，从本目录重建 B 槽的五张镜像。Quest Pro v74 提供系统，VRX 1154 提供硬件基础，Quest 3 v74 用于硬件和手柄对照。保留 Quest 大厅、环境、面板、应用与交互，适配 VRX 屏幕、IMU、相机、校准和联想手柄。

**验收进度**　历史批次的五张镜像均已完成双份字节核验。切换到源码编译的 PoseGateway V32 后，APK 和 60 个装配成员已核对，`system_ext_b` 的两次整图验收仍待完成。详见 [B 槽验收记录](docs/B_SLOT_VERIFICATION_STATUS.md)。[头显功能](docs/FUNCTIONAL_ACCEPTANCE.md)单独记录。

## 1. 检查本地环境

迁移时复制整个工程，保留 `inputs/blobs/`、`inputs/private/`、`toolchain/local/` 和 `reference/local/` 的访问权限。Git 只管理源码、配方、锁、测试和文档。建议使用短 ASCII 路径。

```powershell
.\vrx.ps1 check
.\vrx.ps1 test
```

`check` 核对 [Python 和 Unicorn](docs/LOCAL_PYTHON.md)、[Android 工具链](docs/LOCAL_ANDROID_SDK.md)和资料清单，试编译 ARM64 程序。首次迁移后运行 `.\vrx.ps1 check -Full`，逐项核对原厂固件、手动回读、私有输入和资料内容。缺少分区时按[原厂输入说明](inputs/README.md)恢复。

## 2. 在不同目录独立构建两次

每轮使用从未用过的名称。`.\vrx.ps1 list` 可列出构建项及依赖。以下命令不需要 ADB 或外部历史工作区。

```powershell
.\vrx.ps1 build -RunName rebuild-01
.\vrx.ps1 build -RunName rebuild-02
.\vrx.ps1 verify -RunName rebuild-01 -SecondRunName rebuild-02
```

| B 槽分区 | 输出位置 |
| --- | --- |
| [PRODUCT](docs/PRODUCT_B_USAGE.md) | `out/product/source-rebuild-01/product.candidate.img` |
| [VENDOR](docs/VENDOR_B_USAGE.md) | `out/vendor_b/source-rebuild-01/vendor.candidate.img` |
| [ODM](docs/ODM_B_USAGE.md) | `out/odm_b/source-rebuild-01/odm.img` |
| [SYSTEM](docs/SYSTEM_B_USAGE.md) | `out/system_b/source-rebuild-01/system_b.img` |
| [SYSTEM_EXT](docs/SYSTEM_EXT_B_USAGE.md) | `out/system_ext_b/source-rebuild-01/system_ext_b.img` |

每次构建先核对[原厂锁](manifests/factory-systems.lock.json)、[分区锁](manifests/local-inputs.lock.json)与[基线](manifests/baselines.json)。Google VNDK 30 APEX 使用单独获准的锁定原件。两张系统镜像共用当次 [ART 编译](docs/SYSTEM_ART_USAGE.md)与源码修改的 JAR。相机校准由本机授权的 persist 生成，私有输出位于 `inputs/private/aaquest_camera_<运行名>`。[PoseGateway V32](docs/POSE_GATEWAY_V32.md) 需提供同轮源码构建回执。

## 3. 核对结果

先查 `out/source_build/<运行名>/result.json` 中的构建项、脚本摘要和退出码，再看各镜像目录的独立回执。统一命令中的 `verify` 对比两份产物并核对 [12 月 18 日手动回读](docs/LOCAL_MANUAL_REFERENCE.md) 的 B 基础层，检查整图字节、整树、文件系统和共享块。回读不参与构建，不合并 COW。V365 仅用于历史追溯。

| 需要查什么 | 入口 |
| --- | --- |
| 原厂包、展开分区与逆向成果 | [资料说明](reference/README.md) · [本机检索](reference/local/INDEX.html) |
| 手柄、相机、IMU、显示与 ODM | [源码导航](src/README.md) · [镜像配方](recipes/images/README.md) |
| SYSTEM_EXT 的改动与证据 | [装配成员](docs/SYSTEM_EXT_B_MEMBERS.md) · [版本链](docs/SYSTEM_EXT_HISTORY.md) |
| 组件回归、旧工具及验收边界 | [测试指南](tests/README.md) · [实机验收表](docs/FUNCTIONAL_ACCEPTANCE.md) |

离线工程不刷机，不生成完整 A/B 刷机包。
