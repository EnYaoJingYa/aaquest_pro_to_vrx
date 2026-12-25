# VRX 专属 Quest 系统架构审核与原厂依据

[系统架构](README.md) · [硬件清单](09-hardware-comparison.md) · [手柄专项](03-controllers.md) · [启动与调试](06-startup.md)

这里记录能够从本地原厂样本核实的事实，以及需要在实机上验证的接口。三个 Quest v74 样本共用部分运行库和交互组件，但采集配置与追踪引擎存在差异。VRX 采用同一组应用接口，提供与自身硬件一致的配置、控制和观测。

## 一、十项问题与验收去向

下表对应[唯一开发顺序](README.md)。每项均已指定设计处理与验证位置。原厂文件的静态证据只说明依赖，实机通过需要在目标固件上另行确认。

| 原问题 | 设计决定 | 何时才能关闭 |
| --- | --- | --- |
| 1. 系统与驱动版本 | [P0 装配](01-build.md)保留 VNDK 30 和 Pro 依赖，核对双向 VINTF | 目标服务实际加载匹配库并完成调用 |
| 2. 共用传感器服务 | [P0 启动](06-startup.md)逐接口裁剪，清理无关的重启联动 | 无眼脸和底座等待，相机、IMU、手柄及电源接口各自工作 |
| 3. 手柄定位 | [P4 手柄](03-controllers.md)验证真实 14 灯和控制链，允许替换受限的组件 | 逐手测量本体精度、连续性和恢复，P5 核实实物叠合 |
| 4. 显示启动 | [P1 显示](04-display.md)根据 VRX 驱动和硬件服务就绪启动 | 冷启动、唤醒有画面，提交不等待外部 SyncBoss 事件 |
| 5. 相机控制权 | [P2 采集](02-tracking.md)每项控制只有一个写入端 | 切换、取消和休眠后设备及缓冲均能正常释放和重开 |
| 6. CPU 调度 | [P1 调度](04-display.md)先建策略与调度组，再逐服务核实 | 在 P8 持续负载下核对实际归组、等待、频率及画面连续性 |
| 7. 双目彩透 | [P5 MR](05-guardian.md)从相机到呈现均可改动 | 确认两路像素贡献、尺度、遮挡、视差和切换稳定性 |
| 8. 应用兼容 | [P7 应用](05-guardian.md)按真实身份验证许可、图形、XR 和输入 | 有代表性应用的逐项结果，外部服务限制单列 |
| 9. 边界失效 | [P3 地图](02-tracking.md)和[P6 边界](05-guardian.md)分别判断定位、房间与平面 | 同房间可恢复、新房间不沿用旧范围、失追不补画 |
| 10. 无画面恢复 | [P0 调试](06-startup.md)与[P8 更新恢复](01-build.md)独立验证 | 无界面已授权主机可连接，正常系统不可用时另有实测恢复通道 |

## 二、影响选型的原厂证据

**控制器类型分布在多个入口。** [手柄方案](03-controllers.md)将 ODM 的 `ro.device.feature.tracking.default_controller_type` 与引擎配置、采集模式和最终消费者一起核对。

| 原厂样本 | ODM 默认手柄 | 采集方式的直接证据 |
| --- | --- | --- |
| [Quest 2](../../inputs/quest2_v74/filesystem/odm/etc/build.prop) | JEDI | [默认模式](../../inputs/quest2_v74/filesystem/odm/etc/cameramuxmode/configv2.json)在时隙 1、3 同时声明灯环观测、曝光控制和 LED 能力 |
| [Quest Pro](../../inputs/quest_pro_v74/filesystem/odm/etc/build.prop) | STARLET | [自追踪模式](../../inputs/quest_pro_v74/filesystem/odm/etc/cameramuxmode/configv2.json)不分配灯环时隙，另有 rubyTracking 模式。模式存在不能证明 JEDI 已生效 |
| [Quest 3](../../inputs/quest3_v74/filesystem/odm/etc/build.prop) | RUBY | [彩色相机表](../../inputs/quest3_v74/filesystem/odm/etc/cameramuxmode/configv2.json)列出 4、5 两路。不能由此推断 Pro 的消费者支持相同输入 |

