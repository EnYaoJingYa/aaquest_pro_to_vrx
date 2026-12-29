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

## 原厂配对与重连

[S1154 原厂 `JoystickInterfaceManager`](../../inputs/README.md)把配对视作 Nordic 无线槽位状态机，不依赖 Quest 手柄广告或蓝牙配对数据库。当前适配层按相同顺序实现：

- **绑定**：`Bind(type=0/1)` 发送 `Nordic_Bind_Controller(type)`，之后以 500 ms 周期轮询 `Nordic_Get_Bind_State`，最长 120 秒。低 4 位表示左手、高 4 位表示右手。成功或超时/取消时发送 `Nordic_Cancel_Bind` 结束配对窗口。原厂允许对已绑定手直接添加新手柄，结果会替换同手旧手柄；适配层不再用 `EALREADY` 拒绝。
- **解绑**：`Unbind(0/1)` 直接发送 `Nordic_Unbind_Controller(slot)` 并轮询对应槽位归零；`Unbind(2)` 按原厂顺序先在 500 ms 后解绑左手、再解绑右手，只有两侧绑定位都清零才完成，超时会分别取消两侧配对窗口。
- **连接**：`Nordic_Get_Connect_State` 与绑定状态分开读取。已绑定但离线是正常状态；手柄按键或摇杆唤醒后直接重连，不重新发送绑定命令。
- **身份缓存**：Nordic 绑定状态保存在 MCU 侧，Quest CMS 仍需要手柄 MAC/序列号才能创建设备对象。适配层把不含配对/信任状态的身份缓存写入 `/mnt/vendor/persist/misc/vrx_controller_identities.bin`（受限类型 `vrx_controller_cache_file`），该位置不受 `/data` 双清影响；旧 `/data/misc/vrx_controller/identities.bin` 只读取一次并自动迁移。这样首次开机时已绑定但休眠的手柄能以 `connected=0` 枚举，唤醒后状态流可直接把同一地址置为已连接，不再出现 `state change for unknown controller`。

Quest CMS 首次启动枚举和系统内配对入口都使用同一套 `IControllerProvider` 管理接口；扫描请求会打开[配对 GUI](../POSE_GATEWAY.md)，由后者调用上述按手别状态机。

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
4. 分别验收首次进入系统配对、进入系统后配对、已绑定但离线按键重连、同手替换、单侧/双手解绑及双清后重连。双眼显示与手柄物理标定须独立检查。
