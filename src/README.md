# 适配源码导航

用 [主工程命令](../README.md)构建五张镜像。下表用于排查单个组件。脚本从工程根目录启动，输出使用新的运行名。各组件的源文件、锁和测试仍在原目录。

## 联想手柄

[控制器服务](system_ext/build_controller_scaffold.py)连接 Quest 原生手柄接口和 Nordic 驱动。[配对应用](../docs/POSE_GATEWAY.md)独立构建。见[手柄数据流和验证顺序](../docs/architecture/03-controllers.md)。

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
