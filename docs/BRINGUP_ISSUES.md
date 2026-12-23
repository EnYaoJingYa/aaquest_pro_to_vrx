# 实机启动问题登记

本文件只登记已经由目标机日志确认、且会影响后续构建或部署判断的问题。镜像和完整日志留作本机验收材料，不进入版本库。硬件写入仍须遵守项目当前的部署授权范围。

## BR-001：`mrsystemservice` 的 cDSP 骨架与 DSP 侧模块

- **失败产物。** 2026-12-23 20:32 从 B 槽启动的调试镜像。ADB 在约 7.6 秒上线，`userdebug`、Root、Enforcing、`zygote`、`surfaceflinger`、`vrx-camera` 和 `vrdevice` 已运行；本记录形成时尚未观察到 `sys.boot_completed=1`。
- **已确认事实。** `mrsystemservice` 已加载 `/vendor/lib64/libhexagon.so` 并进入 `MrEngine_start`。`cdsprpcd` 能打开 `/vendor/dsp/cdsp/fastrpc_shell_3`。`mrsystemservice` 访问骨架目录时受到 SELinux 拒绝，随后对 `libhexagon_skel.so` 的查找返回不存在；远程装载最终报无法打开 DSP 侧 `oemconfig.so`，并以 `AEE_EUNABLETOLOAD (0x80000406)` 中止。
- **最早缺口。** 当前 vendor 配方只补了 Host 侧 `libhexagon.so` 和第一个 Hexagon 模块，缺少原版 `libhexagon.so` 实际请求的另外两个用户模块，也没有恢复 MRSS 对原厂无符号用户 PD 属性的读取。`oemconfig.so` 文本出现在旧链相同配置且骨架已经打开的日志中；旧移植链在只补用户模块和属性、保持 VRX `dsp_b` 不变后，曾实测 `hexagon_init`、`dfs_init`、`boltCvp_init` 均返回 0，并在保留数据普通重启后重复通过。该历史结果用于确定当前实现边界，不能替代当前五图组合的新实测。
- **本次修订。** vendor 装配现在原样加入 `libhexagon_skel.so`、`libdfs_skel.so`、`libboltCvp_skel.so`、`libc++.so.1` 和 `libc++abi.so.1`，核对 Hexagon ELF 与标签；新增独立 vendor init 动作，在 `sys.boot_completed=1` 后设置原厂 `persist.bolt.unsigned_pd=true` 并重启一次 `mrsystemservice`。策略只给原厂实际消费者读取该属性。没有替换 `dsp_b`、`fastrpc_shell_3` 或 Quest 的整组 DSP 动态模块。
- **离线结果。** 五图装配和严格策略编译通过，neverallow 冲突为 0；新 `vendor_b` 的 SHA-256 为 `9c3c2a84f2e89d1874a2997154a93ed66942dee79331276f615021b88e53437f`。镜像内五个 Hexagon 侧文件均为 `same_process_hal_file`，初始化动作文件为 `vendor_configs_file`。以上仍不是实机通过判定。
- **关闭条件。** 新镜像上确认五个文件的设备侧摘要和标签、属性最终值及 MRSS 对 `hexagon_init`、`dfs_init`、`boltCvp_init` 的实际返回。三个返回均为 0 后继续查原版标定连接、相机提供方与共享图像链；不能把模块初始化成功写成 MR 透视已经工作。
- **掉线归因。** 还需在设备上线时保存上次 pstore 和实时内核日志，区分服务中止后的正常重启策略、USB 掉线、内核异常或 DSP 子系统复位。当前证据不能把设备离线写成已经证实的 DSP panic。
- **实机关闭。** 2026-12-23 21:59 写入 B 槽后的日志确认三个模块分别返回 `0`，对应 `libhexagon_skel.so`、`libdfs_skel.so`、`libboltCvp_skel.so` 均成功打开。该用户空间模块层已经关闭；后续失败移到 IImu/HMDCalibration 和系统界面，不再归因于这三个 DSP 模块。

## BR-002：原版标定服务的头显相机流

