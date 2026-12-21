# 相机和 IMU

[整图入口](SYSTEM_EXT_B_USAGE.md)自动编译这两组组件。单独排查时按实际问题选择目标，每轮使用新名称。

```powershell
.\vrx.ps1 list -Search 相机
.\vrx.ps1 plan -Target camera-from-persist
.\vrx.ps1 build -Target camera-from-persist -RunName camera-a
.\vrx.ps1 build -Target camera-profile,camera-init-rc,system-ext-vintf -RunName config-a
.\vrx.ps1 build -Target imu-library,imu-service,imu-rc -RunName imu-a
```

## 相机

| 目标 | 用途 |
| --- | --- |
| [camera-from-persist](../src/system_ext/camera_backend/build_camera_factory_pair.py) | 从锁定的本机 persist 生成授权校准，编译后端库和相机服务 |
| `camera-profile` | 生成通道和方向配置 |
| `camera-init-rc` | 生成相机启动声明 |
| `system-ext-vintf` | 生成框架 VINTF 接口清单 |
| `camera-catalog` | 从 Quest Pro v74 原厂 ODM 独立导出世界追踪配置，供排查使用。正式服务编译时直接从原厂输入生成 |
| `camera-core`、`camera-backend-independent` | 诊断独立编译单元，不能代替完成链接的服务和后端 |

相机后端与服务从锁定源码和本机工厂输入编译。服务回执记录本次链接的后端、服务源码、目录和源码锁。装配时核对 ARM64 ELF、私有目录权限和本次回执，最终从镜像读取两个成员逐一核对。

### Quest 裸手追踪

VRX 的两对灰度相机交替使用自动曝光和手柄灯环短曝光。Quest Pro v74 的 `selfTrackedControllerTracking` 和 `handTracking` 使用相同的物理时序，区别在于是否使用手部图像。构建时先核对两者的相机编号、帧标签、用途和曝光槽。在 VRX 的固定时序上，手控关闭时允许等级 0，开启时允许等级 1 到 4。手部和头部都使用自动曝光槽 0、2，灯环短曝光保留给联想手柄。不声明需要额外曝光槽的等级 5。裸手识别、指向、捏合与输入切换由 Quest 服务处理，骁龙演示环境不参与构建。

原先只声明了 1 到 4，v74 在收到 `hands:0` 时剔除了唯一的模式，日志出现 `<invalid>` 和 `score=-2147483648`。[选择器测试](../src/system_recovery/camera_catalog/test_hand_fidelity.py)运行原厂 ARM64 的模式筛选与评分指令，模拟容器查询和运行库调用。测试覆盖两种启动请求和普通手控请求。编译 `camera-from-persist` 后可用项目 Python 运行 `src/system_recovery/camera_catalog/verify_camera_catalog.py --run-id camera-a`，从本次服务核对内嵌配置。

本工程使用 Quest Pro v74 的原生手动切换。由用户在「设置 → 手势追踪和控制器」中按原厂流程启用手势追踪，关闭「自动切换控制器和手势」。在「快速设置」中点击「手势追踪」即可切换。保留原厂偏好、授权和首次使用引导，不在适配层改写设置，不根据手柄静置、失追或断连主动发出切换请求。

原厂 SettingsPanelApp 的 `QuickSettingsViewModel.getHandsButtonVisible` 检查手势追踪授权、账号条件和自动切换设置。`QuickSettingsButtonUtil` 处理点击。从关闭状态手动启用时会先翻转 `manual_hand_tracking_request_signal`，再切换 `hand_tracking_enabled`。切回控制器时不要求再次翻转请求信号。两条路径均由 Quest 自己执行。

实测时先保持控制器模式，坐稳放下仍连接的手柄，确认未自动切换。拿起手柄在快速设置手动进入手控，让双手进入视野。分别指向面板，捏合一次并松开，移出画面再移回。在快速设置切回控制器，确认单手柄可用，检查摘戴后设置是否保留。

获得设备授权后，`tools/capture_vrx_compat.py --serial <USB序列号> --hands --seconds 60` 查询原厂引导入口，读取现有日志和快照，不启动应用、不改手控开关或日志属性。`tools/audit_tracking_sessions.py <device.log> <tracking.jsonl>` 的 `bare_hands` 单独列出各阶段。日志缺失时保留未确认状态。

