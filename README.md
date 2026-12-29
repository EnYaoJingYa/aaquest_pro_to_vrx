# Quest Pro 系统移植到 ThinkReality VRX

## 项目目标

本项目把 Quest Pro v74 系统移植到 Lenovo ThinkReality VRX，目标是做成一套**面向 VRX 硬件定制的 Quest 系统**：

- 保留 Quest 原厂大厅、环境、面板、应用、Guardian 和用户交互
- 使用 VRX 的屏幕、IMU、相机、工厂校准和联想手柄
- 通过可追溯的源码、配方、锁文件和离线验证生成五张 B 槽逻辑镜像
- 不用空实现、占位能力、伪造身份或静默降级制造“已经可用”的假象

## 分支路线

本 README 对应当前 `main` 分支。两条分支不是同一架构的先后版本，也不自动合并：

| 分支 | 路线 |
| --- | --- |
| `main` | 保留 VRX S1154 原厂设备侧实现（vendor/odm、内核、驱动、QVR/QXR、传感器和设备服务），在 Quest Pro v74 的系统层编写接口适配，让 Quest 上层通过原生接口使用 VRX 硬件能力 |
| `feature/vrx-native-quest` | 另一条独立重写路线：确立“VRX 专属 Quest”架构，移除旧适配实现；以 Quest Pro v74 提供框架、应用和 MR/XR 合成，追踪与手柄采用 Quest 2 v74 路线，并在 `src/hardware/` 实现 Quest 原生硬件接口 |

Quest 2、Quest 3 和 VRX S1188 的镜像或文件在当前 `main` 中只作为硬件、键位、显示和追踪行为对照，不代表 `main` 运行 Quest 2 的追踪栈。

## 硬件与系统基线

| 基线 | 用途 |
| --- | --- |
| Quest Pro v74 | 上层系统、Quest 服务、XR 合成器、Guardian、大厅和交互 |
| ThinkReality VRX S1154 | 目标硬件、设备树、驱动、时钟、显示、传感器和外设基线 |
| Quest 3 v74 | 显示合成、机身键、手柄和硬件行为对照 |
| Quest 2 / Quest 3 / VRX 硬件资料 | 灯环手柄、相机配置和定位方案对照参考 |
| VRX S1188 | userdebug 与启动行为调试参考，不替代 S1154 默认底板 |
| Google VNDK 30 APEX | 锁定的通用系统依赖 |

## 架构概览

```text
Quest Pro v74 原厂上层
├── 大厅、环境、2D 面板与 XR 应用
├── Guardian、TrackingService 与控制器管理
└── VrDriver / XR 合成器
                    │
             调用 Quest 原生系统接口
                    ▼
main 分支：在 Quest Pro 系统层编写接口适配
├── system / system_ext 中的相机、IMU、手柄和显示接口
├── 工厂校准、坐标变换、时间映射与缓冲管理
├── 服务启动、SELinux、设备声明和资源覆盖
└── 五张 B 槽逻辑镜像配方与可复现装配
                    │
              保留并调用 VRX 原厂能力
                    ▼
ThinkReality VRX S1154 原厂底层（保留）
├── 内核、设备树、基带、DSP 与外设固件
├── QVR / QXR、相机、传感器与 Nordic 接收器
└── vendor / odm 设备服务、双眼面板、SDE、供电与系统外设
```

完整的 `main` 分支模块边界、运行控制图和故障排查路径见[系统架构与适配边界](docs/architecture/README.md)与[运行控制图](docs/architecture/08-runtime.md)。`feature/vrx-native-quest` 分支的路线以该分支自己的 README 和 `docs/architecture/` 为准。

## 当前实现与镜像

当前仓库已经实现或包含：

- 五张 B 槽逻辑镜像的离线源码构建：SYSTEM、SYSTEM_EXT、PRODUCT、VENDOR、ODM
- `super.img` 6 GiB Virtual A/B 几何装配与变更镜像导出
- 相机、IMU、手柄、追踪、显示同步、Guardian、启动与恢复适配源码
- `open-dev` 调试模式：USB ADB 默认开启、默认 Root shell、无固定 `/adb_keys`
- VRX 手柄配对、解绑、重连、单侧换绑和手持资源提示改造
- 依赖图并发构建、输入锁、镜像结构验证和离线回归测试
- `import-assets` 资源包导入与 SHA-256 完整性校验

可生成的主要产物：

| 产物 | 默认构建位置 |
| --- | --- |
| SYSTEM B | `out/system_b/source-<运行名>/system_b.img` |
| SYSTEM_EXT B | `out/system_ext_b/source-<运行名>/system_ext_b.img` |
| PRODUCT B | `out/product/source-<运行名>/product.candidate.img` |
| VENDOR B | `out/vendor_b/source-<运行名>/vendor.candidate.img` |
| ODM B | `out/odm_b/source-<运行名>/odm.img` |
| 完整候选 | `out/firmware/<运行名>/` |

`out/` 不进入 Git。离线检查、双份构建和镜像结构结果记录在[镜像验收状态](docs/B_SLOT_VERIFICATION_STATUS.md)。

## 当前限制与待实机验证

