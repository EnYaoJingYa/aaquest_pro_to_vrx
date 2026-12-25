# Quest 头部追踪与 VRX 采集接口

[系统架构](README.md) · [运行控制图](08-runtime.md) · [逐手追踪](03-controllers.md)

**Quest 2 v74 追踪服务负责头部视觉惯性融合和当前地图。**采集接口将 VRX 的真实曝光、惯性样本和本机标定交给 Quest，并将采集请求传回硬件。头手解算、手势、MR 和 Guardian 共用同一套时间与空间定义。

## P0 原厂追踪服务与接口归属

[追踪服务核对](../../tools/vrx_services.py)从装配后的系统读取 12 个选定启动服务、4 个原生调用程序和传感器接口库。对照 Pro 的两份原厂清单和启动脚本，分别记录接口声明、客户端符号、服务启动和实际数据。原厂清单有 9 个传感器与电源接口，启动脚本只列出其中 7 个，另外两个是 `IIad` 和 `IExternalTimingProvider`。不能仅凭脚本判断后两项是否可用。

| 接口 | 已核实的客户端引用 | 需要落实的 VRX 端职责 |
| --- | --- | --- |
| `ICameraProvider` | trackingservice、calibrationserver、mrsystemservice、cameramuxmodeservice | 共享实际曝光和标定，同一传感器只允许一个采集端 |
| `IImu` | trackingservice、calibrationserver | [头显惯性服务](../../src/hardware/vrx_imu_service.cpp)将 S1154 SSC 数据送入原厂 FMQ，实机通道选择待测 |
| `IMag` | trackingservice、calibrationserver | 确认磁场数据来源及使用条件 |
| `IControllerProvider` | trackingservice | 对接联想接收器与灯环观测，按手独立提供输入和惯性样本 |
| `IPowerstate` | trackingservice 直接引用获取服务入口 | [佩戴服务](../../src/hardware/vrx_wear.cpp)读取 VRX 唤醒型接近传感器。实际休眠和唤醒由系统电源管理负责 |
| `IIad`、`IZapper`、`IExternalTimingProvider` | 前两项有追踪端创建函数引用，外部计时入口见公共库 | `IIad` 由 VRX 固定光心几何服务提供；IZapper 缺失由真实空值与消费者门控处理；外部计时缺口保持可见 |
| `IFaceEyeTrackingLed` | Pro 原件在启动路径引用构造函数，Quest 2 无该构造引用 | 排除 Pro 专用灯控与代理，保留 Quest 2 原有公共接口 |

这些是原厂调用关系。S1154 的标准 Android 相机、传感器服务和两项 Nordic 服务均不能直接充当同名 Quest 提供者。唯一服务注册表为 [vrx-services.json](../../device/vrx-services.json)，由 [vrx_service_registry.py](../../tools/vrx_service_registry.py) 在 `assembly` 中逐项核对服务声明、VINTF 声明、程序、消费者和排除项。

| 服务 | 分区 | 对外接口 | 进程生命周期 |
| --- | --- | --- | --- |
| `vrx-camera` | `system_ext` | `vendor.oculus.hardware.sensors@1.0::ICameraProvider/default` | `class hal`；`oneshot`；`no-restart` |
| `vrx-imu` | `vendor` | `vendor.oculus.hardware.sensors@1.0::IImu/default` | `class hal`；`oneshot`；`no-restart` |
| `vrx-controller` | `vendor` | `vendor.oculus.hardware.sensors@1.0::IControllerProvider/default` 与私有 `vendor.vrx.hardware.controller@1.0::IPairing/default` | `class hal`；`oneshot`；`no-restart` |
| `vrx-wear` | `system_ext` | `vendor.oculus.hardware.sensors_java@1.0::IPowerstate/default` | `class late_start`；`oneshot`；`no-restart` |
| `vrx-iad` | `system_ext` | `vendor.oculus.hardware.sensors@1.0::IIad/default` | `class hal`；`oneshot`；`no-restart` |

`IExternalTimingProvider`、`IMag`、`IZapper`、`IFaceEyeTrackingLed` 和 `IDock` 在注册表中明确为不提供：不得出现 init service、VINTF 声明或伪造实现。`IIad` 使用 VRX 工厂左右眼光心 `±0.032 m`、S1154 双分屏 `2280 × 2280` 面板几何和固定 padding `0`，由独立 `vrx-iad` 提供，不回流 Pro 机械 IPD ADC 服务。Pro 的共享传感器进程 `vendor.oculus.sensors-hal-1-0`、原厂 IAD 服务、`sensorproxy` 和磁吸底座服务及其二进制、`persist.ovr.enable.sensorproxy` 属性禁止回流；装配检查扫描全部分区 `.rc` 和 `.prop`，拒绝启动、停止、重启、`wait_for_prop` 或其他引用。五个现有提供者都设置 `oneshot` 且没有 `onrestart`，避免缺失硬件引发校准、MR、追踪或代理的连锁重启。设备端逐进程打开、停用和注册以实机日志单独记录。

