# VRX 板级启动、早期 USB 调试与恢复

[系统架构](README.md) · [运行控制图](08-runtime.md) · [原厂依据](07-review.md) · [显示与充电](04-display.md)

**P0 先建立独立恢复和早期调试入口。** 指定的开发主机是当前 Windows 电脑。在没有历史授权、Quest 框架尚未就绪、手柄也未配对的首次正常启动中，原生依赖就绪后，这台电脑应能通过 USB 获得经过认证的 Root Shell。

## 哪些部分随主板启动

| 阶段 | 负责方 | 需要确认的事实 |
| --- | --- | --- |
| 上电与启动模式 | S1154 引导链、主板、电源 | 实际板号、分区表、活动槽、挂载与签名要求。关机插电走 [VRX 充电模式](04-display.md)，不依赖 Quest 框架 |
| 硬件初始化 | VRX 内核、DTB、DTBO、模块、基带、DSP 与外设固件 | 生效的设备树、面板、传感器、无线接收器、USB 控制器及电源状态。固件、板级配置、设备密钥和工厂标定保持本机配套 |
| 原生启动 | Android init、VRX USB 设备模式与调试服务 | 挂载必要文件系统，启动唯一的 adbd，验证只读信任表、认证库和 USB 枚举。此路径不等待系统界面 |
| 系统与 XR | Quest Pro v74 框架和原厂服务 | 按真实能力注册接口，核实 VINTF、链接命名空间、SELinux、APEX、ART 和服务实例。控制器管理接管每手配对，Quest 2 追踪服务建立地图 |

## 当前开发电脑如何在无界面时获得授权

1. **构建前确认身份。** 指定当前 Windows 用户的 ADB 公钥，默认来源为 `%USERPROFILE%\.android\adbkey.pub`。按公钥首字段解码后的字节核对完整 SHA-256，确认与开发机实际使用的 ADB 身份一致。首次确认后将公钥和预期指纹作为项目内受保护的本机输入。电脑名称、登录名和 USB 序列号不能代替公钥。主机私钥始终留在该电脑。
2. **随调试固件提供信任表。** 仅将指定开发主机的公钥放入目标系统启动时可读的 `/adb_keys`。它与保存在 `/data/misc/adb/adb_keys` 的交互授权独立。公钥缺失、意外变更或成品未包含预期条目时，停止交付。不得自动信任构建机、备份中的主机或整个目录。
3. **在系统界面之前启动。** 由 init 在必要挂载、adbd 及其依赖可用时启动调试通道。由 VRX USB 控制器提供设备模式和 FunctionFS，等端点就绪后通过 ConfigFS 绑定控制器。核对 APEX 激活、服务覆盖关系、密钥文件标签和 USB 属性，避免框架接管 USB 时撤掉调试功能。不得等待开机完成、账号、佩戴、配对、6DoF 或授权弹窗。
4. **分开验证身份和权限。** 保持 `ro.adb.secure=1`，主机必须证明持有匹配的私钥。调试版 adbd 的目标是已认证会话第一次执行 `adb shell id` 就显示 `uid=0(root)`，无需手动切换。普通应用无通用 `su` 入口，保留 SELinux 强制执行。仅启用 USB 调试，默认关闭网络监听。
5. **其他电脑和撤销。** 未知主机在无界面时保持未授权。系统就绪后沿用 Android 确认、拒绝、记住与撤销流程，弹窗不得阻断手柄首配。界面授权也意味着授予该电脑调试 Root。清除用户授权不会撤销固件内的开发公钥。更换电脑、重建密钥或密钥遗失时，须显式更新本地信任输入并重新部署所有含旧公钥的镜像，确认旧钥不再生效。

