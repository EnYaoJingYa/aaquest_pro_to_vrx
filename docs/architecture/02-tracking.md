# 02　相机、IMU 与 6DoF

[系统总图](README.md)　·　[手柄坐标](03-controllers.md)　·　[透视与边界](05-guardian.md)

双目追踪和惯性数据共同进入 Quest 追踪服务。彩色透视有自己的采集与归还路径。它们共享设备资源，不能用“透视能显示”来推断头部定位正常。实线表示运行数据，虚线表示构建时生成的校准输入。

```mermaid
flowchart TB
    cal["VRX persist · 工厂标定"]:::vrx
    cfg["生成相机头文件与传感器配置"]:::file
    imu["陀螺仪与加速度计"]:::vrx
    gray["QVR · 双目追踪帧"]:::vrx
    rgb["QXR · 彩色帧"]:::vrx
    direct["AndroidDirectImuSource"]:::bridge
    imuSvc["vrx-meta-imu-service"]:::bridge
    stereo["MetaStereoCapture"]:::bridge
    color["ColorStreamEndpoint"]:::bridge
    cam["vrx-meta-camera-service"]:::bridge
    track["TrackingService"]:::quest
    mrs["MRSystemService"]:::quest
    head["头姿、定位与追踪级别"]:::quest
    cal -.-> cfg
    cfg -.-> imuSvc
    cfg -.-> cam
    imu --> direct --> imuSvc
    gray --> stereo --> cam
    rgb --> color --> cam
    imuSvc -->|IImu · 惯性样本| track
    cam -->|双目图像与曝光元数据| track
    cam -->|灰度与彩色流| mrs
    track --> head
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

上图把接口和数据放在一起表示。`ICameraProvider/default` 负责发现和配置，客户端从各自的流端点取帧。FMQ 是生产者与消费者之间的快速消息队列，不能把一次成功注册等同于图像已经连续送达。

## 一帧的所有权

```mermaid
sequenceDiagram
    participant Q as QVR 原生环
    participant R as 采集线程
    participant P as 帧池和 FMQ
    participant C as Quest 客户端
    C->>P: 准备队列并启动
    loop 运行期间
        R->>P: 检查是否有可写槽
        alt 客户端仍持有全部缓冲区
            R->>R: 等待归还，不占用新的原生帧
        else 可以采集
            R->>Q: 取得最新双目帧
            Q-->>R: 图像、曝光与时间戳
            R->>P: 写入帧池并尝试发布
            R->>Q: 结束本次原生帧租约
            opt 已成功发布
                P-->>C: 队列通知可用帧
                C-->>P: 消费结束后归还
            end
        end
    end
    C->>P: 停止采集
    Note over P,C: 已发出的租约保留到归还，回收线程继续工作