- 离线编译、文件系统检查和整图验证不等于实机功能通过，最终结果以头显佩戴测试为准
- 手柄位姿对齐、遮挡/超时恢复、左右手独立唤醒与重连仍需逐项实机确认
- Guardian 地面确认、原地/房间边界绘制、空间锚点和跨高度绘制仍需逐项实机确认
- 快速转头重影/撕裂、透视显示、摘戴、休眠唤醒和长时间稳定性仍需持续验证
- 候选镜像尚未作为经过 AVB/OTA 兼容性验证的正式刷机包发布
- 工厂校准与设备唯一密钥和参考机绑定；给其他 VRX 构建前必须换用该设备的真实校准
- `open-dev` 允许任何能接触 USB 的主机取得 Root，只适用于开发调试，不适合普通用户环境

详细范围见[功能验收](docs/FUNCTIONAL_ACCEPTANCE.md)、[B 槽镜像验收](docs/B_SLOT_VERIFICATION_STATUS.md)和[架构故障证据](docs/architecture/07-review.md)。

## 仓库结构

| 目录 | 内容 |
| --- | --- |
| `src/` | 适配服务、原生程序、Java 应用、SELinux 策略与组件源码 |
| `recipes/` | 五张逻辑镜像、XR APEX、ART、布局与装配配方 |
| `tools/` | 构建入口、资源导入、核验、索引和诊断脚本 |
| `tests/` | 离线组件、镜像、布局、控制器和相机回归测试 |
| `docs/` | 架构图、构建说明、镜像基线、开发环境和验收状态 |
| `manifests/` | 输入锁、版本基线、资源包清单与哈希 |
| `inputs/` | 原厂输入说明；设备校准和开发签名材料保存在仓库中 |
| `reference/` | 原厂资料索引说明；确认版逆向资料由资源包恢复 |
| `toolchain/local/` | 本地 Python、Android SDK/NDK 和 ext4 工具，由资源包恢复 |
| `out/` | 镜像、日志和构建中间产物，不进入 Git |

## 开发者快速开始

环境要求：Windows x64、PowerShell 7、ASCII 工程路径，约 60 GiB 可用磁盘空间。

### 1. 克隆仓库

```powershell
git clone https://github.com/EnYaoJingYa/aaquest_pro_to_vrx.git
cd aaquest_pro_to_vrx
```

### 2. 下载并导入资源包

资源包文件名：`aaquest_pro_to_vrx_dev_assets.zip`（约 9.70 GiB）

- 百度网盘链接：https://pan.baidu.com/s/1ZrKI0fpUCF6CbGfHLFoKAA?pwd=1na2
- 提取码：`1na2`
- 完整性信息：[manifests/developer-assets.json](manifests/developer-assets.json)

```powershell
.\vrx.ps1 import-assets -Archive D:\Downloads\aaquest_pro_to_vrx_dev_assets.zip
```

脚本会核对资源包大小和 SHA-256，再解压到 Git 忽略的 `inputs/`、`toolchain/local/` 和确认版 `reference/local/`。

不要先手动解压资源包；保留 `.zip` 原文件并用 `import-assets` 导入，才能完成完整性、白名单和目录穿越检查。

### 3. 检查、测试和构建

```powershell
.\vrx.ps1 check
.\vrx.ps1 test
.\vrx.ps1 plan -Target system-ext-b
.\vrx.ps1 build -Target system-ext-b -RunName dev-001
```

完整说明见[开发环境准备](docs/DEVELOPER_SETUP.md)、[脚本与参数速查](docs/SCRIPTS.md)和[镜像配方](recipes/images/README.md)。

## 文档与架构图

- [系统架构总览](docs/architecture/README.md)
- [运行控制图](docs/architecture/08-runtime.md)
- [构建与分区](docs/architecture/01-build.md) · [相机与追踪](docs/architecture/02-tracking.md) · [手柄](docs/architecture/03-controllers.md)
- [显示与合成](docs/architecture/04-display.md) · [透视与边界](docs/architecture/05-guardian.md) · [启动与恢复](docs/architecture/06-startup.md)
- [硬件对照清单](docs/architecture/09-hardware-comparison.md)
- [SYSTEM 镜像](docs/SYSTEM_B_USAGE.md) · [SYSTEM_EXT 镜像](docs/SYSTEM_EXT_B_USAGE.md) · [PRODUCT 镜像](docs/PRODUCT_B_USAGE.md) · [VENDOR 镜像](docs/VENDOR_B_USAGE.md) · [ODM 镜像](docs/ODM_B_USAGE.md)
- [原厂输入说明](inputs/README.md) · [参考资料说明](reference/README.md) · [测试说明](tests/README.md)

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

使用 Windows x64 和 ASCII 路径。新环境先克隆本仓库，再运行 `.\vrx.ps1 import-assets` 导入资源包。Git 管理源码、配方、锁、测试、文档、设备校准和开发签名材料；资源包管理大型原厂输入、工具链和确认版逆向资料。

- [原厂分区与逆向资料](reference/README.md)说明 Quest Pro v74、Quest 3 v74、VRX S1154 和 S1188 调试参考。另用已批准的原版 Google VNDK 30 APEX。校准来自锁定的本机 persist；确认版逆向资料由资源包恢复到 `reference/local/`，完整检索页可在拥有全部历史资料时重新生成。
- [Python 与 Unicorn](docs/LOCAL_PYTHON.md)、[Android 工具链](docs/LOCAL_ANDROID_SDK.md)与本机签名凭据在工程本地使用。
- [镜像配方](recipes/images/README.md)和[专项测试](tests/README.md)用于定位失败。构建入口只生成和核对文件，不刷机。
