# 03　Quest 如何使用 VRX 手柄

[系统总图](README.md)　·　[相机与追踪](02-tracking.md)　·　[运行控制](08-runtime.md)

Quest Pro v74 的控制器管理服务（CMS）与 TrackingService 通过手柄 HAL 和相机 HAL 获取传感器数据。VRX 兼容层负责设备协议、标定与时间戳。手柄位置只由 Quest 解算。能读到按键或建立设备对象，仍需另验光学追踪是否工作。

```mermaid
flowchart LR
    cfg["SYSTEM · nice_constellation = jedi"] --> track["Quest TrackingService"]
    pad["左右 VRX 灯环手柄"] --> radio["S1154 Nordic HAL"]
    radio -->|地址、连接、电量| provider["IControllerProvider"]
    radio -->|共享内存内的惯性和按键样本| provider
    provider -->|状态和按键| cms["Quest CMS"]
    cms -->|震动| provider
    provider -->|Nordic 指令| radio
    ui["配对面板"] -->|配对、解绑、取消| provider
    pad -.->|灯珠| optics["VRX 追踪相机"]
    optics -->|带曝光时间的灰度帧| camera["相机 HAL"]
    camera -->|按请求交付 constellation| track
    provider -->|手别、IMU 和灯珠标定| track
    track -->|有效空间位姿| app["大厅、Guardian 和 OpenXR"]
    cms -->|交互| app
```

## 原厂引擎选择

[系统配方](../../recipes/images/system_b/build_system_b.py)在 `/system/etc/trackingservice.cfg` 顶层声明 `nice_constellation = "jedi"`。Quest Pro v74 的原厂 trackingservice 在 0x72154 查找这一项，缺失时经 0x73078 跳过光学模块。存在时只接受 `jedi` 或 `ruby`。前者对应 Quest 2 的灯环。联想手柄用 [S1154 自身的 14 颗灯珠数据](../../src/system_ext/config/vrx_controller_geometry.py)。Quest 2 的固件和灯珠坐标都不进入镜像。

核对 `Tracking capability glue for constellation`、相机流订阅、光学识别和最后的空间位姿。仅有 `Creating RemoteConstellationTrackedDevice` 只能证明已注册手柄。

## 协议和坐标

- [驱动接口](../../src/system_ext/controller/gateway_native/sources/vrx_controller_nordic_query.cpp)分别查已绑定和在线槽位。共享内存只读，换绑重置对应的游标。电量查询、无线在线和空间追踪分别判定。
- [控制器服务](../../src/system_ext/controller/quest_host/source/vrx_controller_unavailable.cpp)以头显追踪能力上报，保留实际 VRX 型号。v74 通过该接口注册手柄，客户端使用 JEDI 外形。外形选择不决定定位算法。
- [状态和输入](../../src/system_ext/controller/gateway_state/source/vrx_controller_state_stream.cpp)按订阅者与手柄地址写队列。只发送有时间戳的传感器数据，不生成外部位姿。松开扳机和断开连接都要提交实际释放状态。
- [惯性数据](../../src/system_ext/controller/gateway_native/sources/vrx_controller_imu.h)与[灯珠标定](../../src/system_ext/config/vrx_controller_geometry.py)采用同一局部坐标轴。S1154 每手 14 颗灯，原厂配置的第一组是右手。VRX 原始传感器向量与灯珠坐标统一为 (x, z, −y)。当前沿用驱动输出的物理量，Quest 解析器使用单位惯性校准和零原点。这项假设需要实机检查。
- [相机目录](../../src/system_recovery/camera_catalog/generate_camera_catalog.py)提供普通和手柄联合模式。短曝光使用逻辑槽 1、3，环境与头显定位使用 0、2。VRX 控制实际曝光与脉冲。未实现的曝光写操作不会报告成功。

## 验收顺序

1. 逐手检查 CMS 在线、TrackingService 创建设备、请求标定及订阅 IMU。核对相同地址、进程和实际出队进展。
2. 检查追踪引擎申请的功能等级、相机用途、实际到达的短曝光帧及左右手独立输出。仅注册能力、创建队列或发现亮点均不能证明已经获得位姿。
3. 使用同一时刻的头姿和手柄记录，分别检查静止漂移、平移、转腕、短暂遮挡恢复与双目实物对齐。不能将静止的过期位置作为新样本。
4. 分别验收地面接触、射线、对齐和重连。双眼显示与手柄物理标定须独立检查。