Pro 的 [libtrackingvendorutils.so](../../inputs/quest_pro_v74/filesystem/odm/lib64/libtrackingvendorutils.so)含默认类型属性名和 `defaultControllerType` 符号。须逐项核对最终属性、服务实际选择、左右手标定读取、曝光生效帧及 Guardian 接收的输入类型。把开机默认值、运行中切换和唤醒后的选择放在同一份记录中。

**采集服务的职责需要从实际调用确认。** [S1154 QVR](../../inputs/vrx_1154/filesystem/vendor/etc/init/qvrd_vndr.rc)定义相机通道和晚启动服务，[板级配置](../../inputs/vrx_1154/filesystem/vendor/etc/qvr/cfg/356/1/65536/trinity.txt)另有 6DoF 算法。原件同时声明 [KineticsXR](../../inputs/vrx_1154/filesystem/vendor/etc/init/vendor.kineticsxr.hardware.nordic@1.0-service.rc) 与 [Shadowcreator](../../inputs/vrx_1154/filesystem/vendor/etc/init/vendor.shadowcreator.hardware.nordic@1.0-service.rc)。保留的共享内存客户端直接引用后者。KineticsXR 依赖独立的运行库，未发现保留客户端需要该服务。开发镜像只保留 Shadowcreator，不能据此推断过去发生过争用。

要先追到每组相机、IMU、无线接收器的实际打开者、配置写入者与关闭者。证明能向 Quest 持续交付原始观测，保留必要的板级服务。每种硬件控制只指定一个执行端。启动、切换透视、取消、休眠和异常退出都要知道谁归还缓冲、释放设备并重新取得控制权。

**传感器服务共用。** Pro 的[传感器启动定义](../../inputs/quest_pro_v74/filesystem/odm/etc/init/vendor.oculus.hardware.sensors@1.0-service.rc)把眼脸灯控、相机、手柄、IMU 和电源状态接口放进同一个服务，且包含对校准、MR、传感器代理和追踪的重启联动。

应逐项确定 VRX 需要保留的实例、消费者、权限、启动和故障传播关系。眼脸与底座的能力声明、专用调用及提示一起退出。必须核对实际采集服务是否仍可启动，故障是否会引发连锁重启。[框架矩阵](../../inputs/quest_pro_v74/filesystem/system/system/etc/vintf/compatibility_matrix.device.xml)将该传感器 HAL 列为可选，单靠兼容性检查无法证明应用已获得所需服务。

**跨版本装配。** [S1154 vendor](../../inputs/vrx_1154/filesystem/vendor/default.prop)声明 VNDK 30，[Pro vendor](../../inputs/quest_pro_v74/filesystem/vendor/build.prop)声明 32。两份 vendor 清单的目标级别分别为 [5](../../inputs/vrx_1154/filesystem/vendor/etc/vintf/manifest.xml) 和 [4](../../inputs/quest_pro_v74/filesystem/vendor/etc/vintf/manifest.xml)。它们与 Android 框架 SDK 是不同维度。[原厂输入锁](../../manifests/factory-systems.lock.json)已登记 Google VNDK 30 APEX。VNDK 版本由 vendor 分区声明，系统应同时提供锁定的 VNDK 30 和 Pro 当前版本；删除 VNDK 30、换成更旧版本、改名或只改属性都会让 S1154 vendor 消费者选错 ABI。服务放置由实际依赖决定：依赖平台私有库的 Quest 服务留在 `system_ext` 的 system namespace，板级 HAL 留在 vendor，跨层必须经过明确的板级桥接接口，不能复制平台私有库到 vendor 掩盖错配。

**显示与调度。** P1 建立静态光学与显示时序，P3 用真实头姿复核世界稳定性。P4 用受控测量评价手柄本体，P5 用透视与实物对照。