```

原生帧和已交付给 Quest 的帧池槽位有两套所有权。图中消费者处理可以与原生释放并发。停采集时只能清理仍由生产者持有的未配对帧。

| 交接点 | 工程实现 | 关键约束 |
| --- | --- | --- |
| 工厂标定 | [生成配方](../../src/system_ext/camera_backend/build_camera_factory_pair.py) · [IMU 配置](../../src/system_ext/native_services/imu_profile.py) | 从本机 persist 读取 `device_calibration.xml` 和 `xr_device_config.json`。室内地图、运行时定位和工厂外参分开管理。 |
| 惯性输入 | [直连采样](../../src/system_recovery/imu_library/source/vrx_android_direct_imu.cpp) · [传感器流](../../src/system_recovery/imu_library/source/vrx_meta_imu.cpp) · [注册服务](../../src/system_recovery/imu_service/vrx_meta_imu_service.cpp) | 读取真实传感器样本，检查连续性、编码与写队列。`ResumeDirect` 负责异常恢复。 |
| 双目输入 | [原生读帧](../../src/system_ext/camera_backend/sources/vrx_qvr_camera.cpp) · [采集循环](../../src/system_ext/camera_backend/sources/vrx_meta_camera_stream.cpp) · [回收与重开](../../src/system_ext/camera_backend/sources/vrx_meta_camera_fmq_source.cpp) | 区分原生读失败、消费者背压和归还队列故障。保留出错阶段和原始错误码。 |
| 彩色透视 | [彩色源](../../src/system_ext/camera_backend/sources/vrx_qxr_color.cpp) · [彩色端点](../../src/system_ext/camera_backend/sources/vrx_meta_color_endpoint.cpp) · [图像转换](../../src/system_ext/camera_backend/sources/vrx_gpu_yuv_copy.cpp) | 核对双眼配对、GPU 完成与原生归还。彩色流的恢复计数独立。 |
| Quest 接口 | [相机服务](../../src/system_ext/camera_service/vrx_meta_camera_service.cpp) · [Provider](../../src/system_ext/camera_backend/sources/vrx_meta_camera_provider.cpp) · [追踪适配](../../src/system_ext/tracking/build_system_ext_tracking.py) | 按用途提供流和标定，保留 Quest 外向追踪路径，适配 VRX 缺少内向摄像头的条件。 |

## 四路采集的共同时间基准

S1154 的 `trinity.txt` 对两组 OV7251 使用曝光中点同步。配对后分别用各镜头的 SOF、标定偏移及半曝光时长计算单调时钟下的采集时刻。Quest Pro v74 的 `libtrackingengines.so` 在 0x12f9844 至 0x12f9870 对 100000 ns 及以上的差值记录失败。四路校正后跨度达到此值时归还整组并计数，禁止复制其他镜头的时间。双目透视单独沿用 20 微秒的限制。比较健康报告时还要检查丢帧率、提交速率及 `tracking center skew_ns`，防止仅因丢弃样本而误判同步恢复。

## 追踪故障的判别顺序

1. 先看引擎处于 `Running` 还是 `Standby`。只在同一次运行区间比较连续的 `Dump Timestamp`、头姿 `Time`、相机 `Total Frame Count` 和 IMU `Total Sample Count`。
2. S1154 查询当前帧号得到 `-5` 且帧号为 `-1` 时，读取线程还没有借出图像，等待下一次轮询。设备状态、取帧和归还阶段的错误仍独立处理。双目原生读取特定阶段的 `-22` 转为可恢复的 I/O 错误。有可写槽且持续返回 `-EAGAIN` 时，首帧窗口为 3 秒，已出帧窗口为 450 毫秒。连续重开上限为两次，提交和归还各满 90 包才恢复额度。重开返回成功后仍要检查数据推进。彩色流连续三秒返回 `-EAGAIN` 且缓冲池未满时，复用归还失败时的两次重开额度。池满、成功发布或其他返回码会打断计时。
3. `Valid: Yes` 只描述那条记录。若头姿时间冻结，继续区分相机、IMU、队列以及追踪消费端。历史一次三路停读后 718 ms 发生缺图降级。新一轮出现头姿冻结和相机时间戳异常，尚无证据表明两次故障同源。

[相机使用说明](../SYSTEM_EXT_B_CAMERA_USAGE.md)　·　[恢复测试](../../tests/test_camera_recovery.py)　·　[会话分析](../../tools/audit_tracking_sessions.py)

## 运行控制

[头姿进度监测](../../src/system_ext/controller/gateway_state/source/vrx_controller_heads.cpp)在控制器服务的独立线程中运行，位姿路径只读取一个原子标志。它只提取追踪状态、时间和计数，不保存原始转储。主机侧 `capture_vrx_compat.py` 使用 `dumpsys --pid TrackingService` 在采样前后确认进程一致，USB 中断时标注缺口并在同一启动内重新订阅日志。控制流程见[运行控制图](08-runtime.md)。IMU 两个通道独立判断停更，达到 250 毫秒时检查佩戴和订阅状态。相机帧池满时等待客户端归还。

IMU 的两个直连缓冲区各为 16 KiB，每路容纳 157 条真实样本。环形缓冲被写满并覆盖未读样本时，重新检查佩戴状态和两路原生采样率，清空旧的插值历史，不重复使用被覆盖的样本。停止订阅时先在锁内停写该客户端，最后一个订阅退出后等待采集线程结束。已完成的停止请求返回成功，之前的采集或队列错误单独记录为 `stop complete prior_error=`。无效客户端和启动失败仍返回错误。
