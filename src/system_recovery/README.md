# 传感器与空间桥离线回归

整图使用[正式装配配方](../../docs/SYSTEM_EXT_B_USAGE.md)。本页用于定位单项算法、链接和接口问题。脚本路径相对工程根目录，使用项目内 Python 执行。涉及主机 C++ 的测试另需已锁定的 MSVC 与 Windows SDK。

## 相机与 IMU

| 脚本 | 参数或测试范围 |
| --- | --- |
| [世界追踪目录](camera_catalog/generate_camera_catalog.py) | `--run-id catalog-01`，从 Quest Pro 原厂 ODM 的 `configv2.json` 导出[手控与头部追踪配置](../../docs/SYSTEM_EXT_B_CAMERA_USAGE.md)，正式构建无需预先导出 |
| [双目曝光编码](camera_exposure/build_camera_exposure.py) | `--run-id exposure-01`，加 `--sdk-root` 可运行主机测试 |
| [曝光流水线](camera_exposure_pipeline_test/run_camera_exposure_test.py) | `--run-id pipeline-01 --sdk-root <主机工具目录>`，检查解码、数值边界与编码 |
| [双彩色时钟](color_timing/build_camera_color_clock.py) | `--run-id timing-01`，用调用方提供的时钟样本、快门元数据与修正量验证 |
| [IMU 数据包](imu_packet/build_imu_packet.py) | `--run-name packet-01`，完成两次编译和合成测试后保存 5,952 字节的 ELF 与回执。另有 [入口测试](imu_packet/test_build_imu_packet.py) |
| [旋转](imu_rotation_test/run_imu_rotation_test.py) | `--run-id rotation-01 --sdk-root <主机工具目录>`，验证旋转矩阵与向量运算 |
| [启动声明](imu_service_rc/generate_imu_service_rc.py) | `--run-id imu-rc-01`，生成单个 RC 文件 |
| [启动采样率](imu_startup_rate/test_imu_startup_rate.py) | 检查 `StartupRate::ReadyWith` 的合成输入，不需要传感器 |
| [原厂链接文件](imu_stock_link_inputs/verify_imu_link_inputs.py) | 从 SYSTEM 核对 libfmq、libbinder_ndk、liblog，从 SYSTEM_EXT 核对传感器 1.0 库。只向标准输出写 JSON |

[IMU 库、服务和启动声明](../../docs/SYSTEM_EXT_B_CAMERA_USAGE.md#imu)可单独构建。普通 HAL 的 [VINTF 候选](vintf_framework_ordinary_hals/README.md)另有独立的 [checkvintf 材料检查](vintf_framework_ordinary_hals/CHECKVINTF_READINESS.md)。

## 空间桥与原厂界面

```powershell
.\vrx.ps1 build -Target space-bridge-local -RunName bridge-a
$py = '.\toolchain\local\python310\python.exe'
& $py -B -s src/system_recovery/build_stock_ui_subset.py build --run-name system-ext-stock-ui-new
& $py -B -s src/system_recovery/build_stock_ui_subset.py verify --run-name system-ext-stock-ui-new
```

- [空间桥](build_local_space_bridge.py)使用本地 AOSP 头、NDK、API 32 CRT 和原厂 libc++ 链接库。另可使用 [Windows 合成测试](../system/README.md)和[空间接口测试](run_space_contract_test.ps1)验证坐标变换。
- [原厂界面子集](build_stock_ui_subset.py)从锁定的 Quest Pro SYSTEM_EXT 提取三份允许的 APK 并生成 USTAR 供验证。`build` 和 `verify` 使用同一名称。这个归档不能用于刷写。
