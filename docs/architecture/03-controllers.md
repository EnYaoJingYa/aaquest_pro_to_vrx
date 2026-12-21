# 03　联想手柄如何进入 Quest

[系统总图](README.md)　·　[上一页 · 追踪](02-tracking.md)　·　[下一页 · 显示](04-display.md)

**连接、按键和空间位姿分开传输。** 两手可以独立出现，一只手的连接状态不能证明另一只手已追踪。原生服务使用同一目标时刻的两套头姿，把联想世界中的手柄本体变换到 Quest 世界。

## VRX 灯环追踪与 Quest 2 手柄模型

Quest Pro v74 提供运行环境。VRX 的 SCTRL 根据头显相机和手柄 IMU 解算本体位姿。配对记录使用头显追踪能力，CMS 连接日志将两手归为 `JEDI`。Quest 2 和 Quest 3 都用到头显追踪能力，不能凭这一位选定外观。Quest Pro 自追踪手柄的路径不参与这条链路。

```mermaid
flowchart LR
    mode["Quest v74 · 头显追踪型"]:::quest
    real["VRX · 左右实体手柄"]:::vrx
    flags["头显追踪 · 位 9"]:::bridge
    model["型号 Lenovo VRX"]:::bridge
    host["Quest v74 · CMS 槽位"]:::quest
    mode -.->|能力语义| flags
    real --> model
    flags --> host
    model --> host
%%styles
```

[配对记录](../../src/system_ext/controller/gateway_native/sources/vrx_controller_paired.cpp)设置 `1u << 9`，不置自追踪位 10。`model` 写入 `Lenovo VRX`。图中虚线表示行为参考，构建不需要装入 Quest 3 手柄固件。[控制器服务](../../src/system_ext/controller/quest_host/source/vrx_controller_unavailable.cpp)向 CMS 提供[联想工厂描述](../../src/system_ext/controller/gateway_native/sources/vrx_controller_factory.h)，向 trackingserver 提供[构建时生成的 v74 标定结构](../../src/system_ext/config/vrx_controller_geometry.py)。其中 LED 几何来自 VRX。兼容结构的 IMU 和镜头字段不参与本工程的手柄位姿解算。

`ivctrl.yaml` 先列右手再列左手，CMS 与位姿接口按左手、右手排列。SCTRL 和 CMS 保留工厂坐标。给 Quest `trackingserver` 的 `ModelPoints` 每手包含 14 颗灯珠，位置和法向都从工厂 `(x, y, z)` 转到预测本体局部坐标 `(x, z, -y)`。这个变换只在构建时执行一次。外圈 7 个点另用于模型和接触面计算。追踪服务请求标定只能证明它读过这份数据，不能证明它用这些点重新解算了手柄。

启用 `VrxCompat` 诊断时，服务在手柄失追时输出 `last_submit`，保留该手最后一次成功入队的头部相对位姿、采样和目标时间。参考系或手柄地址变化会清空记录。记录只供诊断，不会再次送入追踪服务。[日志检查器](../../tools/verify_controller_alignment.py)按手别和失追时间匹配这条记录，从本机工厂标定推算四个灰度镜头各自视野内的灯珠数和其中朝向镜头的数量。它无法从预测位姿得知遮挡、曝光、亮度或实际识别结果。旧日志缺少对应记录时不推算。

## 数据与触觉方向

