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

## BR-003：启动动画、OpenXR 运行时与 USB 接管

- **实机现象。** 2026-12-23 21:59 新系统已出现 `FinishBooting` 和 `SurfaceFlinger: Boot is finished`，但屏幕持续停在 MetaOS 标识。`vr_bootanimation` 仍每约 33 ms 查询机型明确不提供的 `IIad`；`VrShell` 因找不到可用 OpenXR runtime broker 并以 `-51` 退出。Android 完成后 USB 又被框架切到仅充电，ADB 从主机消失。
- **已确认缺口。** Quest Pro 原厂 ODM 的两个 `/etc/openxr/1/active_runtime.*.json` 符号链接指向 `/apex/com.meta.xr/...`，当前 ODM 配方没有安装 `/etc/openxr`，而 Quest XR APEX 已经存在。厂商默认属性本身为 `adb`，但已有用户数据中的框架 USB 选择可在首次启动后覆盖它。
- **本次修订。** ODM 原样恢复两条 OpenXR 链接及目录元数据；vendor 新增 USB 诊断 init，在启动、持久属性恢复以及框架切到 `none`/`mtp` 时恢复只使用 USB 的认证 ADB；启动完成动作显式停止 `vr_bootanimation`。
- **离线关闭条件。** 已通过 ext4 整树、符号链接目标与属性检查、五图装配和严格策略编译。新镜像须在实机确认 `using global runtime file /odm/etc/openxr/1/active_runtime.aarch64.json`、VrShell 不再因 XR 运行时退出、MetaOS 标识退出、`sys.usb.config=adb` 在框架启动后保持。未取得这些日志前仍不能写成启动界面通过。
- **写入前现场。** 旧组合等待完成后达到 `sys.boot_completed=1`，Root、Enforcing、`vrx-imu`、`calibrationserver`、`HMDCalibration` 和 `vrx-camera` 均正常，`bootanim` 已停止；但 VrShell 仍因无法创建 XR session 退出，确认缺失 OpenXR 全局运行链接是留在 MetaOS 标识的直接原因。候选镜像为 `odm_b` SHA-256 `e8f2c1968a74c5685e401ce119cc4e5f91385eee1a10630f629b24bf394e5e97`、`vendor_b` SHA-256 `40f0696a0162e4e95ac301111a98336b8a19c775a138616eb6a8dd5d901c023c`，配套 `system_ext_b` SHA-256 `8929d3a1c506250abcec1b19c02bb6ba1acf9bdadbc305c3f78931add81b3f51`。
- **2026-12-23 23:49 实机更新。** 写入上述组合后，ADB 保持在线并达到 `sys.boot_completed=1`。OpenXR loader 在 23:49:35.515 明确记录 `RuntimeManifestFile::FindManifestFiles - using global runtime file /odm/etc/openxr/1/active_runtime.aarch64.json` 并尝试加载该文件；捕获日志中不再出现先前的 `Failed to create XR instance: -51`，VrShell 也持续运行。由此可以关闭“ODM OpenXR 链接未被使用”这一缺口，但本记录形成时没有取得可信的新画面，且用户此前确认旧镜像仍停在 MetaOS 标识，所以不能把运行时加载、VrShell 存活或启动动画停止写成显示与大厅通过。