### 佩戴状态

[构建规则](../../tools/vrx_wear.py)使用项目内锁定的 Android 平台头文件和 Pro v74 接口库。五个方法按原厂 Binder 分发指令核对编译后的虚表。客户端可以注册、注销、读取佩戴状态和开关通知，`setBackoff` 按原厂行为返回不支持。服务使用独立 SELinux 域，注册点在 vendor 设备清单中，启动规则和执行文件位于 system_ext。

服务只订阅 Android 唤醒型接近传感器，收到首个有效样本后才发布。距离单位为厘米，阈值取 5 厘米与传感器最大量程的较小值，仍需实测 S1154 远近读数和摘戴方向。使用传感器固件内部计数作为厘米阈值会误判。事件 2 和 3 分别对应接近和离开。事件 0 和 1 属于系统电源状态，不能从接近读数推断。停用通知后继续读取实测状态，重新开启时发送当前值。注册失败或队列异常会退出并报告错误，不联动重启追踪服务。

### 三套追踪程序的实际差异

装配报告的 `tracking_clients` 区分已安装的 Quest 2 程序和另两份离线对照。Pro 原程序要求的眼脸服务库已移除。只对实际安装的追踪栈、透视栈及共用程序要求直接导入全部可解析。

| v74 客户端 | 强导入符号数 | 与 VRX 适配相关的差异 |
| --- | ---: | --- |
| Quest Pro | 649 | 直接依赖眼脸服务库并引用灯控构造函数，包含彩色在线校准条件检查 |
| Quest 2 | 635 | 和 Pro 共用相同的接口库。没有眼脸服务库依赖和灯控构造函数引用，也没有 Pro 的彩色在线校准条件检查引用 |
| Quest 3 | 637 | 保留彩色在线校准条件检查引用，接口库不同，启动脚本另行准备 `/vision` |

[实际装配](../../tools/vrx_tracking.py)使用 Quest 2 的追踪清单。相对 Pro 去掉了 `IEyeTrackingService/default` 和 `IAssetReceiver/encoder`，保留 13 项框架端点，包括公共的 `IFaceEyeTrackingService/default`；注册表把后者标注为 Quest 2 追踪服务的可选公共端点，而不是 VRX 眼脸相机或硬件提供者。接口名不能证明硬件被启动。Quest 2 没有 Pro 的彩色在线校准检查引用，Pro MR 仍需单独验证双彩摄标定、共享灰度帧和时间戳。

### MR 运行时与 VRX vendor 边界

Pro 的 `libmrengine.so` 在启动时动态装入 `libcvp2.so` 和 `libhexagon.so`，再由后者经 Qualcomm FastRPC 把三个 Hexagon 用户模块 `libhexagon_skel.so`、`libdfs_skel.so`、`libboltCvp_skel.so` 及与 S1154 cDSP 一致的 Quest C++ 运行时装在内存中的用户 PD。`mrsystemservice` 与 `trackingserver` 还会读取 Oculus 属性、原厂无符号 PD 模式和 ADSP RPC 属性，并访问 S1154 的 CVP、ADSP 节点。VRX vendor 已包含内容相同的 `libcvp2.so`、`libcvp2_hfi.so` 和 `libcvp_common.so`，原厂缺少 Host FastRPC 库、三个 Hexagon 模块、对应 C++ 运行时及标签。装配沿用 Pro 原样组件，把四个 Host 库和五个 Hexagon 侧文件标为 `same_process_hal_file`，只给 `mrsystemservice` 读取 vendor 运行库目录的能力，并按 Pro 原厂规则把 `calibrationserver`、`trackingserver` 加入 `hal_sensors_client`。Oculus 属性声明为 `vendor_public_property_type`；`persist.bolt.unsigned_pd` 保持 Pro 的 `bolt_unsigned_pd_prop`，只给 `mrsystemservice`、`trackingserver` 读取，并由独立 vendor init 动作在晚启动阶段设定原厂值后重启一次 MRSS。该模式在旧移植链中已通过不改 `dsp_b` 的实机验证，三个模块初始化均返回 0；规则只覆盖实际消费者，不把整个 vendor 策略替换成 Pro 版本，也不向缺失的 Dock 等节点伪造提供者。