- **历史失败。** 旧移植链在三个 DSP 模块均初始化成功后，MRSS 报 `Failed to get factory calibration. Reinit.`；当时原版 `calibrationserver` 因缺少 `ICameraProvider` 对象在构造函数中崩溃。该现象发生在 cDSP 初始化之后，不能与上一项混为同一个失败。
- **原版调用契约。** 对 v74 `calibrationserver` 的指令和字符串核对表明，它调用 `createCameraProvider()`，并以系统 `worldTracking`、用途 `iot`、调用者名 `CalibSvc` 取得头显流。原库对取流和属性分别报告 `No headset camera streams found` 与 `No CameraProperties found for CameraId`。调用者名由 HIDL 包装层保存，进入本项目的 `ICameraProvider::getStreamByPurpose` 后只剩系统和用途两个 HIDL 参数。
- **当前离线实现。** `vrx-camera` 已在 2026-12-23 20:32 的旧镜像中完成 `ICameraProvider/default` 注册。它支持 `iot` 等目标用途，提供 4 路相机属性、组合标定文件和 `getMetadata`、`prepareStream` 等流入口；这些返回值的设备侧解析尚未得到新日志确认。
- **本轮诊断。** `getStream` 与 `getStreamByPurpose` 现在记录请求用途、调用 PID/UID 和实际返回。`system_ext_b` 构建、五图装配和严格策略检查通过；当前镜像 SHA-256 为 `952f85e5072107d4a18896535bf0902aa42b59b4a93cedc84eebdb30b0e35ccc`，其中 `vrx-camera` 为 `f1b02ac036d3a45cfb9e9947592d8f43a42993dc9bdbe04edcb549c6e6e96171`。二进制内已核对两条新日志文本和 v74 虚表槽位。
- **构建门禁。** 相机配方现在从锁定的 v74 `calibrationserver` 和 `libvrsensors-hidlwrapper.so` 核对五个根字段/错误文本、两个包装层导出符号及六个消费者调用入口，并把原件摘要写入相机构建报告。供体改变或调用契约缺失时在构建阶段失败；该门禁不替代设备侧解析验证。
- **关闭条件。** 实机日志应确认 `CalibSvc` 取得 `iot` 流、返回四路属性、`getMetadata` 成功并进入原版解析；同时 MRSS 不再报取不到工厂标定。仅注册成功或单个日志出现不能替代这条完整链。若失败，按 `getStreamByPurpose → getProperties/getCalibrationData → getMetadata/prepareStream → HMDCalibration` 的首个错误继续定位。
- **2026-12-23 实机更新。** `calibrationserver` 已运行并等待 `IImu/default`，因此尚未注册 `HMDCalibration`；MRSS 的取标定失败不是相机 JSON 被拒绝。`vrx-imu` 每次被懒启动后 18–25 ms 以状态 3 退出，即 `discover_imu()` 失败。新版加入最多 20 次、间隔 250 ms 的有界重试，并记录 SSC 候选名称、厂商、类型、速率和匹配结果；下一轮先确认 `IImu/default` 注册，再观察标定链。
- **后续已启动现场。** 等待一段时间后 `vrx-imu`、`calibrationserver` 与 `vrx-camera` 均处于运行状态，服务表出现 `HMDCalibration`。`vrx-camera` 记录四次 `getProperties cameras=4`、相机 0–3 的 `getCalibrationData result=0 bytes=7989`，并成功返回 `worldTracking/mr_monochrome` 流。这关闭了“提供者没有被原版标定服务消费”的疑问；仍保留有界重试，使 IImu 不必依赖后续偶然的懒启动时机。

- **2026-12-24 实机更新。** 2026-12-23 23:49 的日志出现 `ServiceHost Registering HMDCalibration`；`vrx-camera` 收到 `getProperties cameras=6 tracking=4 color=2`，相机 0–5 的 `getCalibrationData` 均返回 `0` 和 7989 字节。原版标定服务取得 `iot` metadata（`result=0`，PID 1717，UID 1000），MRSS 取得 `mr_monochrome` metadata 并完成 `prepareStream`（均 `result=0`，PID 1720，UID 1000）。这关闭了提供者未被消费的疑问；这些日志证明标定传输，不证明相机图像或透视工作。
- **当前最早失败。** 同一链在 23:49:33.192 进入 MRSS 后报 `StereoCameraGeometries: Failed to update camera geometries: cannot parse JSON`，随后因 `Failed to initialize camera geometries from factory calibrations` 中止。故障已从取流和属性层推进到原版解析器消费标定文档的层级。
- **文档根因与修订。** `Platform::EnsureCalibration()` 生成相机 `SensorAndLens` 时，IR 在全局快门对象的右花括号后又多写了一个右花括号，提前关闭 `SensorAndLens`；RGB 也在滚动快门后多关闭一次。后续 `Resolution`、噪声、像素尺寸、位深和投影因而落在错误层级，相机对象也少一层收尾。现在仅关闭各自的 `Shutter`，并在每个相机末尾同时关闭 `SensorAndLens` 与相机对象。历史归档中同一结构的原版解析器已经接受过该文档；新实现仍须由本次 MRSS 实机日志确认，不能仅凭括号审查写成已关闭。
- **修复产物。** 含本次修订的 `system_ext_b` 已由源码重新构建，大小 1,336,267,520 字节，`e2fsck=0`，SHA-256 为 `bb8d0e120b240c958c5156df570a49b41789e98ef5bca43cd04129b4da8b40dc`；跨分区整树装配和严格策略检查均通过，后者确认 `policy_compiled=true`、版本 30、编译输出 1,120,830 字节。尚未据此宣称实机解析通过。
- **括号修复实机关闭。** 2026-12-24 00:18 写入后，MRSS 首先报一次 `empty calibration JSON`，45 ms 后重试记录 `Creating new rectified CameraGeometry`；此后未再出现 `cannot parse JSON` 或 `Failed to initialize camera geometries from factory calibrations`，进程继续运行并完成服务注册。`SensorAndLens` 嵌套修复关闭了解析致命中止；`Seacliff.conf` 缺失、在线标定和实际图像仍是后续独立问题，不能把本项写成透视通过。

