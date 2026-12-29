# Quest Pro 系统移植到 ThinkReality VRX

在工程根目录用 PowerShell 7 执行 `.\vrx.ps1 build`。默认离线构建一份 Virtual A/B 固件候选，自动生成运行名。删除整个 `out` 后可重新构建，需保留工程内的原厂输入、工具链、签名材料和 `reference/local/vrx_1154`。

## 首次拉取与导入资源

GitHub 仓库包含源码、配方、测试、文档和设备校准/签名材料；大型原厂分区、工具链和确认版逆向资料存放在 `aaquest_pro_to_vrx_dev_assets.zip`。从共享位置下载资源包后只需执行：

```powershell
.\vrx.ps1 import-assets -Archive D:\Downloads\aaquest_pro_to_vrx_dev_assets.zip
.\vrx.ps1 check
.\vrx.ps1 test
```

脚本会核对 [资源包锁](manifests/developer-assets.json) 的大小和 SHA-256，再解压到 Git 忽略的 `inputs/` 和 `toolchain/local/`。详细说明见 [开发环境准备](docs/DEVELOPER_SETUP.md)。

## 输出保留规则

`.\vrx.ps1 build` 和 `tools/build_sources.py` 按目标只保留最新成功的一版。运行名用来区分构建过程，指定运行名也执行替换。查看 `out/latest.json` 的 `latest` 可找到当前运行名。

- 完整固件和加 `-IncludeStock` 的固件共用一个位置。单独生成的 super 及各分区可以独立更新。单编分区不改已经发布的整包，更新整包须再次执行完整构建。
- 新版完成后才清理被替换的旧版。失败时保留上次成功结果，中断后下一轮会重试清理。构建期间需要容纳新旧两版的空间。
- 保留当前分区复验依赖的源码构建结果。只清理统一入口登记的目录。独立运行配方、手动放入的资料和诊断日志不参与自动清理。遇到目录链接会停止清理。

## 日常开发与验证

五张逻辑镜像按当前源码构建。旧回读摘要仅作参考。原厂输入、工具链、签名和组件来源继续校验。开发时运行 `.\vrx.ps1 check` 和 `.\vrx.ps1 test`，再构建受影响的分区。

```powershell
.\vrx.ps1 build -Image system_ext.img -RunName pose-test
.\vrx.ps1 verify -Target system-ext-b -RunName pose-test
```