```mermaid
flowchart TB
    oem["VRX · HandShankService"]:::vrx
    qvr["VRX · QVR 头姿"]:::vrx
    helper["ODM 头姿辅助服务"]:::bridge
    gate["PoseGateway.apk"]:::bridge
    socket["vrx.controller.pose"]:::file
    qhead["Quest 头姿库"]:::quest
    subgraph scaffold["system_ext · 手柄服务"]
        state["按手维护地址、连接与输入"]:::bridge
        pose["PoseLoop · 时效和重新捕获"]:::bridge
        undo["按采样时头姿撤销 SCTRL 发布位移"]:::bridge
        reg["双头姿配准与送达预测"]:::bridge
        provider["IControllerProvider"]:::bridge
    end
    cms["Quest 控制器管理服务"]:::quest
    inj["Quest 位姿注入接口"]:::quest
    oem <-->|取样与震动| gate
    gate <--> socket
    socket --> state
    socket --> pose
    state --> provider <-->|输入与震动| cms
    qvr --> helper
    helper -->|采样时的位移| undo
    helper -->|预测目标时的头姿| reg
    qhead --> reg
    pose --> undo --> reg
    reg -->|逐字段提交| inj
    inj -->|手柄本体| profile["ODM · OpenXR 握持点与射线"]:::bridge
    profile -->|grip| app["使用 OpenXR 的应用"]:::quest
    profile -->|grip| shell["VrShell · 手柄显示"]:::quest
    ring["SYSTEM_EXT · 带环模型安装姿态"]:::bridge --> shell
    profile -->|aim| floor["Guardian · 灯环接触点"]:::bridge
    provider -.->|触觉命令| socket
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

图中的手柄服务为 `vrx-controller-scaffold`。虚线是它经套接字回发的触觉命令，双向箭头表示接口同时传输输入和反馈。网关同时回送触觉执行结果。连接与按键进入控制器管理路径，位姿通过独立 Binder 接口 `ITrackingDataInjectionService` 提交。图中的 `vrx.controller.pose` 是抽象命名空间内的本地套接字。

### 配对与唤醒

联想通过左右槽位发起配对，Quest 的管理服务按无线地址操作。网关把原厂扫描请求转成选择左右手的通知。新配对从[手柄面板](../POSE_GATEWAY.md)发起，已连接的手柄使用厂商实际返回的地址。解绑时按槽位确认，来自 Quest 管理服务的地址还必须命中在线手柄。

面板通过独立的 `vrx.controller.management` 本地套接字连接[配对服务](../../src/system_ext/controller/gateway_native/sources/vrx_controller_pairing.cpp)。服务核对对端的 SELinux 域，面板核对系统服务的 UID。只有一次配对或解绑能占用无线服务。绑定状态、当前连接、最近位姿提交分别采集。某只手柄暂时读不到序列号或电量时，另一只手柄可以独立报告。

## 从两个世界得到同一个本体位姿

用 `A_from_B` 表示将 B 坐标变换到 A 坐标。头姿配准和手柄预测使用相同的单调时钟目标 `t`。SCTRL 发布位姿所用的光学采样时间 `s` 更早，先按 `s` 还原本体位置。

```text
BodyPosition(t) = PublishedPosition(t) - PublishDelta(s)

QuestWorld_from_Body(t)
  = QuestWorld_from_Head(t)
  × inverse(LenovoWorld_from_Head(t))
  × LenovoWorld_from_Body(t)