## BR-003：启动动画、OpenXR 运行时与 USB 接管

- **实机现象。** 2026-12-23 21:59 新系统已出现 `FinishBooting` 和 `SurfaceFlinger: Boot is finished`，但屏幕持续停在 MetaOS 标识。`vr_bootanimation` 仍每约 33 ms 查询机型明确不提供的 `IIad`；`VrShell` 因找不到可用 OpenXR runtime broker 并以 `-51` 退出。Android 完成后 USB 又被框架切到仅充电，ADB 从主机消失。
- **已确认缺口。** Quest Pro 原厂 ODM 的两个 `/etc/openxr/1/active_runtime.*.json` 符号链接指向 `/apex/com.meta.xr/...`，当前 ODM 配方没有安装 `/etc/openxr`，而 Quest XR APEX 已经存在。厂商默认属性本身为 `adb`，但已有用户数据中的框架 USB 选择可在首次启动后覆盖它。
- **本次修订。** ODM 原样恢复两条 OpenXR 链接及目录元数据；vendor 新增 USB 诊断 init，在启动、持久属性恢复以及框架切到 `none`/`mtp` 时恢复只使用 USB 的认证 ADB；启动完成动作显式停止 `vr_bootanimation`。
- **离线关闭条件。** 已通过 ext4 整树、符号链接目标与属性检查、五图装配和严格策略编译。新镜像须在实机确认 `using global runtime file /odm/etc/openxr/1/active_runtime.aarch64.json`、VrShell 不再因 XR 运行时退出、MetaOS 标识退出、`sys.usb.config=adb` 在框架启动后保持。未取得这些日志前仍不能写成启动界面通过。
- **写入前现场。** 旧组合等待完成后达到 `sys.boot_completed=1`，Root、Enforcing、`vrx-imu`、`calibrationserver`、`HMDCalibration` 和 `vrx-camera` 均正常，`bootanim` 已停止；但 VrShell 仍因无法创建 XR session 退出，确认缺失 OpenXR 全局运行链接是留在 MetaOS 标识的直接原因。候选镜像为 `odm_b` SHA-256 `e8f2c1968a74c5685e401ce119cc4e5f91385eee1a10630f629b24bf394e5e97`、`vendor_b` SHA-256 `40f0696a0162e4e95ac301111a98336b8a19c775a138616eb6a8dd5d901c023c`，配套 `system_ext_b` SHA-256 `8929d3a1c506250abcec1b19c02bb6ba1acf9bdadbc305c3f78931add81b3f51`。
- **2026-12-23 23:49 实机更新。** 写入上述组合后，ADB 保持在线并达到 `sys.boot_completed=1`。OpenXR loader 在 23:49:35.515 明确记录 `RuntimeManifestFile::FindManifestFiles - using global runtime file /odm/etc/openxr/1/active_runtime.aarch64.json` 并尝试加载该文件；捕获日志中不再出现先前的 `Failed to create XR instance: -51`，VrShell 也持续运行。由此可以关闭“ODM OpenXR 链接未被使用”这一缺口，但本记录形成时没有取得可信的新画面，且用户此前确认旧镜像仍停在 MetaOS 标识，所以不能把运行时加载、VrShell 存活或启动动画停止写成显示与大厅通过。
- **黑屏与 USB 失联现场。** 用户确认 2026-12-24 00:18 的镜像已不再停在 MetaOS 标识，但当前一直黑屏；这是显示仍未通过的实测证据。框架前次启动明确尝试把 `sys.usb.config` 切到 `adb,xrsp`，而现有诊断动作只处理 `none`、`mtp` 和 `mtp,adb`。本次日志在启动阶段 1000 附近 00:18:11.646 突然结束，设备此后未重新枚举，主机无 ADB 注册声。下一修订增加对已观测值 `adb,xrsp` 的恢复，写入后必须确认 ADB 跨过该框架切换并持续在线。
- **USB 实机关闭。** 增加 `sys.usb.config=adb,xrsp` 触发后，后续多次普通重启均保持 `sys.boot_completed=1`、`sys.usb.config=adb`，主机持续枚举 ADB；00:18 的启动完成后失联不再复现。该结果只关闭 USB 传输保持问题，不等于黑屏或显示通过。