### 服务查询失败时的原厂行为

装配报告中的 `sensors.null_service_probe` 区分调用点、函数分支和运行时结果。[原厂代码核对](../../tools/vrx_sensor_start.py)在隔离内存里令服务查询返回空值，停止在返回调用方或进程终止入口。实验没有连接设备，也未注册替代服务。

| 入口 | 服务查询返回空值后的结果 | 对 VRX 的约束 |
| --- | --- | --- |
| 手柄提供者构造函数 | 进入 `std::terminate` | [真实手柄服务](03-controllers.md#quest-原生手柄服务)在 `hal` 阶段读取清单后注册，允许零绑定。实机仍需确认构造前可获取 |
| 眼脸灯控构造函数 | 进入 `std::terminate` | Pro 有构造调用点 `0xd5c14`。已选用不引用此构造函数的 Quest 2 追踪程序 |
| 相机、FMQ 头显 IMU、磁场、IAD、外部时钟、运动传感器提供者、手柄状态提供者、Zapper 的工厂函数 | 交回空指针 | 相机/IMU/IAD 已有 VRX 提供方；`IMag` 空描述保留；Zapper 为空时只跳过可选 Zapper worker，核心追踪继续启动 |

Pro 的 `trackingservice` 在 `0x74278` 调用 `0xd55a8` 的 FaceTrackingGlue 构造路径。此处依次引用 FaceTrackingState、FaceTrackingSensors、EyeTrackingSensors，之后才构造灯控并读取通道。在已解析的直接控制流中，绕过两处调用分别无法到达对应函数的正常返回点。修改线程分组不能去掉这条依赖。Quest 2 没有该灯控构造引用，但仍有同一手柄服务依赖。

分支实验不证明启动过程必然执行这些入口，也未覆盖等待服务注册的耗时。VRX 不提供眼脸硬件，禁止以空壳服务或循环重启代替机型选择。

Quest 2 v74 在 `SelftrackedHeadsetSideGlue::SelftrackState` 构造时调用 `createZapStream()`；没有 `IZapper` 时它返回 NULL，但原厂 `startCapability()` 仍无条件创建 `CtrlSelfTrack`，工作线程随后在 `trackingservice+0xf2ef0` 解引用该空指针。[追踪服务适配](../../tools/vrx_trackingservice.py)先应用保持空 `IMag` 描述的已有补丁，再在该启动点检查 ZapStream：无流时不创建可选 Zapper/RPC worker，有流时保留原厂的空闲启动/已运行判断。状态能力生命周期不改，核心视觉惯性追踪不使用该 worker；不提供假 Zapper 服务或假流。

### 头显 IMU 的通道选择

Quest 2 和 Pro v74 的 `trackingservice` 调用 `createImuSensor()`。[原厂入口分析](../../tools/vrx_inspect.py)在内存中执行 `libvrsensors-hidlwrapper.so` 的选择分支（`0xab63c`），不启动采集。查找 `oculus.sensor.hmd_imu.` 对应传感器信息时，若 `direct_channel_default` 为真，直接选择直接通道。否则读取 `persist.vendor.ovr.imu.direct_channel`，真值选择直接通道，假值或缺省选择 FMQ 消息队列。直接通道创建调用位于 `0xab678`，FMQ 创建调用位于 `0xab6cc`。

首次启动要分别记录 Android 传感器声明、保留数据分区的属性值、原厂选择日志和首个真实样本。若使用 FMQ，进一步核实 `IImu` 的属性、流配置、队列准备和启停是否成功。离线分支结果不能证明目标机有可用的队列，也不能据此强制打开另一条采集路径。

### 头显惯性服务

[构建规则](../../tools/vrx_head_imu.py)从 Pro v74 原厂 ODM 取得 HIDL 通信库，按实际提供的接口生成清单。核对四个 Binder 方法的分发位置。S1154 的 [SSC 接口](../../src/hardware/vrx_ssc.cpp)查询加速度、角速度、温度三个通道的身份和声明频率。运动通道选择共同支持的 1000 至 2000 Hz 中最低一档。只有收到有效配对样本才确认启动。追踪和校准各用独立消息队列，最后一个读者停止后释放物理订阅。

[队列通知](../../src/hardware/vrx_queue_signal.cpp)由头显 IMU 和手柄输入共用。VNDK 30 的 EventFlag 在唤醒前已写入共享通知位。若唤醒中断且位仍在，重新通知等待方，避免第二次调用因标志已置位而跳过唤醒。后续样本也可继续通知，不清除读者的标志，不重写已提交的样本。队列满时 IMU 继续统计丢失次数。

[样本配对](../../src/hardware/vrx_imu.cpp)以陀螺仪时刻为准，用前后两次真实加速度观测插值。19.2 MHz 计数器对齐单调时钟，收到消息的时刻单独保留。跨休眠出现时钟跳变时丢弃未配对的数据。温度过期、加速度缺口过大或时间无效均不上报。

[原厂读取验证](../../tools/vrx_native.py)先确认 Quest 2 与 Pro v74 使用相同的读取库。检查六种可用字节数，再将本项目 ARM64 配对代码生成的合成样本放入四槽缓冲，执行原厂 `StreamHandle<…ImuData…>::read`。分别检查单条、连续多条、跨队尾与整队回绕。到回调入口核对两段数据和样本顺序，跳过应用回调，继续到通知入口核对读指针与通知位。没有运行实际应用、Binder、设备共享内存或线程唤醒。

已有采集会话发生 SSC 错误、还没有首个有效样本、时间倒退或最新样本超过 100 毫秒时，拒绝加入该会话。该门限与现有头显惯性样本允许的最大年龄一致。重复启动也检查相同条件，仍可停止及释放，不做自动重启。

本机校准由锁定的 persist 生成到 `vendor_b` 内，只允许指定身份读取。构建和资料分析共同核对 S1154 的 trinity 板级配置与 persist 中的七份传感器记录。

| 层次 | 原厂配置 | 适配层处理 |
| --- | --- | --- |
| ICM 芯片安装 | `+y +x -z` | 由 SSC 配置描述，服务不重复应用 |
| SSC 传感器校正 | 加速度和角速度零偏为零，矩阵为单位阵，温度倍率为一且偏置为零 | 只证明锁定配置的内容，运行时 DSP 校正另测 |
| QVR 方向 | `2 -1 3` 对应横屏设备转换到竖屏方向 | 在配对时应用一次，按 `y -x z` 输出 |
| 视觉惯性标定 | 本机 Stateinit 与显示外参 | 偏置、比例和轴间误差通过校准参数交给 Quest |

**仍需确认** SSC 实际输出的单位、是否已做校正、校准解析、静止重力方向、逐轴旋转、温度更新、休眠恢复及真实队列传输。72 字节布局正确不能证明实际位姿正确。

### 本机相机、IMU 与显示的坐标核对

[标定读取](../../tools/vrx_calibration.py)从项目内锁定的本机 persist 读取 `device_calibration.xml` 和 `xr_device_config.json`，校验两份数据对应同一台头显。报告只记录镜头角色、声明尺寸、残差和待测项。设备编号、六路精确内外参和本机校准文件不进入源码或通用库。

| 工厂标定名 | XML 索引 | S1154 驱动声明 | 单镜头标定尺寸 |
| --- | --- | --- | --- |
| trackingA、trackingB | 0、1 | tracking 组 1、5 | 640 × 480 |
| ctrl-trackingA、ctrl-trackingB | 2、3 | ctrl-tracking 组 0、4 | 640 × 480 |
| rgb-left、rgb-right | 4、5 | 独立通道 2、3 | 2460 × 2460 |

灰度表按组列举。尚未测出组内左右半幅与 A、B 的对应关系。彩摄虽有 4920 × 2460 的双路配置，`rgb_camera_stereo_merge_frame_force_off=true`，按两路分别读取配置。运行时仍要逐帧确认平面、行距和时间，不能按合计宽度寻址。彩摄有逐行读出时间，两组灰度的时间修正参数也有差异。在确认单位、参考时刻和驱动已应用的校正之前保留原值。

**坐标约定。** 以 trackingA 为参考，用行主序矩阵左乘列向量。光学坐标向右、下、前，图形坐标向右、上、后，二者之间的变换为 `F = diag(1, -1, -1, 1)`。对本机同一组数据，令 A、B、C 依次为 `IMU2RGBMat4`、`RGB2DisplayMat4`、`IMU2DisplayMat4`。验证 `C = F × A × B × F`，并用 XML 中的机身轴角、平移和左彩摄外参独立复核 A。直接连乘遗漏坐标转换时出现的差值不能用作手柄补偿。

[ARM64 组件](../../src/hardware/vrx_rig.cpp)按各相机到 IMU 再到显示的路径建立变换，离线用左彩摄路径复核六个结果。每次标定变更时计算一次，不按帧拟合。这个显示参考点还需和左右眼光心、实际面板及 Quest 头部参考点分别对齐。工厂 XR 配置中的 3040 × 1520 也不能取代 VRX 双眼物理面板的 4560 × 2280。

## P2 确定硬件控制权

原厂 [QVR 启动脚本](../../inputs/vrx_1154/filesystem/vendor/etc/init/qvrd_vndr.rc)在 `late_start` 同时启动主服务和一次性诊断。S1154 主服务取得文件锁后读取 `ro.build.version.release`，大于 11 时调用 `QVRService::GetInstance`。合成系统的值是 12，实际创建相机或设置曝光的时刻仍需测量。原厂测试程序参数 `-t 6 -d 1` 会请求 1 秒的 6DoF 测试。[配方](../../tools/vrx_services.py)移除该自动请求，保留原厂诊断程序、主服务、两个本地套接字和显示节点权限。首次开机须核实未依赖测试程序预热，记录主服务和首个真实客户端分别打开了哪些硬件。

[头显端采集组件](../../src/hardware/vrx_observation.h)目前独立编译。S1154 的 `trinity.txt` 将两组灰度原始入口设为 RAW10，默认输出为 Y8。组件按传入格式分别拆分带行填充的双路灰度图。物理顺序到 Quest 逻辑镜头仍须按本机标定和实景核实。只有同会话、同硬件触发周期、同用途的四帧才能计算曝光交集。灯环用途另需逐手测得脉冲起止。每次按物理手别核对会话、周期和实测亮灯区间。缺少本手脉冲时保持未确认，另一手或相邻周期的亮灯不能替代。环境帧不接收灯环脉冲。

[QVR 只读观察程序](../../src/hardware/vrx_qvr_observe.cpp)复用 [S1154 QVR 客户端连接模块](../../src/hardware/vrx_qvr_camera.cpp)，按锁定 `libqvrcamera_client.qti.so` 的 client API 8、device API 9 布局编译；`native` 同时核对锁定库仍导出 `getQvrCameraClientInstance` 与 `getQvrCameraDeviceInstance`，观察程序默认不启动。手动执行时枚举相机名称；指定 `--camera tracking` 等名称后依次检查 start/ready、读取布局、逐帧 `current_frame → get_frame → release_frame`，并输出帧号、宽度、高度、字节数、原始时间戳、曝光起点/中点/结束和时长范围。`--camera rgb-left|rgb-right` 读取单路 RGB，`--camera rgb --detailed` 走两条 RGB 元数据环并输出主、副相机的曝光、时间戳、ISO、队列偏斜及输出括号时刻；`shape_ok` 按 `y8`、`raw10`、`yuv420` 的最小字节数核对，不再把彩色帧误判为灰度帧。`--dual` 同时建立两个客户端并启动 `tracking` 与 `ctrl-tracking` 两套立体流，保留先到的帧直到另一流到达，再输出成对帧、`ctrl_minus_tracking_ns`、最大绝对偏差和两流曝光范围。它不写曝光、不创建 FMQ、不注册 `ICameraProvider`，只用于在设备上确认真实客户端 ABI、双流并发、流名和原始像素/时序字段；采集失败按获取、返回、停止阶段返回不同退出码。

### Quest 相机提供者

[相机提供者源码](../../src/hardware/vrx_camera_provider.cpp)由 [system_ext 配方](../../tools/vrx_camera.py)编译到 `/system_ext/bin/vrx-camera`，注册 `vendor.oculus.hardware.sensors@1.0::ICameraProvider/default`。进程只复用未修改的 S1154 `libqvrcamera_client.qti.so`；为避开旧 QxR Java/引导依赖，把该锁定客户端放入 system_ext 的独立库目录，通过 QVR 本地套接字采集 `tracking` 与 `ctrl-tracking` 两组 640×480 Y8 立体流。服务从 QVR 环形元数据逐帧读取两颗相机的曝光起点、时长、ISO 和传感器偏斜，按本机 `TimeAlignment` 偏移与全局快门曝光中点换算到单调时钟；只有四帧同周期、曝光一致且时间差满足门限时才组成 frame type 10 的完全帧集。Quest 侧沿用 `getMetadata → prepareStream → getConfiguration / setConfigUpdateHandling → streamControl → FrameSet / recycle`，并保留目标 60 Hz、四个时隙、`handTracking` 与 `handsAndControllers` 模式表。`getCalibrationData` 从本机 persist 的内参、Rig、显示参考与 CPF 变换生成 v74 标定文档，像素尺寸、曝光与增益范围在设备上从 VRX Android 相机特性只读查询。固定补偿、模拟图像、假曝光值和缺失色彩路径均不发布；双 RGB 透视路径尚未接入，对应 stream 返回空。离线编译、v74 Binder 虚表、QVR 扩展 ABI 和镜像依赖已通过，实际注册、首帧、曝光写入、标定一致性和 Quest 追踪消费仍待设备验证。

时间换算只在相同会话的两个实测同步点之间插值，计数器回绕超过可区分范围时拒绝换算。长区间使用完整乘积做整数插值，避免两个纳秒数相乘溢出时误丢有效样本。采集端串行处理缓冲归还，最后一个读者释放后等待驱动确认，旧会话事件无法释放新缓冲。当前验证只覆盖模拟输入，尚缺实际相机回调、同步点、脉冲和归还记录。

每个资源只有一个端点能写入硬件配置，可以有多个只读消费者。先用 S1154 的实际打开记录、请求、回调和设备节点核对下表。服务声明只能证明存在入口。

| 资源 | 谁负责 | 哪些行为需要排除 |
| --- | --- | --- |
| 两组灰度和双 RGB | 相机接口统一仲裁模式、曝光和缓冲，VRX 驱动执行。核实 [QVR 相机通道](../../inputs/vrx_1154/filesystem/vendor/etc/init/qvrd_vndr.rc)是否提供不可替代的采集能力 | 原厂测试进程、独立追踪算法或 MR 客户端同时开流和写入曝光 |
| 头显 IMU | 一个采集端读取带硬件时刻的样本并按序分发。确认 DSP 与传感器服务已应用的标定 | 同一温漂、偏置或轴变换应用两次，多个读者相互覆盖游标 |
| 手柄接收器 | [控制器接口](03-controllers.md)负责逐手启停与灯光，相机接口负责短曝光，二者按同一时间轴核对 | 两个无线服务向同一设备重复发命令，或把曝光请求当作已亮灯 |
| 地图与头手位姿 | Quest 追踪栈消费真实观测，独占空间输出。机型适配层报告原始有效性 | BSP 中的另一套空间结果被叠加到应用或 Guardian |

若 QVR 同时负责硬件初始化与本机算法，保留必要的初始化和采集依赖，分离算法输出与控制权。若无法分离，改造或重写采集接口并在同一设备上确认其覆盖原厂采集能力。取消、退出、模式切换和休眠时由原打开者停止请求、处理在途缓冲并释放设备。见[会话控制](08-runtime.md)。

## 控制请求与实际观测

S1154 的 `sync_config_tracker` 与 `sync_config_rgb` 均为 1，原文件注释对应 `get_frame`。眼姿同步行被注释掉，`disp_lineptr_override_to_vsync` 为 false。头显 IMU 配置频率为 1000 Hz。配置只能说明请求方式，不代表实际频率、硬件时间原点或显示相位。以下事件以会话、物理设备和序号关联。各输入保留原计数和值域，只有测得时钟映射后才换成同一单调时间轴的纳秒。

事件的机器可读清单在 [vrx-observability.json](../../device/vrx-observability.json)，由 [vrx_observability.py](../../tools/vrx_observability.py) 在 `assembly` 中校验。注册表固定 8 类信号的生产者、消费者、时钟、事件时刻、单位和观测入口；`/vendor/bin/vrx-camera-observe` 与 `/vendor/bin/vrx-nordic-observe` 必须只读、存在且不被 init 自动启动，临时 `debug.oculus.*` 追踪属性必须默认关闭。缺失的硬件相位、面板扫描和真实延迟保留为待测缺口，不用估算值填充。

| 事件 | 生产者 → 消费者 | 时钟与单位、核实方式 |
| --- | --- | --- |
| 头显惯性采样 | VRX 传感器或 DSP → Quest 头部融合 | 硬件计数和单位待确认，记录同步点及中断的单调纳秒，对照实际角运动和曝光时段。加速度用 m/s²、角速度用 rad/s |
| 四路曝光开始与结束 | OV7251 主从组 → 灰度拆分、头手融合 | 核对驱动帧起点、行时间与曝光长度，统一为纳秒。缺元数据时用已知频率光源和原始像素测相位 |
| 手柄发光与收包 | 联想手柄和接收器 → 灯点匹配及惯性融合 | 包内接收时间按纳秒解释，原点待测。保留实际发光起止，缺脉冲回读时以光电测量和灰度图同步核对 |
| 彩摄曝光与交付 | 两颗 RGB → MR | 各自记录传感器时刻与到达的单调纳秒。用同步闪光核对左右和彩灰时差，分开量出读出与排队延迟 |
| 头姿和预测目标 | Quest 追踪服务 → 应用及合成器 | 记录原时间域、单位、地图和位姿有效性，转成单调纳秒后核对目标扫描时刻。追踪服务的回调到达时刻单列 |
| 提交和栅栏 | 应用、合成器、GPU → 显示控制器 | 同帧关联缓冲编号、入队、GPU 完成及呈现栅栏的单调纳秒。缺时间戳时使用驱动事件记录 |
| 实际发光 | SDE、面板 → 双眼 | 记录 VSync、扫描线与屏幕实测亮度变化。用光电传感器或高速相机把外部时基与已知测试帧对齐，核实顺序与延迟 |

| 由谁发起 | 适配层处理 | 如何确认结果 |
| --- | --- | --- |
| Quest 请求世界追踪、灯环或手势模式 | 将逻辑镜头、曝光目的与 VRX 物理组对应，检查同时采集的要求 | 关联请求、传感器生效帧、实际视野及时间。只公布硬件可提供的组合 |
| VRX 交付灰度帧和惯性样本 | 保留采样时刻和序号，换算时间、坐标和单位，绑定当前会话与标定版本 | 将曝光和转动与 IMU 对齐，检查左右眼序、静止重力及已知平移 |
| Quest 发布地图和头姿 | 上层直接消费该地图下的结果，适配层不生成世界位姿 | 同时检查有效性、样本时间推进和实际平移。重定位后不得混入旧地图结果 |

先保持头显追踪连续，再加入手柄、透视和手势。定位失败要能追到首个失效的具体相机、帧或惯性批次。

## 从原厂采集到 Quest

| 硬件输入 | 项目负责 | 原厂消费方 |
| --- | --- | --- |
| [S1154 trinity](../../inputs/vrx_1154/filesystem/vendor/etc/qvr/cfg/356/1/65536/trinity.txt) 的 `tracking` 1、5 和 `ctrl-tracking` 0、4 | 两组各 1280 × 480，核对 RAW10 到 Y8、左右拆分、行距、方向、镜头内外参和实际输出频率。`ctrl-tracking` 为同步主组，两组都列入 6DoF | Quest 2 `worldTracking`。按视野与标定确认前向和外侧镜头，分配逻辑号。四路都要核对像素朝向 |
| 头显陀螺仪、加速度计与温度 | 先核对实际启用的传感器、量纲、轴序、偏置和温漂处理位置。用六面静置和受控转动检查方向。记录生产序号与读游标 | 原生 IMU 接口与头部视觉惯性融合 |
| VRX 设备自身标定 | 从本机 persist 生成同一份几何和时间参数，保留标定版本、原始图像尺寸、裁剪和缩放。区分传感器原点、双眼中心、镜头光心与显示光轴 | 头部、手柄、MR、双眼投影共同使用同一套变换关系 |
| 左右手柄 IMU 与灯点观测 | 对齐无线采样和曝光，按真实设备地址分流 | 选定的手柄融合组件，优先 JEDI |

## 一个采集源，多种用途

[相机请求配方](../../tools/vrx_camera_modes.py)同时更新 `product_b` 与 `odm_b`。三套 Quest v74 的配置文件名为 configv2.json，内部版本均为 3。装配时检查两处文件完全一致。Pro 的默认自追踪模式、眼脸相机和 Quest 3 深度投影模式均不进入 VRX 请求表。

| 原厂入口 | 当前请求 | 尚需证明 |
| --- | --- | --- |
| product 的 config.json | 原厂相机模式服务包含该路径。使用 Quest 2 两时隙循环，默认第一个时隙给定位，第二个给灯环。MR 另订阅 Pro 的 COLOR 帧 | 运行时读取入口及消费者切换 |
| product 与 odm 的 configv2.json | Quest 2 四个灰度模式。Pro 原有彩色曝光控制保留，按 Quest 3 的单时隙双相机结构列出逻辑 4、5 | Pro MR 是否处理两路数据、实际读取频率和标定 |
| VRX 采集端 | 物理灰度分组为 1、5 和 0、4，彩色为 2、3 | 物理顺序、相位和有效帧仍需测量。不得按同号直接绑定逻辑相机 |

这里配置上层请求。`vrx-camera` 已提供四路灰度的 `worldTracking` 路径，实际灯环曝光、双彩摄采集与标定一致性仍未通过。

[标定分析](../../tools/vrx_calibration.py)用显示坐标中的镜头中心判定左右，用每颗镜头光轴的朝向比较视野。当前工厂标定中，trackingA、B 分别在左、右，两颗朝前下方。ctrl-trackingA、B 也分别在左、右，两颗朝外上方。两侧都以 tracking 组的水平偏角更小，列为灰度透视候选。这个结论只描述标定记录。必须用实际像素、遮挡顺序和重投影确认左右半帧及重叠视野，才能给 Quest 逻辑 1、2 绑定硬件。

- 两组灰度均由同一采集模块管理。头部、灯环、手势和 MR 分别订阅所需帧。相机物理编号、Quest 逻辑编号、曝光时隙、帧号四者独立。曝光控制请求、实际生效帧和返回的模式表必须一致。
- [Quest 2 v74 相机表](../../inputs/quest2_v74/filesystem/odm/etc/cameramuxmode/configv2.json)是带环模式的直接依据。其 `default` 和 `handsAndControllers` 把 `iot` 放在 0、2，把 `constellation`、对应曝光控制和 `constellation_led` 放在 1、3。纯手势模式取消灯环时隙。必须一起实现图像、控制请求和能力回报，切换模式后验证实际帧。
- [Pro 原厂相机表](../../inputs/quest_pro_v74/filesystem/odm/etc/cameramuxmode/configv2.json)中的 `selfTrackedControllerTracking` 不分配灯环时隙。Quest 2 灰度透视选逻辑相机 1、2，Pro 选 0、1。编号由各自镜头布局决定，VRX 按本机实测视野和标定选取，不能直接照抄。
- S1154 的 `auto,300000:100` 和 `off,on` 是配置请求。逐帧读取曝光起止、增益、同步序号和可用的闪光标志。对照像素亮点及原厂时序验证分类。丢帧或唤醒后重新确定相位，未知帧标记原因。移除用单个曝光数值、奇偶序号或逻辑标签决定物理用途的做法。
- 以实测帧率、有效相位和 Quest 请求生成能力表。若真实配置为 60 Hz 且两种曝光交替，每类预期约 30 Hz。配置里的 90 和面板 90 Hz 均不能证明每类相机有 90 帧。检查四颗相机是否来自同一曝光周期，单独记录不成组的帧。

## 测量时间和空间

1. 分别查相机、头显 IMU、Nordic、Quest 追踪和合成器使用的时钟。保留原始计数、单位、回绕及休眠行为。对成对样本拟合 `t_common = a × t_source + b`，统计漂移与残差。跨重启、休眠或硬件重置重新采样。系统启动时钟与单调时钟的差可能在休眠后变化。
2. 查证驱动时间代表曝光开始、中点还是结束。按定义换算至中点，标定的时间差只应用一次。记录采样、到达、处理、预测和显示时刻。用转动时的图像角速度与陀螺仪交叉核对正负号及延迟。
3. 以多距离标定板核对左右眼序、基线、镜头投影和旋转。用未参与拟合的角度评估每路误差分布。头显固定看静止场景，再分别做纯旋转、已知平移和回到起点。保留同一地图内的固定参照物，识别整体漂移。
4. 如果驱动未提供可靠采样点，在相机请求、传感器帧起始和 IMU 中断处补充观测。先量出误差，再决定是否需要更改同步主从、传感器寄存器配置或内核接口。不能把用户空间取帧时间冒充曝光时间。

## P3 头显 6DoF、地图和失效

- 分别验证纯旋转、已知平移、快速转头后停稳、回到起点和摘戴。对照重力方向、静止参照、地图编号、样本时间与最终预测。排除有效标记仍在但姿态时间停止，以及实际仅有旋转的情况。
- 平移或地图关联失效时，按真实质量报告仅有朝向、正在重定位或失追。位置型交互与已存边界暂停使用失效坐标，透视是否可用由其自身输入和原厂策略判断。
- 恢复后先确认当前头姿，再核实地图身份和变换。重新找到同一房间才允许恢复相应锚点。新地图可提供新的局部 6DoF，但不能据此恢复旧房间边界。坐标切换时同步更新头、手、平面和轮廓，拒绝跨地图的历史样本。

## 连续性判定

首轮拟在相同场景分别运行头显单独追踪、增加灯环、再反复开关透视。每组至少 10 分钟，覆盖历史半分钟左右的失败窗口。记录每个流的帧间隔分位数、最长缺口、队列峰值、未归还数、时钟跳变和新鲜 6DoF 比例。定位流中断、有效标志保持但时间冻结、唤醒无首帧均须解释。失败分流见[运行控制图](08-runtime.md)。