| 依赖 | 原厂证据 | 设计决定与实测要求 |
| --- | --- | --- |
| 显示启动 | [Pro 的 init.kona.rc](../../inputs/quest_pro_v74/filesystem/vendor/etc/init/hw/init.kona.rc)覆盖并禁用合成服务与 SurfaceFlinger 的常规启动，再等待 SyncBoss 固件事件。[VRX 合成服务](../../inputs/vrx_1154/filesystem/vendor/etc/init/vendor.qti.hardware.display.composer-service.rc)有自己的启动规则 | 由 VRX 实际就绪事件驱动硬件启动。查明最终生效的服务定义和 [Quest 合成服务选择](../../inputs/quest_pro_v74/filesystem/system_ext/etc/init/vendor.oculus.hardware.composer-service.rc)，避免等待本机不存在的事件 |
| 逐眼显示 | Pro 的 [product](../../inputs/quest_pro_v74/filesystem/product/etc/build.prop)指定视口宽 3600，[system_ext](../../inputs/quest_pro_v74/filesystem/system_ext/etc/build.prop)指定旋转 180° 和色差处理模式，[odm](../../inputs/quest_pro_v74/filesystem/odm/etc/build.prop)另有色差与显示拓扑参数 | 核实每项参数由哪个进程在哪个阶段读取。用本机光学和实测屏幕映射决定旋转、色差及视口，分别验证正常 XR、开机和关机充电 |
| 追踪和透视调度 | [Quest 2 trackingservice](../../inputs/quest2_v74/filesystem/system_ext/etc/init/trackingservice-net.rc)和 [mrsystemservice](../../inputs/quest_pro_v74/filesystem/system_ext/etc/init/mrsystemservice.rc)引用的 trackingPolicy、mrSystemPolicy 定义在 [Pro vendor](../../inputs/quest_pro_v74/filesystem/vendor/etc/task_profiles.json)，并涉及[专用调度组](../../inputs/quest_pro_v74/filesystem/vendor/etc/init/hw/init.kona.cgroup.rc)。S1154 展开文件中未找到同名策略 | 在 VRX 内核和热管理允许的范围内落实调度需求。记录线程实际归组、等待、丢帧和降频，比较冷机与持续游戏负载。不能由策略名缺失直接推断重影原因 |

## 三、原厂复用与替换依据

按[系统选型原则](README.md)与[装配规则](01-build.md)执行。每次选择记录硬件条件、第一处偏差、候选组件的接口依赖、与基准同条件的测量及最终取舍。准确性、连续性、延迟、功耗和长期维护都纳入判断。可修改系统、原生算法、驱动、内核、固件或实物。选定后验证旧提供者已退出，受影响的单机参数已重新标定。

## 软件基线与主板的边界

本地 [Quest Pro 启动镜像](../../inputs/quest_pro_v74/partitions/boot.img)和 [VRX S1154 启动镜像](../../inputs/vrx_1154/partitions/boot_b.img)均使用 v2 启动头，内核版本字符串分别为 `4.19.315-cip110-15892-gfe780abfa81e` 与 `4.19.157-perf+`。相同芯片和启动头不能确定驱动、板级配置或模块兼容性。Quest Pro 提供软件基线，VRX 使用本机启动链、内核、设备树、基带、DSP 与配套固件。

## USB 认证和启动顺序的依据

| 原厂材料 | 静态观察 | 待确认的运行结果 |
| --- | --- | --- |
| [Pro init.rc](../../inputs/quest_pro_v74/filesystem/system/system/etc/init/hw/init.rc) 和 [libadbd_auth.so](../../inputs/quest_pro_v74/filesystem/system/system/lib64/libadbd_auth.so) | init 为 `/adb_keys` 设置标签，认证库内可找到该路径和 `/data/misc/adb/adb_keys` | 无历史授权时，当前开发电脑能在界面启动前通过固件公钥认证。出现文件名不代表公钥已经打包或生效 |
| [Pro init.usb.rc](../../inputs/quest_pro_v74/filesystem/system/system/etc/init/hw/init.usb.rc) 和 [USB ConfigFS 规则](../../inputs/quest_pro_v74/filesystem/system/system/etc/init/hw/init.usb.configfs.rc) | adbd 声明为 `disabled` 和 `updatable`，USB 属性触发启动，端点就绪后绑定控制器 | 核实 APEX、服务覆盖、认证策略和权限域。配置中含 Root 标签不证明首次 Shell 是 UID 0 |
| [S1154 USB 规则](../../inputs/vrx_1154/filesystem/vendor/etc/init/hw/init.qcom.usb.rc) | 建立 ADB 的 FunctionFS 端点，设置 USB 控制器和 ConfigFS 属性 | 查清实际生效的属性与触发次序，在框架接管前后均能认证。不要让两个服务争用同一控制器 |