## BR-004：`vrx-controller` 在 Nordic 内存事务中中止

- **当前最早失败。** 2026-12-24 00:18:07.754，工厂 Nordic 服务进程 1065 记录 SELinux 拒绝：`scontext=u:r:vrx_controller:s0` 使用 `hal_allocator_default` 提供的 `/dev/ashmem...` FD。随后 00:18:07.758 Binder 记录事务失败，主线程上的 `vrx-controller`（PID 2844）在 `hal_nordic_client_get_memory.cfi+208` → `NordicSession::create+96` 路径因未检查的 HIDL `FAILED_TRANSACTION` 中止，并约每秒重复一次。该崩溃早于 TrackingService 随后的 SIGSEGV，不能把两者混为同一根因。
- **本次修订。** 原厂平台策略只给 `hal_allocator_client` 授予 `hal_allocator_server:fd use`；迁移后的控制器域不属于该属性。策略现在只给 `vrx_controller` 对实际目标 `hal_allocator_server` 增加 `fd use`，不加入完整 allocator 客户端集合，也不扩大到其他服务。关闭条件是 Nordic `get_memory` 返回有效映射、控制器进程不再以该回溯中止，并继续验证 `IControllerProvider` 注册与后续追踪接口。
- **事务与映射实机关闭。** 补权限后，`hal_nordic_client_get_memory` 返回 FD 9、声明 512,008 字节，SELinux 不再拒绝，HIDL `FAILED_TRANSACTION` 和 `vrx-controller` SIGABRT 消失。诊断随后发现 ashmem 实际容量为页取整后的 516,096 字节；实现曾错误要求二者相等。改为“ashmem 容量不得小于 512,008，仍只映射请求长度”后，映射阶段通过，`Nordic mapping failed` 不再出现。两项修复只恢复到真实库存握手，不注册空 provider、不伪造手柄。
- **剩余诚实错误。** 库存握手现在直接暴露硬件/原厂生命周期错误：`vrx-controller` 记录 `Nordic discover reply ... hex=696e76616c64204d41430a`（`invalid MAC\n`），随后为 `host power off\n`，并按既有严格逻辑报 `inventory failed (6/4)` 后退出。尝试在扫描前或扫描后额外调用原厂 `start()` 会返回 `17`（双手已绑定）或 `-1`（控制器休眠）并改变命令槽状态，尚无证据证明这是正确的独占顺序；按用户要求已撤销空 catalog、自动唤醒和硬件降级路径，保留真实失败。关闭条件是通过原厂 HAL 的正式接口取得可信绑定状态、地址和序列号并完成 `IControllerProvider` 注册，或在明确协议证据后调整命令所有权；不能把空库存写成成功。
- **稳定节点离线结果。** 清理实验回退后的 `vendor_b` 大小 860,975,104 字节、`e2fsck=0`，SHA-256 为 `6cd363b815d58a9cdee147d5a89bb3b8f8c224fa2a89e7cf94b851853cb19c04`。五图装配通过；严格策略检查确认 `policy_compiled=true`、版本 30、输出 1,120,842 字节。该节点用于恢复设备上已写入的临时回退镜像并保留真实控制器失败；不代表黑屏、手柄或透视已通过。

## BR-005：`VrRuntimeService` 缺少 device type 10 governor 配置

- **黑屏当前根因。** 用户确认屏幕已离开 MetaOS 标识但持续黑屏。日志中 `com.oculus.vrruntimeservice` 约每 1–2 秒在 `UtilizationBasedGovernor` 以 `Could not find inDeviceType=10 in governor config map` 原生中止，VrShell/MRSS 随后报 `xrCreateSession ... XR_ERROR_RUNTIME_FAILURE`。这发生在 EGL/Vulkan 上下文和 `vr_compositor` surface 创建之后，当前首先应恢复运行时服务，不能归因为面板未点亮。
- **根因定位。** Quest Pro/2/3 v74 的 `com.meta.xr.apex` 字节完全相同；故障库 `/apex/com.meta.xr/priv-app/VrDriver/VrDriver.apk!libvrruntimeservice.so`（BuildId `f6587d90e89ca5a8358adbde3e2dee9f8f8f45c7`）在文件偏移/虚拟地址 `0x6c37e4` 查全局 governor map，类型 10 缺失时分支到 `0x6c38f4` 的断言；其他类型缺失只返回未初始化。因此必须找出 Quest v74 为类型 10 提供 governor 条目的真实系统输入，或提供经过验证的 VRX 配置；不能简单把设备类型改成 Quest 2、填假成功或修改 APEX 签名绕过校验。
