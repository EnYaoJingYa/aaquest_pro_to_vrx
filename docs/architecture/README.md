# Quest Pro v74 × ThinkReality VRX

[VRX、Quest 2、Quest 3、Quest Pro 硬件对照清单](09-hardware-comparison.md)

**运行架构**　[运行控制图](08-runtime.md)　·　[故障证据与验收范围](07-review.md)

**系统架构与适配边界**　·　[构建与分区](01-build.md)　[相机与追踪](02-tracking.md)　[手柄](03-controllers.md)　[显示](04-display.md)　[透视与边界](05-guardian.md)　[启动与恢复](06-startup.md)

上层保留 Quest Pro v74 的大厅、面板、应用和交互。联想 S1154 提供内核、驱动和设备服务。两者之间的代码分布在五张逻辑镜像中，主要集中在 `system_ext` 和 `odm`。总图从上向下读，箭头表示上层依赖哪些下层能力。各专题图再按数据与请求的实际方向展开。

```mermaid
flowchart TB
    subgraph apps["01　Quest Pro v74 · 用户界面"]
        guardian["Guardian · 透视与边界"]:::quest
        home["大厅、面板与 XR 应用"]:::quest
    end
    subgraph consumers["02　Quest 服务"]
        mr["MRSystemService"]:::quest
        track["TrackingService"]:::quest
        input["Quest 原生控制器管理"]:::quest
        xr["VrDriver · XR 合成器"]:::quest
    end
    subgraph adapters["03　项目适配层"]
        sensors["system_ext · 相机与 IMU"]:::bridge
        controls["system_ext · 手柄 HAL"]:::bridge
        timing["odm · XR 显示适配"]:::patch
    end
    subgraph device["04　VRX S1154 · 设备侧"]
        hw["QVR、QXR 与传感器"]:::vrx
        pad["Nordic 手柄驱动"]:::vrx
        panel["SDE 与双眼面板"]:::vrx
    end
    guardian -->|透视| mr
    guardian -->|空间定位| track
    home -->|头姿| track
    home -->|按键与位姿| input
    home -->|图层| xr
    mr -->|灰度与彩色| sensors
    track -->|双目与惯性| sensors
    input -->|状态与交互| controls
    track -->|灯环几何与手柄 IMU| controls
    xr -->|调度与交换| timing
    sensors --> hw
    controls --> pad
    timing --> panel
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef patch fill:#F1E8FF,stroke:#8455BA,color:#492373
```

**读图**　蓝色为 Quest 消费端，绿色为项目服务或适配代码，橙色为 VRX 设备侧，紫色为对原厂组件的局部修改，灰色为配置、产物或观测点。颜色按节点在当前图中的职责划分。蓝色服务的二进制也可能带有局部修改。总图省略共享依赖，例如 Guardian 在划界时也需要手柄输入和新鲜的头部位姿。

## 从现象追到源码

| 入口 | VRX 与 Quest 的交接点 | 先查哪一层 |
| --- | --- | --- |
| [镜像与启动](01-build.md) | 原厂分区、设备校准、构建产物 → 五张镜像 → Virtual A/B | 配方选取的底板、安装路径、当前槽位 |
| [启动与摘戴](06-startup.md) | Android 启动条件、双目验证、佩戴与服务重建 | 核对启动条件与数据是否恢复 |
| [头部位置不动](02-tracking.md) | Android 直连 IMU 和双目追踪相机 → Meta 传感器接口 | 分别核对 IMU 样本数、相机帧数、头姿时间是否推进 |
| [手柄偏位、丢失或误触](03-controllers.md) | Quest 使用手柄惯性样本、标定和灰度相机追踪两个灯环 | 引擎选择、光学识别、位姿时效和手柄输入 |
| [转头重影或撕裂](04-display.md) | Quest 时间扭曲与缓冲交换 ↔ SDE 同步和面板 | 当前激活表面、提交节奏、旧帧和佩戴观察 |
| [透视键和地面设置](05-guardian.md) | GPIO → Guardian 请求，MR 和追踪服务提供图像与空间数据 | 按键分发、允许切换、首帧、地面预览和锚点 |

## 哪些地方改过原厂实现

- **设备接口**　[相机](../../src/system_ext/camera_service/vrx_meta_camera_service.cpp)、[IMU](../../src/system_recovery/imu_service/vrx_meta_imu_service.cpp)、[手柄](../../src/system_ext/controller/quest_host/source/vrx_controller_unavailable.cpp)各自提供上层使用的接口。
- **闭源组件**　[追踪与光学配方](../../src/system_ext/tracking/build_system_ext_tracking.py)处理无内向摄像头时的服务装配、传感器变换和追踪库等成员。[MR 引擎](../../src/system_ext/mrengine/build_mrengine.py)和 [XR 运行库](../../src/odm/xr_apex/vrx_compositor_timing.py)各有独立修改点。原厂应用仍承担交互逻辑。
- **兼容配置**　[系统底板](../../recipes/images/system_base/build_system_base.py)处理 VNDK 与 Composer 兼容要求。[系统扩展配置](../../src/system_ext/config/build_system_ext_config.py)组织启动项、属性与策略。[产品配方](../../recipes/images/product_b/build_product_b.py)设置视口和垂直切片，保留 Guardian 原厂偏好。

## 代码存在与实机可用分开记录

这组图描述当前工作树。每个专题均列出源码入口及可观测信号。最近一次 USB 混合版测试中，头姿记录曾停在 `74.76 s`，同时仍标为 `6DOF / Valid`。用户也反馈机身透视键失效。图中的通路表示代码设计，不能据此把追踪、透视、手柄对齐或重影登记为通过。功能验收见[验收说明](../FUNCTIONAL_ACCEPTANCE.md)。

维护时直接编辑各页的 Mermaid 代码块。增加服务时核对构建入口、镜像落点、运行接口和消费方。新增现场记录要区分同一次启动内的时间和不同设备的时间，避免把房间地图、密钥或设备标识写入图中。
