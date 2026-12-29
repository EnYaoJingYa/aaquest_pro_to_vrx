# 08　运行控制图

[系统总图](README.md)　·　[手柄数据流](03-controllers.md)　·　[故障证据与验收范围](07-review.md)

Quest 负责头显和手柄的空间追踪、Guardian 和显示合成。适配层提供 VRX 硬件数据与工厂标定。下图中的“有效”必须由运行时观测确认。

```mermaid
flowchart TD
    mount["佩戴事件"] --> tracker["Quest TrackingService"]
    tracker -->|请求帧用途| mux["相机 HAL 与模式选择"]
    qvr["VRX 定位相机"] --> mux
    mux -->|常规曝光| head["头显视觉惯性融合"]
    imu["头显 IMU"] --> head
    mux -->|短曝光| opt["Quest 手柄光学观测"]
    radio["VRX Nordic HAL"] --> ctrl["手柄 Provider"]
    ctrl -->|按键和无线状态| cms["Quest CMS"]
    ctrl -->|手柄 IMU 与灯环几何| opt
    head --> track{"Quest 是否输出新鲜的空间位姿"}
    opt --> track
    track -->|是| app["大厅、握持、射线与边界"]
    track -->|否| log["记录未定位或过期"]
    cms --> app
    mux -->|队列已满| waitSlot["等待客户端归还"]
    mux -->|采集错误| diag["相机有限重开与诊断"]
    head --> display["Quest 预测与显示合成"]
    panel["VRX 屏幕同步事件"] --> display
```

## 权限与故障边界

- 手柄服务只提供传感器数据，不能通过跟踪注入接口替 Quest 写位姿，也不负责重启追踪服务。无线连接和空间置信度分开记录。
- 相机故障按采集会话处理。客户端仍持有的缓冲区不得覆盖。首次没有提交时的诊断属性只由相机服务发布。
- 配对应用只持有管理面板和通知。退出应用不应终止传感器流。手柄没有定位时，设备侧不会重置地面、切换透视或清空房间数据。
- `system-b` 默认 `open-dev` ADB 策略只开放 USB 开发调试：`ro.build.type=userdebug`、`ro.debuggable=1`、`ro.adb.secure=0`、`service.adb.root=1`，并由 SELinux 增加标准 `adbd → su` 切换；`ro.secure=1` 和其余 SELinux 策略保持原约束。该策略不默认开启网络 ADB，不改变上图的空间追踪与显示数据流。`secure` 模式保留固定 `/adb_keys` 主机认证。