```

- [联想侧取样](../../src/system_ext/pose_gateway/java/ControllerPoseGateway.java)按槽位管理服务绑定、手别和世代。保留本体、握持点、射线和测量时间，避免把射线当本体送入 Quest。
- S1154 的 `Context::load_device_config` 从工厂传感器标定生成发布变换。`SolverThread::publish` 用采样时的头姿把这段局部位移转到追踪空间。它随头部转动，手柄本身可以是静止的。SCTRL 使用旋转向量和 `sensorHeadOffset` 的 Z 分量。头显光学中心仍按 Monado 的欧拉角和完整三轴偏移计算。
- [头姿协议](../../src/odm/vrx_controller_qvr_protocol.h)第 2 版同时传递 `s` 和 `t`。ODM 从相邻有效观测插值得到 `s` 时刻的传感器方向。缺少覆盖该时刻的观测时拒绝本帧。[位姿消费端](../../src/system_ext/controller/gateway_state/source/vrx_controller_pose_input.h)只从本次取出的本体、握持点和射线原点各减去一次同一向量，保留原始方向、速度、头显位置及追踪状态。
- [预测时钟](../../src/system_ext/pose_gateway/native/vrx_controller_prediction_time.h)只调整调用联想 `getPoseWithPrediction` 的入参。S1154 先换算到启动时钟，再依共享 IMU 区域中同一个模式字节将查询时间减去 11 或 22 毫秒。网关按该模式计算反向时间差，使厂商库向 SCTRL 请求 `t`。调用过程中模式切换的结果会被丢弃。原始观测时间、对外发布的目标时间、头姿时间和失追期限均保持原值。SCTRL 仍可根据可用 IMU 数据限制预测时长。
- [ODM 头姿辅助程序](../../src/odm/vrx_controller_qvr_helper.cpp)使用[工厂生成的头部参数](../../src/odm/build_controller_head_helper.py)。[双头姿读取器](../../src/system_ext/controller/gateway_state/source/vrx_controller_heads.cpp)通过 `IHeadProvider` 向辅助程序取联想头姿，通过 `libheadtracker.oculus.so` 查询 Quest 头姿。
- 两手共用一条 QVR 时间线。辅助程序最多保留 32 个有效头姿，按各自的目标时间选取相邻观测。较晚到达的请求可以命中较早的观测，只有目标晚于最新观测才允许向前预测。采样间隔超过 100 毫秒、时间回退、退出 VR 模式或失去有效位置时清空历史。日志中的 `depth` 表示选中的上界观测距最新观测有几帧。该历史只用于对齐头姿，不能补造手柄测量。
- [位姿循环](../../src/system_ext/controller/gateway_state/source/vrx_controller_state_stream.cpp)调用[配准与预测](../../src/system_ext/controller/gateway_native/vrx_controller_head_alignment.h)。当前逻辑按本体配准，不用固定距离或角度覆盖工厂参数。速度预测只处理送达延迟，无法消除静止时的模型偏移。
- 头显仅有有效旋转时，暂停双手空间注入，保留配对和按键，持续向联想头姿服务请求新样本。恢复到新鲜且时间推进的 6DoF 后，丢弃旧测量和旧配准，左右手独立重新捕获。`controller reference` 记录空间状态切换，`resumed hand=` 表示新样本已提交。最终显示还需检查 Quest 侧有效位姿和佩戴效果。
- [Quest 注入实现](../../src/system_ext/controller/quest_host/source/vrx_quest_tracking_injection.cpp)在等待 Binder 后再检查时效，分别提交位置、朝向、加速度和速度。入队、接收部分字段和接收全部字段是不同结果。
- [控制器接口与触觉](../../src/system_ext/controller/quest_host/source/vrx_controller_unavailable.cpp)和[启动声明](../../src/system_ext/config/vrx_controller_unavailable.rc)共同确定设备接口。文件名含 `unavailable` 的历史源码仍有实际实现。

## 什么时候需要重新捕获

| 条件 | 处理范围 | 可观测信号 |
| --- | --- | --- |
| 单手缺少有效位姿达 250 ms | 只失效对应手的位姿，保留另一手的期限 | `pose_timeout hand=` |
| 头姿服务重启或读取期间发生切换 | 丢弃当前批次，两手都重新取样，保留配对 | `head session reset reason=` |
| Quest 头姿读取失败或数据无效 | 拒绝这次观测，保留会话并记录原因 | `head sample quest_failed`、`head sample quest_invalid` |
| 服务仍运行且返回数值有效的旧头姿 | 仅靠服务代次和读返回值无法证明数据新鲜 | 对照头姿时间、手柄目标时间、实际测量时间 |

## 本体、握持点与射线

运行时决定使用哪种交互配置。显示模型的外观无法证明具体使用了哪条路径。Quest Pro v74 的 `libvrapiimpl.so` 包含 Touch（含 Quest 2）、Touch Plus、Touch Pro。三条路径都由 [ODM 配方](../../src/odm/xr_apex/build_vrx_guardian_runtime.py)在创建动作时读取同一套 [S1154 参数](../../src/system_ext/config/vrx_controller_geometry.py)。原厂追踪服务仍接收手柄本体。握持和射线各自基于这个本体计算一次，二者互不串联。

| 参考点 | 沿本体轴的位移（毫米） | 绕本体 X 轴旋转 |
| --- | --- | --- |
| 握持点 `grip` | (0, −12, 8) | 42.34° |
| 射线 `aim` | (5, 0, 0) | 0° |

在 v74 原厂 Touch 表中，握持点为 (0, −30, 40) 毫米、60°，射线原点为 (0, 0, −55) 毫米。两组数据之差是局部参考点之差。不能把它当成虚拟手柄相对于真手柄的实测偏移，也不能给世界坐标直接加固定偏移。

### 模型安装位置

Quest 2 的 `hollywood` 固件 51421800165500150 仅用于交叉核对。其 `jedi` 左右手 GLB、渲染模型服务、`libvrapiimpl.so`、`libvrruntimeservice.so`、`libshell.so` 和 `libguardian.so` 与工程内的 Quest Pro、Quest 3 v74 对应文件逐字节相同。构建只从锁定的 Quest Pro 取模型。

1. [ODM 选型](../../src/odm/xr_apex/build_vrx_guardian_runtime.py)保留每只手已有的型号。型号为零且头显不在 v74 机型表时，VRX 使用原厂 Hollywood 返回值 6000。渲染选择器将 6000 至 6999 映射到资源表第 2 行，按从零开始的索引计数。该分支不改变连接或追踪状态。
2. VrShell 的 `controller_pose_left/right` 读取 `grip/pose`。平台 `oculus.internal.AssetManager` 通过 `Resources.getSystem().openRawResourceFd` 读取带环模型。第 2 行的左右 GLB 分别为 `0x0110000e` 和 `0x01100010`。
3. [几何计算](../../src/system_ext/config/controller_ring.py)先用骨骼世界变换和逆绑定矩阵还原静态外壳，再在握持坐标中拟合外圈支撑面与圆心。用 S1154 本体到握持点的逆变换表达七颗外圈灯珠，按最短旋转对齐法向和圆心。[资源覆盖包](../../src/system_ext/config/controller_models.py)只更新模型的 `grip` 节点。没有逐帧计算，也不改 `aim`、输入或地面坐标。

原始 `jedi` 模型在 S1154 握持点下的支撑面法向差约 18.75°，圆心距离左手 27.31 毫米、右手 31.83 毫米。模型支撑圈半径约 39.82 毫米，灯珠半径约 45.63 毫米，保留原模型尺寸。圆环本身不能给出绕法向的扭转角，也不能给出灯珠到塑料外壳的厚度。实机验收要确认启用了覆盖包、渲染进程实际取到的模型，以及只移动头显时双手是否保持静止。

[离线回放](../../tools/verify_controller_alignment.py)按手别和 `target` 配对 `VrxCompat local` 与 `local_q`。指定 `--odm` 后解码镜像内六处动作参数，检查本体位姿与局部变换的乘积能否重现联想同帧握持点和射线。仍需单独核对屏幕上的模型、透视深度、头动时的静止漂移和边界触地。

在双手放稳、只移动头显的已知区间，可加 `--stationary-targets 起始target 结束target`。两个值均取日志里的单调时钟纳秒。按手别和同一测量时刻比较灯环外圈最低 LED 的高度，拒绝跨参考系、跨设备代次的比较。报告同时列出首尾差与极差。新日志直接记录 `source_y`，旧日志用同帧头部相对位置、旋转、双世界竖直轴和头高之差反推。`published_y` 记录联想预测输出，`source_y` 记录撤销发布位移后的高度，`shift` 为撤销的三轴位移。工具核对高度差、位移长度和预测前后的同帧关系。旧日志缺少这些字段时只能估算。LED 高度也不能作为外壳接触面的独立实测。

同时指定 `--odm`、`--system-ext` 和 `--stationary-targets` 时，工具从两张成图读取动作参数和已签名的模型资源。对同一段 `contact` 上方向采样，在同一套握持坐标下比较原始与修正后的 JEDI 模型，输出法向与竖直方向的夹角范围、模型最低点相对外圈最低灯珠的高度差。仅用于灯环朝下的静置片段。它不测量塑料壳厚度、相机深度、实际模型缓存或桌面高度。

网关在预测前后核对 SCTRL 采集时间、游标、追踪状态与质量。中途换帧会丢弃这次预测，重新执行一次完整取样，禁止把上一帧时间用于新一帧的位移修正。诊断开启时，换帧重取会记录 `VrxCompat observation_retry`，成功发布的采样按目标时刻抽样记录 `VrxCompat prediction`。其中 `raw_y` 是预测前的本体高度，`delta` 是从原始采样到预测目标的三轴位置变化，单位为米。工具按手别、目标时间、采集时间关联 `contact`。若没有预测前记录，结果为 `null`，不能据此断言预测没有误差。

`pose_loss age_ms=0` 表示当前参考系尚无有效历史，计入 `no_prior_pose_count`。已经有样本后出现的 `pose_timeout` 按左、右手分别计数。两种情况都会使整段日志验收失败。

### 扳机输入与虚拟食指

Quest 2、Quest Pro 和 Quest 3 的 v74 手柄服务将前扳机行程和侧握行程分开发送，另有触摸和接近状态。三者对应的输入转换起点为 `0x99018`、`0x9d1ac` 和 `0xaf62c`。S1154 的 `javaUpdateEvent_Oculus` 也分开发送触摸和行程。保留原始触摸和按键，不能把硬件掩码直接当作 VrApi 的位编号。Quest 2 仅用于对照，不参与构建。

大厅里要区分控制器扳机模型、Avatar 动作和透明手的骨骼。v74 VrShell 在 `libshell.so` 的 `0x863044` 附近请求符合控制器握持范围的 OpenXR 手部关节，允许光学手和控制器两种数据源。控制器分支在 `libvrapiimpl.so` 的 `0x34000c` 读取行程、侧握和手指状态。支持独立弯曲数据的型号走单独分支。传统 Touch 在没有独立弯曲数据时先按状态选取食指基础姿势，再叠加扳机行程。因而即使全按，仍选中指向姿势时食指也只能略微弯曲。

外观选择和关节解算各自读取型号。外观使用上述资源表。关节解算在 `0x33f584` 查询已连接控制器，通过 `0x470e04` 读取对象字段 `+0x2a0`，在 `0x33ff64` 选择手部姿势表。加载了 JEDI 模型不能证明这次查询的返回值。

[食指适配](../../src/odm/xr_apex/vrx_controller_index.S)在 ODM 的控制器关节解算入口 `0x34014c` 只处理传统 Touch 和 JEDI。有效前扳机行程超过原厂阈值 `0.01` 时选择原厂扣扳机姿势，继续用实际行程解算。松开时按原厂状态判断指向、休息或搭在扳机上。侧握、点击、触摸、定位、独立弯曲路径和光学手部追踪不变。

[离线回放](../../tools/controller_probe/replay_index.py)用原厂和成图中的 ARM64 代码对比左右手的 26 个关节。初始条件设为指向时，全按的食指近端指间关节弯曲角从 12.53° 变为 50.17°。这是模拟输入的结果，旧日志没有同帧的 VrApi 状态和最终渲染，无法证明设备当时选中了哪条分支。

实测时用 [只读采集](../../tools/capture_vrx_compat.py) 的 `--controller-input` 读取同手 `Triggers: fore` 和 `grip`。报告中的 `controller_travel` 将追踪快照与已有的网关输入日志分开统计。按键计数不能代替行程。分别观察大厅里左右手从伸直、半扣、全扣到松开的变化，单按侧握时检查食指，另核对点击和松开事件。只看输入值不能验收动画。

无线电完整状态与联想网关增量事件共用扳机零位过滤。原始值 9 和 10 之间的最低档跳变归零，握键、触摸和其余档位独立。网关延迟达到 250 毫秒的按下事件不再补发。连续 20 毫秒较新的无线电松开样本可纠正漏掉的松开，样本间隔超过 10 毫秒重新计时。光学失追本身不取消长按。用 `VrxCompat event`、`VrxCompat input` 和 `VrxCompat radio release` 区分事件源、实际发送值与松开纠正。

[网关编译](../POSE_GATEWAY.md)　·　[ARM64 配准回放](../../tests/test_controller_registration.py)　·　[诊断工具](../../tools/capture_vrx_compat.py)

## SCTRL 初始化和恢复

[联想服务绑定](../../src/system_ext/pose_gateway/java/LenovoControllerHost.java)分别连接输入插件和 S1154 手柄服务，向后者注册独立的客户端。原厂服务在首个客户端注册时恢复追踪，最后一个退出时暂停。息屏时释放本会话的注册。无线电已连接、能收按键并不能证明光学位姿有效。

[预测接口](../../src/system_ext/pose_gateway/native/vrx_controller_prediction.cpp)按服务实例和共享内存标识管理一组左右手共用的映射。第二只手接入时复用映射，避免重置两手的读取游标。服务或映射变化时重新初始化。

[单手健康检查](../../src/system_ext/pose_gateway/java/ControllerPoseHealth.java)在取样冻结 1.5 秒、未初始化 3 秒或预测失败 3 秒时记录 `OEM pose fault`。时间戳推进的 `Lost` 表示仍在出样。监测不替换共享内存，不重绑双手。正常摘戴、真实断线和服务代次变化仍按生命周期处理。

[头姿辅助进程](../../src/odm/vrx_controller_qvr_helper.cpp)在有请求时每半秒检查 QVR。只有通过 6DoF 状态和工厂质量检查的头姿时间戳才算进展。连续请求期间 6 秒无进展仅记录故障，保留原客户端。请求或轮询间隔超过 1.5 秒重新计时。

按同一只手、同一目标时间关联 `VrxCompat contact`、`map` 和 `delivery`，分别检查本体坐标、双头姿读取及配准、等待及 Binder 交付。诊断默认关闭。联想和 Quest 两套世界坐标的原点会分别重置，须取同一时刻的头姿。直接计算 Quest 头部位置加上旋转后的手柄相对联想头部向量，保留实体手柄本体的局部坐标，不把模型角度写进世界坐标变换。

## 参考坐标系切换

[双头姿配准](../../src/system_ext/controller/gateway_native/vrx_controller_head_alignment.h)用上一次变换预测新 QVR 头姿在 Quest 空间中的位置和朝向。比较相邻 250 毫秒内的残差，超过 12 厘米或 15 度时丢弃该批并重新捕获。阈值只用于发现突变，需实测误判率。共同转头和四元数正负号变化不触发重置。

[注入端](../../src/system_ext/controller/quest_host/source/vrx_quest_tracking_injection.cpp)分别管理左右手的失效代次。每次 Binder 写入前检查代次、头姿冻结和目标时间。一次姿态拆成五次原厂调用，任何一项失败即停止本批，已接受的部分无法回滚。单手失效不清空另一手。头姿冻结、仅旋转有效或参考系切换时，停止双手后续空间写入，保留实际配对与输入。v74 的五个字段更新接口没有单手失效指令，已经写入的旧姿态仍可能出现在 Quest 转储中，判断时须比较时间戳。静态握持点、倾斜与射线偏差还需要实机对齐验证。