`verify` 核对本轮构建记录、分区大小、文件树、共享块和文件系统。可选 `-SecondRunName` 用于对照另一次构建。实机功能由佩戴者验证，记录显示、透视、追踪、手柄与休眠唤醒情况。详情见[手柄定位和镜像检查](docs/SYSTEM_EXT_B_USAGE.md#acceptance)。

## 固件和单张镜像

通过 `-ArtBackend` 选择 ART 编译位置，其他构建步骤均在 Windows 执行。默认 `windows` 完全离线。`quest` 需要 PATH 中有 adb，且仅连接一台已授权的 USB Quest Pro v74。构建会校验设备型号、版本、编译器、启动镜像及服务 JAR，在头显临时目录内编译并取回产物，清理当次临时文件。不会安装应用或刷机。设备不匹配时停止。

```powershell
.\vrx.ps1 build -ArtBackend windows
.\vrx.ps1 build -ArtBackend quest
.\vrx.ps1 build -Image system.img -ArtBackend quest
.\vrx.ps1 build -Image system_ext.img -ArtBackend windows
```

SYSTEM 默认采用 `open-dev` ADB 模式：USB 默认启用、`ro.adb.secure=0`、默认 Root shell，并移除固定 `/adb_keys`。需要保留固定主机公钥认证时使用 `-AdbMode secure`。`open-dev` 是开源开发和调试模式，任何能接触 USB 的主机都可取得 Root；不要把它当作面向普通用户的安全默认值。

只构建 PRODUCT、VENDOR、ODM 或原厂直用分区时不需要 ART，选择 `quest` 也不会连接设备。单独生成 `super.img` 时请在 `out/firmware/<运行名>/` 查找。

| 需要的输出 | 命令 |
| --- | --- |
| 只导出相对 VRX 1154 原厂有变动的镜像 | `.\vrx.ps1 build` |
| 导出全部系统镜像并附带原厂配套分区 | `.\vrx.ps1 build -IncludeStock` |
| 仅构建 super.img，初始数据在 B | `.\vrx.ps1 build -Image super.img` |
| 仅构建 super.img，初始数据在 A | `.\vrx.ps1 build -Target super-a` |
| 单张开发镜像 | `.\vrx.ps1 build -Image system_ext.img` |
| 单张 A 槽镜像 | `.\vrx.ps1 build -Image product_a.img` |
| 单张原厂启动分区 | `.\vrx.ps1 build -Image boot_b.img` |

固件目录为 `out/firmware/<运行名>/`。其中 `super.img` 保留 VRX 的 6 GiB 几何，十个逻辑分区表项共用一个物理分区。默认五张兼容系统镜像写在 B，A 的五项初始大小为 0，预留给 Virtual A/B 更新。没有两套同时可引导的系统。单张开发镜像输出在 `out/images/<运行名>/`，A 和 B 使用相同的系统内容。单张导出不修改现有 super。

默认导出数量由内容决定。每张逻辑镜像与 VRX 1154 原厂 B 分区的锁定 SHA-256 比较，`super.img` 单独与原厂整图比较。与原厂相同的镜像不复制到本轮固件目录。即使没有变化，也生成 `manifest.json`，其中 `exported_images` 列出已导出的文件，`skipped_unchanged` 列出比较后跳过的文件。这个筛选只影响最终导出，不跳过构建依赖。12 月 18 日回读只用于历史对照。

`-IncludeStock` 同时导出未变化的系统镜像和 56 张原厂配套镜像，可与 `-ArtBackend quest` 同用。显式指定 `-Image` 时始终输出所选镜像。保留设备原有 GPT、校准、密钥和用户数据。未验证原厂 AVB 链对修改后分区的兼容性及设备启动、OTA 更新，禁止将候选目录当作已验证刷机包。

**从这里开始**　[脚本与参数速查](docs/SCRIPTS.md) · [源码位置](src/README.md) · [输入清单](inputs/README.md) · [验收状态](docs/B_SLOT_VERIFICATION_STATUS.md)

## 找脚本和看执行顺序

```powershell
.\vrx.ps1 list
.\vrx.ps1 list -Search 手柄
.\vrx.ps1 scripts -Search camera
.\vrx.ps1 plan -Target system-ext-b
```

`list` 查可构建的目标。`scripts` 查脚本路径、对应目标、工具用途或测试命令。`plan` 按实际顺序列出目标及依赖，省略 `-Target` 可预览完整固件构建。这三项都不创建输出，可加 `-Json`。

## 选一项构建

```powershell
.\vrx.ps1 check
.\vrx.ps1 test
.\vrx.ps1 build -Target imu-library,imu-service -RunName imu-check
```

省略 `-RunName` 会自动生成新名称。手动指定时用 1 至 21 个小写字母、数字或连字符，以字母或数字开头。每次构建换一个名称，多个目标用英文逗号分隔。

构建器按依赖图并发执行互不依赖的目标，默认最多 4 路；可用 `-Jobs N` 调整并发度（`-Jobs 1` 串行）。某个目标失败后不再启动新目标，并等待在途目标退出。

`-Image` 按文件名导出单张镜像，不能与 `-Target` 或 `-IncludeStock` 同用。下表是 `-Target` 的分区构建目录，也是 `verify` 读取的目录。默认导出筛选不会删除这些构建结果。

| 构建目标 | 主要内容 | `out/` 下的正式输出 |
| --- | --- | --- |
| [system-b](docs/SYSTEM_B_USAGE.md) | 系统底板、框架与 ART | `system_b/source-<运行名>/system_b.img` |
| [system-ext-b](docs/SYSTEM_EXT_B_USAGE.md) | IMU、相机、手柄、追踪和服务 | `system_ext_b/source-<运行名>/system_ext_b.img` |
| [product-b](docs/PRODUCT_B_USAGE.md) | 双眼视口和硬件声明 | `product/source-<运行名>/product.candidate.img` |
| [vendor-b](docs/VENDOR_B_USAGE.md) | 设备接口、标签和资源 | `vendor_b/source-<运行名>/vendor.candidate.img` |
| [odm-b](docs/ODM_B_USAGE.md) | XR、时钟、传感器和设备策略 | `odm_b/source-<运行名>/odm.img` |

## 单独复验五张 B 槽镜像

```powershell
$parts = 'system-b','system-ext-b','product-b','vendor-b','odm-b'
.\vrx.ps1 plan -Target $parts
.\vrx.ps1 build -Target $parts -RunName rebuild
.\vrx.ps1 verify -RunName rebuild
```

单分区复验时，构建和验收命令使用同一个 `-Target` 和运行名。查看 `out/source_build/<运行名>/result.json` 了解本次实际执行的脚本。日常验证不读取[历史回读](docs/LOCAL_MANUAL_REFERENCE.md)。

以上命令跳过固件导出。`verify` 只检查五个 B 槽逻辑分区，不检查整个 `super.img`、原厂配套分区或设备启动。五张逻辑镜像的核验要求见[验收规则](docs/B_SLOT_VERIFICATION_STATUS.md)。[实机功能](docs/FUNCTIONAL_ACCEPTANCE.md)仍待验证。

## 迁移开发环境

使用 Windows x64 和 ASCII 路径。新环境先克隆本仓库，再运行 `.\vrx.ps1 import-assets` 导入资源包。Git 管理源码、配方、锁、测试、文档和私有设备材料；资源包管理大型原厂输入、工具链和确认版逆向资料。

- [原厂分区与逆向资料](reference/README.md)和[本机索引](reference/local/INDEX.html)覆盖 Quest Pro v74、Quest 3 v74、VRX S1154 和 S1188 调试参考。另用已批准的原版 Google VNDK 30 APEX。校准来自锁定的本机 persist。
- [Python 与 Unicorn](docs/LOCAL_PYTHON.md)、[Android 工具链](docs/LOCAL_ANDROID_SDK.md)与本机签名凭据在工程本地使用。
- [镜像配方](recipes/images/README.md)和[专项测试](tests/README.md)用于定位失败。构建入口只生成和核对文件，不刷机。
