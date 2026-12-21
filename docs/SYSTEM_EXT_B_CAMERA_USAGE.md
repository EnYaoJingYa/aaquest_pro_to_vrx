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
| `camera-catalog` | 从 Quest 原厂 ODM 的相机配置生成 751 字节的世界追踪目录 |
| `camera-core`、`camera-backend-independent` | 诊断独立编译单元，不能代替完成链接的服务和后端 |

相机后端与服务从锁定源码和本机工厂输入编译。服务回执记录本次链接的后端、服务源码、目录和源码锁。装配时核对 ARM64 ELF、私有目录权限和本次回执，最终从镜像读取两个成员逐一核对。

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