## VRX 两个版本能否直接互换

对比[正式版 S1154 B 槽](../../inputs/vrx_1154/partitions/)和[调试版 S1188 A 槽](../../inputs/vrx_1188/partitions/)。按 Android 启动头逐段读取，按 DTBO 表内偏移与长度分别核对每项，按 ELF 节比较模块。

| 核对对象 | 离线结果 | 对开发的影响 |
| --- | --- | --- |
| boot | 两者为 v2 头，页长 4096，内核版本字符串均含 `4.19.157-perf+`。内核分别为 36,116,496 和 36,378,640 字节，内核和 ramdisk 的内容都不同 | 保留 S1154 配套内核为起点。调试能力单独确定依赖 |
| DTB、DTBO、DSP | boot 内 DTB 相同，DSP 分区相同。两份 DTBO 各 14 项，按内容匹配全部相同，表项顺序不同 | 通过机型、板号和最终生效的设备树识别硬件。不能跨版本照搬序号 |
| 灰度驱动 | `com.qti.sensor.ov7251_master.so` 相同，`ov7251_slave` 库只有 `.note.gnu.build-id` 与 `.gnu_debugdata` 两节不同 | 当前证据不支持用 S1188 从相机库解决曝光异常 |
| 手柄与 QVR | `ivctrl.yaml`、`trinity.txt`、`libqvrservice.so`、`libnordic_command.so` 和 Shadowcreator Nordic HAL 实现相同 | 优先排查调度、板型、调用参数与实际返回 |
| 显示 | `lcd.ko` 全文件不同，已比较的同名 ELF 节内容相同，两者末尾都有模块签名标识 | 核实加载的驱动和面板模式，保留匹配的模块与签名 |

**手柄接线有两个候选。** [设备树解析器](../../tools/vrx_board_tree.py)从锁定的 S1154 boot 读取三份 SoC 设备树，跳过尾部 RTIC 元数据，按符号解析 14 份 DTBO。第 7 项（从 0 起算）为 XR Standalone，`qupv3_se17_spi` 对应 `88c000`、IRQ GPIO 68。第 13 项为 XR APQ SKU4，`qupv3_se19_spi` 对应 `894000`、IRQ GPIO 64。两者均为片选 0、最高 8 MHz。原厂 [init.target.rc](../../inputs/vrx_1154/filesystem/vendor/etc/init/hw/init.target.rc) 与 `libnordic_command.so` 使用前一条路径，[nordic.rc](../../inputs/vrx_1154/filesystem/vendor/etc/init/nordic.rc) 出现后一条。实际选择仍需核对运行中的设备树和驱动节点。

**一次应答只能被读取一次。** 内核 `0x7c339c–0x7c33a0` 取出并清空回执字，类型 5 同时表示左右手绑定位，类型 27 分主机和左右手地址。不得额外开轮询线程消费同一个节点。Shadowcreator 的 `Nordic_Bind_Controller` 函数返回 0 不代表已经绑定。`libnordic_command.so` 的 `write_command` 在 `0x2a9c–0x2abc` 根据绑定掩码选择 5 或 600 毫秒等待。接收器查询不得堵塞相机或手柄采样线程。这两个等待值不能直接解释实际激活延迟。

## 三份 Quest v74 原件如何取舍

