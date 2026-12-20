# 06　启动、佩戴与恢复

[系统总图](README.md)　·　[构建与分区](01-build.md)　·　[相机和 IMU](02-tracking.md)

同一个 `sys.boot_completed=1` 会触发多个独立动作。下图列出启动条件与主要消费者。实线表示启动或条件输入，虚线仅表示数据依赖，不规定这些进程之间的调度先后。

```mermaid
flowchart TB
    init["Android init · boot"]:::file
    exitAnim["启动动画结束"]:::file
    boot["系统启动完成"]:::file
    wear["sys.hmt.mounted = 1"]:::file
    verify["ODM · 双目验证进程"]:::bridge
    gate{"启动完成且验证已停止"}:::file
    camera["相机 Provider"]:::bridge
    temp["ODM · SSC 温度服务"]:::bridge
    imu["IMU 服务"]:::bridge
    mr["重启 MRSystemService"]:::quest
    tracker["启动 trackingservice"]:::quest
    apk["网关开机接收器"]:::bridge
    init --> imu
    exitAnim --> temp
    temp -.->|温度输入| imu
    boot --> verify
    boot --> gate
    verify -->|stopped| gate
    gate --> camera
    boot --> mr
    boot --> apk
    monitor["控制器服务中的追踪监测"]:::bridge
    budget["本次启动一次额度"]:::file
    init --> budget
    wear --> monitor
    tracker -.->|源时间与消费计数| monitor
    monitor -->|持续冻结且交付恢复| budget
    budget -->|仅重启追踪服务| tracker
    wear --> tracker
    imu -.-> tracker
    camera -.-> tracker
    camera -.-> mr
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef patch fill:#F1E8FF,stroke:#8455BA,color:#492373
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

## 谁在等待谁

| 条件与服务 | 生效规则 | 来源 |
| --- | --- | --- |
| `boot` 与 `service.bootanim.exit=1` | 先启动 `vrx-meta-imu-service`。启动动画退出时请求启动温度服务，两者是独立进程。 | [IMU 启动模板](../../src/system_recovery/imu_service_rc/vrx-meta-imu-service.rc.in) |
| `sys.boot_completed=1` | ODM 启动 `vrx-qvr-camera-verify`，一次性执行，超时设置 12 秒。相机服务声明为 `disabled`，通过启动完成与验证进程 `stopped` 的组合条件触发。该条件没有检查退出码。 | [ODM 中的最终 RC](../../recipes/images/odm_b/build_odm_b.py) · [相机 RC](../../src/system_ext/camera_init_rc/generate_camera_init_rc.py) |
| 系统启动完成与开机广播 | MR 配置在启动完成后请求重启 `mrsystemservice`。Android 侧手柄网关另由 `BOOT_COMPLETED` 广播触发。 | [服务配置](../../src/system_ext/config/build_system_ext_config.py) · [网关声明](../../src/system_ext/pose_gateway/AndroidManifest.xml) |
| `sys.hmt.mounted=1` | 触发启动 `trackingservice`。短暂摘下时允许存活进程自行释放流。只有进程处于 `restarting` 且未佩戴时，规则才停止重启。 | [追踪启动规则](../../src/system_ext/config/build_system_ext_config.py) |
| 控制器两端 | `vrx-controller-scaffold` 随 `hal` 类启动，`vrx-controller-head-helper` 属于 `late_start`。网关连接、设备枚举、头姿可读各有自己的就绪时间。 | [控制器启动项](../../src/system_ext/config/vrx_controller_unavailable.rc) · [ODM 配方](../../recipes/images/odm_b/build_odm_b.py) |

[其他原生服务](../../src/system_ext/native_services/build_system_ext_native.py)还提供电源状态、IAD 等接口。[策略和系统配置](../../src/system_ext/config/build_system_ext_config.py)设置启动项与运行目录。`vrx-qxr-camera-check` 和 `vrx-controller-session` 都带有独立的调试启动条件，不能因为文件存在就认为每次启动都会运行它们。

## 每次唤醒分四步看

1. **启动身份**　确认槽位与本次启动标识，核对已挂载 XR APEX 内的运行库和相机后端。
2. **进程状态**　区分尚未佩戴、启动中、已运行和反复重启。服务进程存活只说明这一层就绪。
3. **数据流**　同一运行区间做连续采样。分开检查双目帧、惯性样本、头姿时间和手柄测量时间。跨休眠、重启或服务重建时重新建立比较起点。
4. **消费结果**　核对定位、手柄注入、透视切换请求、首帧与显示提交。用户实际看到的姿态、重影与边界仍需单独验收。

开机时原有 MR 初始化独立于[运行期恢复](08-runtime.md)。恢复不重启 MR 服务或设备。