| 证据 | 可以确认的范围 |
| --- | --- |
| `guidebook_at_start` | 查询当前用户能否解析 `com.oculus.guidebook.DirectTouchNuxService`。原厂预置的 Guidebook 版本 1 没有这个服务，需核对已安装的更新版。已授权设备不因该查询失败而判为手控不可用 |
| `manual_request`、`preference_change` | 原厂运行时记录手动请求、授权或设置变化。通知组件里显示的开关状态仅作旁证 |
| `mux_selection`、`invalid_mux` | 调度请求等级和模式选择。等级 0 表示该次请求关闭手控 |
| `stream_start`、`frame_return` | 独立手部流已启动、消费者归还了帧组。共用头部流时可能没有独立手部记录 |
| `snapshots` | 单独读取手部引擎的状态、模型初始化、取帧和处理帧率、有效姿态计数。头部引擎运行或控制器位姿有效不能代替这些数据 |
| `runtime_enabled`、`hand_status` | 运行时报告开启、跟踪、遮挡或曝光异常。服务连接成功不能证明识别出双手 |
| `hands_selected`、`controllers_selected` | 系统输入方式切换。捏合是否触发一次、松开是否停止需观察实际面板 |

### 追踪和透视故障回归

- 定位流在两组相机读帧之后还需完成配对、选槽和 FMQ 提交。`iot first commit` 说明这次启动首次提交成功。原生读帧正常但始终没有提交时，回收线程只在没有未归还帧、队列可写且连续观测满三秒后重开定位流。和原生读帧错误共用两次额度。其他用途的帧无法代替定位帧。
- `sys.vrx.iot_stall` 仅由相机报告，包含故障开始和最近一次确认的单调时钟毫秒数。确认超过 2.5 秒失效。监测线程同时观察到佩戴、Running、有效旋转、IMU 推进和无定位帧，持续至少十秒时记录 `tracking fault cause=iot_first_frame_missing`。该报告没有服务控制权限。

- 每个已准备的 FMQ 保持独立的回收线程，采集停止时保留已发布的租约。跨客户的相机启停与故障重开在进程内串行执行，不串行化正常读帧。仅把双目追踪相机原生读取阶段的 `-EINVAL` 归入可恢复 I/O 错误，日志保留 `native tracking stage`、原始码和分类码。配置错误、回调参数错误和归还队列故障不走此路径。
- 有可写槽且连续返回 `-EAGAIN` 时，首帧等待上限 3 秒，运行中为 450 毫秒。客户端占满帧池时暂停计时。最多连续重开两次，提交和归还分别满 90 包才恢复额度。重开后仍须确认实际出图和头姿进度。
- 彩色帧归还给 SDK 失败时，丢弃该帧并重建彩色采集和 EGL 缓存。保留 FMQ 包序号与消费者仍持有的图像。连续两次重开仍失败则停止重试。重开后只有实际发布满一秒目标帧数才恢复计数。双眼 GPU 绘制共用一次同步，第二眼失败仍需等待第一眼完成。RGB 停机使用共享锁，追踪相机拆除仍须独占。此并发改动需重点验证联想 SDK 长时间读帧和摘戴时的稳定性。
- 运行 `.\vrx.ps1 test` 做 ARM64 故障注入。设备回归需覆盖首次佩戴、摘戴休眠再唤醒、反复开关透视。检查 `VrxMetaCameraSource`、`VrxMetaCameraStream`、`VrxMetaColorStream`、`MRSS` 和 TrackingService。区分 Standby 与 Running 时的降级。用 [会话分析工具](../tools/audit_tracking_sessions.py) 关联 epoch 日志和每行包含 `h`（头显状态文本）、`events`（TrackingService 消息列表）的 JSONL。仅报告时序和计数。
- 机身键测试应确认 gpio-keys 使用专用布局，扫描码 249 按下一次只切换一次透视，松开无额外动作，音量键功能正常。选键依据是联想 S1154 的 SEE_THROUGH 扫描码和 Quest 3 v74 的 MR 键 TV_INPUT。Guardian 接收请求及双目显示均需实测。

生成的私有文件保存在 `out/camera/aaquest_camera_<运行名>/`。源码、工具、校准和目录权限均需核对。授权或路径校验失败时检查本机文件与 ACL，不能从其他目录复制生成头文件或旧产物替代。

<a id="imu"></a>
## IMU

- `imu-library` 先从接口生成 AIDL，再编译七个 C++ 单元，包括 `vrx_meta_camera_calibration.cpp`。核对 ARM64 共享库格式、源码锁及 `imu-service` 本次实际链接的库。
- `imu-service` 构建服务，`imu-rc` 生成启动声明。IMU profile 由 `system-ext-native` 从本机原厂资料生成。
- 对照[传感器回归](../src/system_recovery/README.md)排查时序、坐标与曝光。组件比对不覆盖佩戴时的跟踪或透视。