[Quest 2 原件](../../inputs/quest2_v74/original/)来自[第三方固件档案](https://cocaine.trade/Quest_2_firmware)，构建号 51421800165500150。完整包摘要见[来源锁](../../manifests/quest2-reference.lock.json)。包内证书验证整包 CMS 签名通过，25 个分区已按载荷元数据核对。此检查确认内部一致性，未独立建立 Meta 证书信任链。下表只覆盖本地三份 v74 样本。

| 对照对象 | 实际结果 | 选择 |
| --- | --- | --- |
| `odm/apex/com.meta.xr.apex` | 三份均为 52,358,837 字节，SHA-256 前缀 `ea82574d4cfc` | 保留一套 Pro XR 运行时，单独适配本机光学参数 |
| `libcmsservice-headset.so`、`libcontrollers_jni.so`、ODM 传感器接口库 | Quest 2 与 Pro 对应文件相同，Quest 3 不同 | 保留 Pro 控制器管理接口，接入联想接收器协议 |
| `trackingservice` 和 `libtrackingengines.so` | 三机对应 ELF 的代码段摘要各不相同。Quest 2 追踪库为 39,898,392 字节，Pro 为 44,860,056 字节 | Pro 的正常启动路径依赖眼脸灯控，[选用 Quest 2 追踪组件](02-tracking.md)。逐手核对 JEDI 模式、时钟、灯表、同步请求和实际位姿，不能据库大小判定 14 灯兼容性 |
| [Quest 2 相机表](../../inputs/quest2_v74/filesystem/odm/etc/cameramuxmode/configv2.json) | 普通模式和手柄组合模式下 0、2 给环境，1、3 给灯环并带曝光控制。纯手势不分灯环时隙 | 恢复曝光控制和灯光时序的一致性。镜头顺序与标定取本机 |

## Quest 原厂控制器接口约定

### 灯珠标定读取

[离线探针](../../tools/vrx_constellation.py)按完整文件摘要选择 Quest 2 和 Pro 的 `libtrackingengines.so`，在 ARM64 模拟器执行局部原始指令。它不修改原件，不把模拟记录写入固件。

| 对比项 | Quest 2 v74 | Quest Pro v74 | S1154 |
| --- | --- | --- | --- |
| 键循环起点（递增指令） | `0x23c9d84` | `0x207dd34` | 每手 14 颗，右手 imu0、左手 imu1 |
| 单条宽度检查 | `0x23ca14c` | `0x207dff4` | `ivctrl.yaml` 给出位置和法向共 6 个分量 |
| 记录写入 | 8 个浮点数和 1 个整数 | 8 个浮点数和 1 个整数 | 每手 14 条位置和法向可按原顺序写入，光学参数尚未实测 |

两份引擎中，同侧 JEDI 内置标定 JSON 逐字节相同，左右各有 15 点。原厂记录前六项为位置和法向，末三项依次是可见角阈值、可靠角阈值、透镜模型索引。Pro 的字段输出指令位于 `0x16589d0`、`0x1658a44`、`0x1658ab8`，Quest 2 位于 `0xb95224`、`0xb952bc`、`0xb95350`。两份原厂样本均为 85°、80°、0，索引指向 `Lensing.Model0`。这些值只用于验证记录布局，不能写入 VRX 的正式标定。

Pro 启用可选 CAD 修正时，在 `0x207c15c` 一带比较输入点表与参考表的字节长度。对照 15 点模板，14 点走到 `0x207c2e4`，跳过这段几何替换。15 点走到 `0x207c184`，继续逐项比较。该分支无法证明后续寻点和融合能使用 14 点。还需核对灯号对应、坐标原点、单位、IMU 外参、逐灯可见角和实际发光时序。

两版均遍历 `Point0` 到 `Point19`，静态分支允许跳过缺失键。向宽度检查提供 6、8、9、10 个数时，仅 9 个数通过。局部追加 14 条或 15 条模拟记录后，末尾非空检查均成功，零条失败。探针未执行文本查找、整份标定加载、点阵匹配、IMU 融合或定位。禁止据此推断解算器支持任意灯数，亦不可为补齐宽度随意填值。

### 控制器服务

核对三份 v74 的 `odm/lib64/vendor.oculus.hardware.sensors@1.0.so` 中 `BpHwControllerStreamingClient` 的事务。下列编号仅适用于已核对的接口和样本。控制器管理、无线接收与光学观测各有独立状态。

| 原厂方法 | 编号 | VRX 需要确认的结果 |
| --- | --- | --- |
| 读标定、启用、停用 | 2、3、4 | 每手实际几何和传感器定义正确，流启动和停止可观测 |
| `setLedOntime` | 6 | 请求单位、硬件能力、实际亮灯窗口和对应曝光帧 |
| `setLedConfig`、`getLedConfig` | 7、8 | 写入、读取和硬件生效状态一致。不支持的能力明确报告 |
| `setBufferedHaptics` | 12 | 仅目标手柄收到震动，持续时间和停止行为正确 |
| `sleepController`、`wakeController` | 22、23 | 对应手别的电源状态、收包和实际唤醒条件一致 |

- Pro 库中 `setLedOntime` 依次写入 8 字节地址和无符号 32 位参数，`0xdd654` 载入事务号 6。`trackingservice` 含设置失败及未进入流状态两条不同的诊断。`libtrackingengines.so` 的 JEDI 诊断含 34 微秒。该值描述引擎对亮灯的假设，尚未测得联想灯环脉宽。
- S1154 的 `libnordic_command.so` 有 `set_led` 导出。核过的两套 Nordic HIDL 方法名中未发现与 Quest 逐手设置脉宽直接对应的方法。还需查清指示灯与追踪灯、命令单位、定时源和确认机制。不能据函数名下发命令。
- 组合模式下要同时核实曝光控制目的、灯光请求和像素。不得凭单个固定曝光与 ISO 推断帧用途。采样时间、处理时间、惯性标定和 IMU 安装位置必须从实际接口核实。

## 共用的 Guardian 与独立的机型资源

Quest 2、Pro 和 Quest 3 的 `system_ext/priv-app/Guardian/Guardian.apk` 均为 8,461,612 字节，SHA-256 为 `9cacbbc53e44566419661a4ef8b4b699f2fecedd70a836f665b53b2ef9a2cb65`，内部 `libguardian.so` 也相同。独立资源包 Hollywood、Seacliff、Eureka 各有差异。保留 Guardian 原件，核实运行时手柄类型、测地参照点、房间坐标及引导资源。主程序相同不能证明本机走了相同分支。

## 需要用实机复现的问题

以下是既有观测，用于选择测量点。没有一项能单独证明新机型的故障原因。

| 记录来源 | 已观察到 | 仍要区分 |
| --- | --- | --- |
| 旧版追踪记录 | 一次三路停止读帧，约 718 ms 后 VIPER 缺图降级。另一次连续 18 条头姿记录停在 74.76 秒，依然显示有效 | 先失败的是采集、缓冲归还、IMU、队列消费还是追踪内部 |
| 旧版灯环试验摘要 | 曾有左右手匹配和融合记录，另有 `OutputTracked=0`、亮灯控制错误和约半分钟后的停流 | 需要同一次会话逐帧关联。发现灯点不能证明应用得到了位置 |
| 用户桌面测试 | 手柄放着未动，头显降低约 32 cm，旧采样的两手高度一起变化约 3 cm。静止时还出现过位置近、高或偏斜 | 位姿本身、相机与头部外参、时间错配、模型挂点和透视成像 |
| 用户边界测试 | 手柄触地后网格仍悬空，画线时高度变化。有一次确认值与写入值同为 −0.854568 m | 先查物理接触点、坐标原点和地图变化，再查渲染与保存 |
| 用户显示测试 | 中央横缝曾消失，转头重影仍存在。旧窗口曾报每秒 43–45 个 Stale，另有休眠期 SurfaceFlinger 崩溃 | 缺新姿态、排队、重复呈现、光学余晖和休眠释放要分开验证 |

测量时保留同一会话的请求、硬件生效时刻、消费者输出和最终显示。首轮验收见[运行控制图](08-runtime.md)。
