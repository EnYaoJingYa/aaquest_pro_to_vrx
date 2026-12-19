# 适配源码导航

用 [主工程命令](../README.md)构建五张镜像。下表用于排查单个组件。脚本从工程根目录启动，输出使用新的运行名。各组件的源文件、锁和测试仍在原目录。

## 联想手柄

| 入口 | 验证内容 |
| --- | --- |
| [位姿编解码](controller_pose_core/build_controller_pose_codec.py) | 版本 5 的 184 字节网关数据、152 字节身体位姿、手别、epoch、时效边界、四元数和异常输入 |
| [输入检查](controller_input_functional/check_controller_input.py) | 46 项主机断言，覆盖左右手映射、扳机和握把、迟到释放、回绕、断线重连及旧记录丢弃 |
| [网关核心](controller_gateway_core/build_controller_gateway_core.py) | API 32 AArch64 测试库，核对对齐、预测、时钟、按键、触觉数据以及导出符号和链接依赖 |
| [通道检查](controller_channel_core/verify_controller_channel.py) | 网关的纯 Java 部分，在主机上用合成输入检查。Android 共享内存、IPC 和服务不在测试范围内 |
| [运行时 APK](../docs/POSE_GATEWAY.md) | 从 Java 和 C++ 源码构建 PoseGateway，使用本机签名，装配时核对同轮回执 |

```powershell
$py = '.\toolchain\local\python310\python.exe'
$jdk = (Resolve-Path '.\toolchain\local\android-sdk\jdk17tmp\jdk-17.0.20.1+1\bin').Path
& $py -I -B src/controller_pose_core/build_controller_pose_codec.py --android-only --run-name codec-01
& $py -I -B src/controller_gateway_core/build_controller_gateway_core.py --run-name gateway-01
& $py -I -B src/controller_channel_core/event_cursor/verify_event_cursor.py --jdk-bin $jdk
& $py -I -B src/controller_channel_core/pose_tally/verify_pose_tally.py --jdk-bin $jdk
& $py -I -B src/controller_channel_core/pose_vector/verify_pose_vector.py --jdk-bin $jdk
```

三项 Java 检查分别覆盖事件游标、姿态新鲜度和 20 个浮点数的位姿变换。每项独立编译两次，每轮分别执行 13、12、14 项断言。测试外壳不能放进 APK。位姿向量的原始片段来自 `LenovoControllerPrediction.java` 第 89–173 行，行号用于 class 核对。

`--android-only` 只生成 Android 目标文件。要运行位姿和按键的主机测试，分别给 `build_controller_pose_codec.py` 和 `check_controller_input.py` 传入 `--sdk-root <主机工具目录> --run-name <新名称>`，位姿脚本去掉 `--android-only`。主机测试需要 Clang 19.1.5、MSVC 14.44.35207、Windows SDK 10.0.22621.0。设备配对、真实位姿、按键消费和震动见[实机验收](../docs/FUNCTIONAL_ACCEPTANCE.md)。

## ODM 与系统组件

| 模块 | 作用及核验入口 |
| --- | --- |
| [时钟](odm/clocks/build_clocks.py) | 读取驱动频率表并返回对应模式。配方从原厂分区和固定 VNDK 链接输入编译 HIDL 服务，不调节温控 |
| [会话诊断](odm/controller_session/build_controller_session.py) | 构建 QVR 控制器会话程序。目标 ELF 为 593,008 字节，原厂 QVR 库在设备运行时使用 |
| [QVR 追踪和相机](odm/qvr_pose_probe/build_qvr_pose_probe.py) | 使用工程内 OpenXR 头和 persist 校准构建头部追踪、相机和坐标桥，目标 ELF 为 682,432 字节 |
| [SSC 温度服务](odm/ssc_imu_temperature/build_ssc_imu_temperature.py) | 与 IMU 共用 AIDL V1，需以 `-ffile-prefix-map` 还原 ELF 中的历史路径字符串 |
| [SYSTEM_EXT](system_ext/README.md) | 相机、MR、VINTF 和 IMU 的正式构建与局部验证 |
| [空间桥及恢复实验](system_recovery/README.md) | 原厂 UI 子集、空间换代、传感器算法和主机回归 |
| [显示检查](system_vendor_rebuild/build_display_check.py) | 单独生成显示诊断 ELF，不写入系统分区 |

通过 `.\vrx.ps1 scripts -Search controller` 查看所有手柄脚本。整图验收以 [B 槽核验记录](../docs/B_SLOT_VERIFICATION_STATUS.md)为准。
