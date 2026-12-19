# Quest Pro v74 移植到 ThinkReality VRX

工程收录 Quest 3 v74、Quest Pro v74 和最初的 VRX 1154 原厂系统。Quest 3 作为控制器和硬件参考。五张 B 槽镜像使用 Quest Pro 和 VRX 的原厂分区、单独批准的 Google VNDK 30 APEX 及本项目源码。12 月 18 日手动回读仅供[独立验收](docs/B_SLOT_VERIFICATION_STATUS.md)。

## 主开发环境

在 Windows x64 上用 PowerShell 7 打开项目目录。此目录内保留 Git、原厂输入、源码、开发工具、设备授权输入和验收基准。建议使用短 ASCII 路径。打开上级目录的 `VRX.code-workspace` 也可以直接进入项目。旧试验和无关应用按用途保存在工作区 `_archive/`，五张 B 槽镜像的构建不读取旧试验。

| 命令 | 作用 |
| --- | --- |
| `.\vrx.ps1 list` | 列出统一入口和依赖 |
| `.\vrx.ps1 test` | 运行工程、原厂直用分区和驱动测试 |
| `.\vrx.ps1 check` | 核验 Python、Android 工具链与资料清单，试编译 ARM64 小程序 |
| `.\vrx.ps1 check -Full` | 加验固件来源、回读镜像、私有归档与每份资料的完整内容，耗时较长 |

项目使用[内置 Python 和 Unicorn](docs/LOCAL_PYTHON.md)、[本地 Android 工具](docs/LOCAL_ANDROID_SDK.md)及 [12 月 18 日验收副本](docs/LOCAL_MANUAL_REFERENCE.md)。PowerShell 7 和 Windows 由主机提供。开发签名、工厂校准、密钥、镜像和工具链只在本机保留。迁移需要完整复制项目并核验私有目录权限，单独克隆 Git 不包含这些内容。

## 原厂包和逆向资料

从[资料目录](reference/README.md)进入三套原厂包、分区、解出的文件树和历史逆向分析。已有本地资料的机器可以直接打开[离线检索](reference/local/INDEX.html)。原件放在 `inputs/blobs/`，资料放在 `reference/local/`，两者均不随 Git 分发。

## 离线构建

在 Windows 工程根目录运行。首次迁移或缺少工作分区时先按[原厂输入说明](inputs/README.md)核验并恢复。使用本机已锁定的 Python 3.10、Unicorn 2.1.3、Android SDK、NDK 27.3.13750724 和 Build Tools 35.0.0。每次运行使用一个新名字。两次完整构建应使用两个不同名字。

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

`--lanes` 会按依赖顺序构建。两张系统镜像共用当次从原厂 APEX 运行的 ARM64 ART 编译器和源码修改的 JAR。相机从本机授权的锁定 persist 生成校准，统一入口把私有组合产物保存在项目内的限权目录 `inputs/private/aaquest_camera_<运行名>`。[PoseGateway V32](docs/POSE_GATEWAY_V32.md) 使用收编的 Java、C++ 源码及原开发签名编译，装配器要求同一次运行的源码回执。原厂输入按[基线](manifests/baselines.json)、[原件锁](manifests/factory-systems.lock.json)、[分区锁](manifests/local-inputs.lock.json)和各分区配方校验。

`python -I -B tools/build_sources.py --list` 可查看全部构建项。默认 `--all` 只运行非私有项。单独选取 `system-ext-b` 会自动使用工厂相机配方。源码、规则、测试、锁和文档由 Git 管理。`inputs/blobs/`、`toolchain/local/`、`out/`、授权输入、密钥、私有校准、编译对象与日志均不提交。只复制 Git 仓库无法取得本地原厂输入。

统一入口在 ART 编译期间会显示每分钟的进度。全部步骤成功后，`out/source_build/<运行名>/result.json` 记录本次选中的构建项、各入口脚本的 SHA-256 和退出码。镜像目录内的独立回执仍用于核验来源与镜像内容。

## 只读验收

对两份独立构建的同一分区运行验证器。例如下列命令验证 SYSTEM_EXT 的整树、共享块、文件系统及完整分区字节。

```powershell
python -I -B tools/verify_b_image_pair.py system_ext_b out/system_ext_b/source-rebuild-01 out/system_ext_b/source-rebuild-02
```

参考是 2026-12-18 手动回读的 B 槽线性基础层。核验不合并 COW，不读用户分区，不向设备部署。五张镜像的离线结果与双眼显示、透视、6DoF、手势和联想手柄实测分别记录。本工程不自动生成刷机包。

## 源码追溯

- [V149 的离线 ART 编译](docs/SYSTEM_ART_USAGE.md)说明如何在 Windows 使用原厂编译器生成两张系统镜像需要的 8 个文件。
- [SYSTEM_EXT 成员](docs/SYSTEM_EXT_B_MEMBERS.md)记录源码和原厂文件来源。[装配历史](docs/SYSTEM_EXT_HISTORY.md)解释各阶段依据和真实父版本。
- [ODM XR APEX](docs/ODM_XR_APEX_USAGE.md)记录原厂基础、各版本修改和最终身份。五个分区的双份验收命令集中在[分区验收记录](docs/B_SLOT_VERIFICATION_STATUS.md)。