[AOSP 调试构建说明](https://android.googlesource.com/platform/bootable/recovery/+/refs/heads/android12-mainline-permission-release/)描述了通过 `PRODUCT_ADB_KEYS` 生成 `/adb_keys` 的机制，标准 user 构建会过滤该输入。本项目从 Pro 的 user 原件移植，必须核实装配后的实际路径及启动行为。原厂文件中的路径证据见[原厂核对](07-review.md)。

## 黑屏时按最早可工作的层级判断

| 故障位置 | 可使用的入口 | 验收依据 |
| --- | --- | --- |
| 未进大厅、首配卡住、显示服务异常或框架未就绪 | 当前开发机经 USB 认证，前提是原生调试依赖已经就绪 | 无需看屏或操作手柄即可取得 Shell、启动日志和服务状态。记录调试连接与框架就绪各自的时刻 |
| USB 已枚举但未授权、离线或没有 Root | 分查主机身份、信任表、adbd 启动、认证和权限域 | 区分枚举、认证、Shell 身份和日志访问四个结果。未通过认证时不依赖该连接取证 |
| 正常系统挂载、APEX 激活或 adbd 本身失败 | 核对 VRX 独立 Recovery、引导模式和可用的持久日志 | 单独确认真实可用的进入方式和能力。只能侧载的 Recovery 不算调试 Shell，不能假定它继承系统授权 |
| 内核、引导链或 USB 控制器未工作 | 依靠已核实的板级日志和独立恢复通道 | 先验证无画面时能识别目标、读取故障线索并恢复匹配的 VRX 分区。此阶段不能承诺 ADB 可用 |

**首轮验收**覆盖首次无历史授权、无界面、保留数据重启、正常进系统、拔插和休眠唤醒。[VRX USB 规则](../../inputs/vrx_1154/filesystem/vendor/etc/init/hw/init.qcom.usb.rc)会从厂商持久属性更新系统 USB 配置。明确 init 和框架接管前后的生效顺序，确认调试功能不会被已保存的 USB 模式覆盖。分别记录指定主机与未授权主机的枚举、认证和 Shell 身份，区分已有授权缓存与固件公钥生效。独立恢复能力单列核实。

## P0 按接口保留服务

[Pro 传感器服务](../../inputs/quest_pro_v74/filesystem/odm/etc/init/vendor.oculus.hardware.sensors@1.0-service.rc)同时提供多个接口。将每个实例的消费者、服务声明、注册、权限和停用条件一起处理。不能按进程名整组删掉眼脸相关服务。当前已移除依赖眼脸灯控的 Pro 追踪程序和可通过属性启动的 sensorproxy。[Quest 2 追踪服务](02-tracking.md)要求手柄提供者在查询时就绪。该要求与用户是否已经配对手柄分开处理。唯一服务注册表为 [vrx-services.json](../../device/vrx-services.json)，装配报告写入 `sensors.service_registry`。

| 功能 | 机型处理 | 验收 |
| --- | --- | --- |
| 头显 IMU | [vrx-imu](02-tracking.md#头显惯性服务)通过 SSC 发现三路传感器，提供 `IImu/default` 的 FMQ 路径 | 记录原厂通道选择、注册、打开、首样本、队列消费、停止和重新打开 |
| 相机与控制器 | [vrx-camera](02-tracking.md#quest-相机提供者)在 system_ext 提供 `ICameraProvider/default` 的灰度世界追踪路径；[vrx-controller](03-controllers.md)在 vendor 提供 `IControllerProvider/default` | 逐一完成注册、打开、首样本、停止和重新打开。检查每个消费者使用的实例；双 RGB 尚未接入 |
| 电源与同步 | 由[佩戴服务](02-tracking.md#佩戴状态)提供 `IPowerstate/default`；`IExternalTimingProvider`、`IMag`、`IIad` 和 `IZapper` 在注册表中明确为无提供者 | 逐项明确必要能力、真实来源、单位及不可用时的处理。无真实来源的功能不得虚报 |
| 眼动、面部、磁吸底座 | 收回 `IFaceEyeTrackingLed`、`IDock` 以及 Pro 共享传感器、`sensorproxy`、充电底座服务的注册和二进制；注册表检查无残留 `.rc` 启动、等待或重启引用 | 引导和设置不再等待不存在的硬件。相机、手柄、佩戴检测和 USB-C 充电保持可用 |
| 进程生命周期 | 四个提供者按独立进程声明，`oneshot` 且无 `onrestart`；原厂共享传感器服务的跨校准、MR、追踪和代理重启关系不进入装配 | 终止受影响会话，标明失效并保留首个错误。重新绑定后只接收新会话数据，不加重启守护进程 |

首次合并 Pro 用户空间与 S1154 ODM 时还必须随 ODM 保留 `/odm/etc/thread_priority.cfg` 和 `/odm/etc/permissions/privapp-permissions-com.meta.xr.xml`：前者是 `vrdevicemanagerserver` 线程策略的必要配置，后者是 `com.oculus.systemdriver` 通过框架特权权限白名单检查的必要条件。`vrx-camera` 的死亡回调必须持有 `sp` 强引用，否则 `linkToDeath()` 返回后会提前释放回调并在 `registerMuxModeTransitionCallback` 中崩溃。以上问题由离线构建、整图装配和严格策略检查覆盖；实际启动是否完成仍需以设备上的 `sys.boot_completed` 和服务日志为准。

## P0 到 P1 的首次使用

P0 用接收器读回左右手绑定、按键与电量，确认联网、时间和授权服务可达。P1 显示可用后进入真实配对流程，验证账号和环境目录能否通过官方渠道使用。需要追踪的教程在 P4 验证，P7 从首次开机完整走通。

- **保留 Quest 原生引导。** 由控制器服务先读左右手实际绑定，直接呈现对应的[联想手柄步骤](03-controllers.md)。引导自身能启动接收器配对，不要求先进入大厅或先用待配对的手柄点按钮。已绑定则走激活，再显示实际操作教程。沿用 Quest 对相应步骤的完成检查，禁止把绑定标志写成已激活或直接跳过手柄教学。
- **移除眼动、面部追踪。** 在机型能力、相机清单、服务启动、权限声明、XR 扩展枚举、隐私项、设置和首次引导同时处理。移除仅为内向相机服务的依赖，不等候不存在的传感器，不返回伪造视线、表情或标定成功。检查使用眼动的动态注视点渲染是否能按原厂无眼动配置工作。保留头部追踪、手势、正常视距和镜片调整引导。
- **取消磁吸底座前置条件。** 移除 Touch Pro 底座检测、手柄磁吸充电、取下激活和相关动画、通知与等待条件。头显沿用 VRX USB-C 充电状态和电源保护，手柄引导使用 AA 电池与真实电量。首次设置、切换语言、恢复设置及中途重启后均不再要求底座。
- **保留真实的账号、许可和安全步骤。** 仅改机型相关条件。逐项检查引导完成后进入原厂大厅，设置、通知和教程使用相同的设备能力。断电重入时重新读取硬件状态和已完成的步骤。

## 调试服务选型

从各自的原厂 SYSTEM 分区读取 `/system/build.prop` 和实际 `adbd`。表中属性是离线文件值，开机后还要核对最终属性、挂载和启动进程。

| 原件 | 系统类型 | `ro.secure` / `ro.debuggable` | `ro.adb.secure` | SYSTEM 中的 USB 默认值 | adbd 组织形式 |
| --- | --- | --- | --- | --- | --- |
| VRX S1154 B | user | 1 / 0 | 1 | none | 展开的 APEX，2,236,208 字节 |
| VRX S1188 A | userdebug | 1 / 1 | 本文件未列出 | adb | 展开的 APEX，2,236,296 字节 |
| Quest Pro 与 Quest 2 v74 | user | 1 / 0 | 1 | none | 封装的 `com.android.adbd.apex`，内部程序均为 2,220,144 字节 |

三组均为 SDK 32。S1188 其他分区也有 USB 默认值，缺少一个属性不能证明认证已关闭。三个版本的程序中都有 Root 请求相关文本，能否提权仍取决于实际构建、启动参数和策略。参见 [AOSP 对 Root 与降权的说明](https://android.googlesource.com/platform/packages/modules/adb/+/refs/heads/main/docs/dev/root.md)和 [Android USB 调试授权说明](https://developer.android.com/tools/adb)。

Quest Pro 的 adbd 与 APEX 依赖一起评估。若发布版会强制降权，仅在该系统中集成匹配 Android 12L 的可调试组件，核实签名、启动参数、服务定义、权限域和功能。S1188 只提供调试对照。系统中只注册一个 adbd，单独核实诊断权限，UID 0 本身不保证分区可写。

## P0.5 当前离线装配

`system_b` 已按这套单一调试策略生成，配方和检查位于 [vrx_adbd.py](../../tools/vrx_adbd.py)，SELinux 增量位于 [vrx_adbd.cil](../../src/hardware/vrx_adbd.cil)。以下是镜像内静态事实与离线检查结果，不代表已经上机通过。

| 项目 | 当前装配事实 | 离线检查 | 仍待实机确认 |
| --- | --- | --- | --- |
| 构建标识 | `ro.build.type=userdebug`、`ro.debuggable=1`、`ro.secure=1`、`ro.adb.secure=1` | `build`、`assembly` 逐项核对单值 | 开机后的最终 `getprop` |
| 默认 Root | `/system/build.prop` 设置 `service.adb.root=1`；Android 12L init 在 USB 属性触发前加载该非只读属性，adbd 首次启动即读到 Root 请求 | 构建属性检查；核对 AOSP 12L `PropertyLoadBootDefaults` 与 `adbd` 降权条件 | 指定主机认证后的首次 `adb shell id` |
| 主机认证 | `/adb_keys` 只含登记的开发机公钥，权限 `0640`、属主 `root:root`、标签 `u:object_r:adb_keys_file:s0`；私钥不在镜像或 Git 中 | 与项目内登记公钥逐字节比较、SHA-256 核对 | 无历史授权主机认证与陌生主机拒绝 |
| 唯一 adbd | `init.usb.rc` 只保留可覆盖占位服务；`com.android.adbd.apex` 内 `/etc/init.rc` 覆盖为 `/apex/com.android.adbd/bin/adbd --root_seclabel=u:r:su:s0`。系统内无 `/system/bin/adbd`，全部分区只声明一个 `adbd` 服务 | 扫描五分区 `.rc`、读取 APEX 内服务块和单一可执行文件；程序大小 `2,220,144` 字节，SHA-256 `5c3ad2832a18192a39a6a0489776f947852e29c8e2925a2f08dca0d846968bdb` | 开机实际进程路径、服务覆盖、APEX 激活和重启接管 |
| 权限域 | Pro v74 的 user 策略没有 `adbd → su` 分支。增量只加入 `allow adbd self setcurrent`、`allow adbd su dyntransition`、`typepermissive su`，并把原有针对 `adbd` 的 neverallow 目标收窄为 `domain - su` | `policy` 严格编译退出码 0、冲突 0；全局强制模式未关闭，其他域仍强制执行。`su` 只可由已认证 adbd 进入且镜像内没有通用 `su` 程序，属于 AOSP userdebug 的标准调试域 | 内核装载新策略、`getenforce`、`adbd` 切换域是否实际成功 |
| USB 与网络默认 | 系统与厂商持久 USB 默认均为 `adb`；S1154 `init.qcom.usb.rc` 在 boot 阶段应用，Pro 的 ConfigFS 与旧路径都在 `sys.usb.config=adb` 时启动 adbd。未设置 TCP、监听地址或 Wi-Fi ADB 默认值 | 检查两条 `start adbd` 触发、厂商属性写入链、全部 `.prop` 中无网络 ADB 默认值；`assembly` 同时检查系统/厂商默认值 | 首次枚举、拔插、休眠唤醒、框架接管后的持续在线 |

`assembly` 将上述结果写入 `early_usb_debug`，并保留 `root_verified=false`、`fresh_boot_verified=false` 与 `device_verified=false`。当前只完成了离线装配和策略验证；`P0.5` 仍需在目标机上完成无历史授权首启、认证后首个 Shell 为 UID 0、陌生主机未授权、保留数据重启、框架接管和网络监听关闭的实测。

## 什么时候需要下沉到驱动

| 可复现的缺口 | 优先调查位置 | 改动成立的证据 |
| --- | --- | --- |
| 手柄只一侧唤醒或无线样本断续 | 活动 DT 的 Nordic SPI、IRQ、电源与休眠引脚，`jsrequest`、`jsmem`，实际绑定的 HAL | 逐手对照中断、收包、共享内存序号和 Quest 消费时刻，确定最早停在哪一级 |
| 两组相机不同相或时间偏移 | OV7251 主从配置、相机请求管理、同步触发、帧起始与曝光记录 | 采集时已不同步才调整触发与传感器参数。若驱动交付正确，改上层分发 |
| 头动时世界漂移 | 头显 IMU 硬件时间、传感器服务、DSP 样本计数与时钟换算 | 在已知运动下量出原始数据、转换后数据和光学观测的偏差 |
| 重影或中线断层 | 面板选择、方向、SDE 刷新事件、行扫描与图形缓冲栅栏 | 记录相同帧号从提交到面板扫描的延迟，查出卡点 |
| 关机图标完全不受 Android 改动影响 | 上电启动阶段、板级显示初始化、充电模式入口 | 先确认显示者是否在 Linux 之前，再确定需要改的镜像 |

仅凭已有镜像不能保证具备内核、无线 MCU 或 DSP 的可重编源码。若证据指向这些层，先核对对应版本源码、工具链、模块 ABI、合法加载方式和恢复通道。需要做物理测量时，优先使用可移除的夹具、光电探头和外部高速记录。改变镜头或传感器安装位置后必须重新标定，原出厂参数不再适用。
