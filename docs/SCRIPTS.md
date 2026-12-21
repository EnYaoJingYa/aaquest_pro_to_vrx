# 按用途查脚本

在[工程根目录](../README.md)打开 PowerShell 7。常用操作都经由 `.\vrx.ps1`，下方列出 `tools/` 中每个工具的用途。

| 要做什么 | 命令 |
| --- | --- |
| 找目标名 | `.\vrx.ps1 list -Search 相机` |
| 查某个文件的路径和用法 | `.\vrx.ps1 scripts -Search build_pose_gateway.py` |
| 查某个模块的测试文件 | `.\vrx.ps1 scripts -Search test_build_system` |
| 只看构建顺序 | `.\vrx.ps1 plan -Target system-b,system-ext-b` |
| 检查工具和资料 | `.\vrx.ps1 check`，迁移后加 `-Full` |
| 做默认回归 | `.\vrx.ps1 test` |
| 查看默认导出及依赖 | `.\vrx.ps1 plan` |
| 只导出有变化的镜像，使用电脑编译 ART | `.\vrx.ps1 build -ArtBackend windows` |
| 用 USB Quest Pro 编译 ART，同时导出原厂配套分区 | `.\vrx.ps1 build -ArtBackend quest -IncludeStock` |
| 单独生成镜像 | `.\vrx.ps1 build -Image system_ext.img` |
| 只编译手柄网关 | `.\vrx.ps1 build -Target pose-gateway -RunName gateway-a` |
| 核验两次独立的 PRODUCT 构建 | `.\vrx.ps1 verify -Target product-b -RunName prod-a -SecondRunName prod-b` |

`list`、`scripts` 和 `plan` 可加 `-Json`。例如查看某个分区涉及的全部脚本和执行顺序，或只列测试脚本。

```powershell
.\vrx.ps1 plan -Target system-ext-b -Json | ConvertFrom-Json | Format-Table lane,script
.\vrx.ps1 scripts -Search test_ -Json | ConvertFrom-Json | Select-Object -ExpandProperty script
```

`scripts` 扫描入口、`tools/`、`src/`、`recipes/` 和 `tests/`，不会扫描原厂包、私有文件、编译输出或工具链。可用 `-Search` 搜索路径片段、目标名和用途。以下为直接执行 Python 工具的例子。测试行显示的 `-m unittest ...` 要接在 `& $py -I -B` 后面。

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B tools/build_sources.py --plan --lanes system-b
& $py -I -B -m unittest discover -s recipes/images/system_base -p test_build_system_base.py
```

## 文件命名

工程内的脚本统一使用小写英文和下划线。文件名在全工程唯一，直接看名称就能判断要处理的对象。`vrx.ps1` 是统一入口。命令行目标用连字符，例如 `system-ext-b`，脚本文件则用 `build_system_ext_b.py`。

| 用途 | 命名方式 | 示例 |
| --- | --- | --- |
| 编译或装配 | `build_<对象>` | [build_imu_library.py](../src/system_recovery/imu_library/build_imu_library.py)、[build_imu_service.py](../src/system_recovery/imu_service/build_imu_service.py) |
| 生成配置 | `generate_<对象>` | [generate_camera_init_rc.py](../src/system_ext/camera_init_rc/generate_camera_init_rc.py) |
| 检查条件或核对结果 | `check_<对象>`、`verify_<对象>` | [check_camera_link.py](../tests/camera_core_link/check_camera_link.py)、[verify_factory_inputs.py](../tools/verify_factory_inputs.py) |
| 离线实验和回归 | `run_<对象>_test` | [run_camera_behavior_test.py](../tests/camera_core_behavior/run_camera_behavior_test.py)、[run_controller_callback_test.ps1](../tests/xr_controller_callbacks/run_controller_callback_test.ps1) |
| 单元测试 | `test_<模块或行为>` | [test_build_pose_gateway.py](../src/system_ext/pose_gateway/test_build_pose_gateway.py) |
| 供其他模块导入 | 直接描述内容 | [art_inputs.py](../recipes/images/system_art/art_inputs.py)、[imu_profile.py](../src/system_ext/native_services/imu_profile.py) |

准备、提取、审计和比较工具分别以 `stage_`、`extract_`、`audit_`、`compare_` 等动作开头。

## 目录命名

源码、配方和测试目录统一用小写英文和下划线表示功能，不加开发版本、构建批次或日期。SYSTEM_EXT 按最终清单直接装配。原厂型号、固件版本、Android 安装路径和回读身份仍按原件登记。

| 要查的内容 | 工程目录 |
| --- | --- |
| IMU 库、服务和启动声明 | [imu_library](../src/system_recovery/imu_library/) · [imu_service](../src/system_recovery/imu_service/) · [imu_service_rc](../src/system_recovery/imu_service_rc/) |
| 位姿网关和手柄 | [pose_gateway](../src/system_ext/pose_gateway/) · [controller](../src/system_ext/controller/) |
| 相机后端和相机服务 | [camera_backend](../src/system_ext/camera_backend/) · [camera_service](../src/system_ext/camera_service/) |
| 验证工具和组件测试 | [package_validation](../tests/package_validation/) · [stock_partitions](../tests/stock_partitions/) · [offline_components](../tests/offline_components/) |

## 日常构建和验收

| 脚本 | 用途 | 参数或使用方式 |
| --- | --- | --- |
| [build_sources.py](../tools/build_sources.py) | 按依赖编译源码和装配镜像 | `--list 或 --plan --lanes system-b` |
| [compare_adb_builds.py](../tools/compare_adb_builds.py) | 只读比较 S1188 与候选 SYSTEM 的构建属性和 ADB 组件 | `--system out/firmware/quest01/system.img` |
| [build_firmware.py](../tools/build_firmware.py) | 组装 super、筛选变更和导出单张镜像 | `由 vrx.ps1 build 调用` |
| [capture_vrx_compat.py](../tools/capture_vrx_compat.py) | 指定 USB 混合版，默认临时开启诊断后恢复。只读模式二选一，`--hands` 采集裸手日志，`--controller-input` 采集手柄扳机和侧握行程 | `--serial USB序列号 --seconds 30 [--hands 或 --controller-input]` |
| [replay_index.py](../tools/controller_probe/replay_index.py) | 从 ODM 成图回放左右手食指关节，核对前扳机行程与原厂姿势 | `out/odm_b/source-运行名/odm.img` |
| [replay_acquisition.py](../tools/controller_probe/replay_acquisition.py) | 用原厂 VRX 手柄采样离线回放 ARM64 初始化和重新定位 | `probe-01.log [probe-02.log]` |
| [audit_timewarp.py](../tools/audit_timewarp.py) | 按线程与 GPU 同步信号配对，统计合成阶段耗时并关联显示事件 | `gfx.trace [--epoch-log logcat.txt]` |
| [audit_tracking_sessions.py](../tools/audit_tracking_sessions.py) | 分析 Quest 手动切换、裸手引擎状态、手柄行程、相机会话、头显降级、房间重定位和地面回退 | `epoch日志 跟踪快照.jsonl` |
| [build_controller_probe.py](../tools/controller_probe/build_controller_probe.py) | 编译原厂手柄只读采样 APK，仅供独立诊断 | `无参数，仅构建` |
| [analyze_controller_motion.py](../tools/controller_probe/analyze_controller_motion.py) | 分左右手比较机身轴和世界轴角速度误差 | `采样日志 [更多日志]` |
| [verify_controller_alignment.py](../tools/verify_controller_alignment.py) | 回放双手握持点、射线、失追前的灯珠投影和静置期间带环模型的投影 | `日志文件 [--odm 镜像路径] [--stationary-targets 开始纳秒 结束纳秒] [--system-ext 镜像路径] [--hand left或right] [--allow-legacy]` |
| [verify_b_image_pair.py](../tools/verify_b_image_pair.py) | 检查当前产物、整树与文件系统，历史对照显式加 `--compare-readback` | `分区名 第一份目录 [第二份目录]` |
| [audit_system_trees.py](../tools/audit_system_trees.py) | 核对系统树和共享块归属 | `system_ext_b --check-baseline` |
| [verify_system_ext_members.py](../tools/verify_system_ext_members.py) | 核对两份装配成员及来源 | `两个运行名，按需加 --camera-runs 和 --pose-runs` |
| [verify_odm_b_readback.py](../tools/verify_odm_b_readback.py) | 单独比对 ODM 基础层 | `--candidate <镜像>` |
| [verify_system_ext_b_candidate.py](../tools/verify_system_ext_b_candidate.py) | 只比对一张 SYSTEM_EXT 候选的身份 | `--private-root <私有目录> --candidate <相对路径>` |
| [check_functional_status.py](../tools/check_functional_status.py) | 归纳用户提供的实机功能证据 | `--evidence <本机证据文件>` |

## 原厂、设备资料与工具链

| 脚本 | 用途 | 参数或使用方式 |
| --- | --- | --- |
| [verify_factory_inputs.py](../tools/verify_factory_inputs.py) | 检查三套原厂输入 | `默认只核对，--restore-missing 补缺` |
| [materialize_quest_ota.py](../tools/materialize_quest_ota.py) | 从已锁定的本机来源归集两套 Quest 完整 OTA | `无参数，首次准备时使用` |
| [archive_vrx_firmware.py](../tools/archive_vrx_firmware.py) | 检查 VRX 固件和布局文件 | `--import-stock 仅从原机备份补缺` |
| [archive_device_keystores.ps1](../tools/archive_device_keystores.ps1) | 检查本机私有分区和密钥归档 | `默认核对，-ImportStock 从授权原件导入` |
| [extract_factory_tree.py](../tools/extract_factory_tree.py) | 展开原厂文件树与 XR 内容 | `--verify 核对，可按 --device 和 --partition 筛选` |
| [stage_vrx_stock_partitions.py](../tools/stage_vrx_stock_partitions.py) | 独立导出原厂直用分区 | `--run-name <新名称>` |
| [stage_manual_reference.py](../tools/stage_manual_reference.py) | 检查手动回读及 B 基础层 | `--check-base 核对五个分区` |
| [stage_android_sdk.py](../tools/stage_android_sdk.py) | 核对 Android SDK 并试编译 | `默认核对，--source <目录> 准备工具链` |
| [stage_python_runtime.py](../tools/stage_python_runtime.py) | 核对工程 Python 和 Unicorn | `--verify` |
| [collect_research.py](../tools/collect_research.py) | 整理已选逆向资料 | `--selection rom --plan 预览，--verify 核对` |
| [index_reference.py](../tools/index_reference.py) | 核对资料索引或生成本机检索页 | `--no-html --check-files 只核对` |
| [reference_files.py](../tools/reference_files.py) | 供归档、提取和索引脚本复用的文件检查 | `由其他脚本导入` |

## 相机及专项排查

| 脚本 | 用途 | 参数或使用方式 |
| --- | --- | --- |
| [generate_camera_factory_header.py](../tools/generate_camera_factory_header.py) | 从本机授权校准生成相机后端头文件 | `由 camera-from-persist 调用` |
| [generate_camera_head_pose_header.py](../tools/generate_camera_head_pose_header.py) | 从追踪参数生成头部位姿头文件 | `由 camera-from-persist 调用` |
| [validate_system_ext_b_staging.py](../tools/validate_system_ext_b_staging.py) | 按当前装配清单核对 60 个成员与授权绑定 | `--run-name <构建名>` |
| [verify_staged_inputs.py](../tools/verify_staged_inputs.py) | 检查专项测试的输入锁 | `无参数` |
| [check_package_inputs.py](../tools/check_package_inputs.py) | 检查整包或组件所需的证据 | `components 仅检查组件` |
| [build_offline_components.py](../tools/build_offline_components.py) | 在隔离目录运行组件回归 | `--mode components --run-name <新名称>` |
| [build_vrx_recovery.py](../tools/build_vrx_recovery.py) | 按类别运行恢复测试 | `--mode components --lanes camera controller space --run-name <新名称>` |
| [export_services_jar_reference.py](../tools/export_services_jar_reference.py) | 需授权设备的 services.jar 参考采样 | `当前离线流程不调用` |

## 选择范围

- `build` 与 `plan` 支持一个或多个目标。只查一张整图时使用 `system-b`、`system-ext-b`、`product-b`、`vendor-b` 或 `odm-b`。底层验证器用下划线分区名，例如 `system_ext_b`。统一入口负责转换。
- 完整相机用 `camera-from-persist`。`camera-backend` 和 `camera-service` 仅供显式传入 `--private-camera-root` 的独立诊断。
- `.\vrx.ps1 build` 按 VRX 1154 原厂摘要筛选有变化的 IMG，查看 `out/firmware/<运行名>/manifest.json` 中的 `exported_images` 和 `skipped_unchanged`。需要所有系统镜像及原厂配套镜像时用 `.\vrx.ps1 build -IncludeStock`。单独导出用 `.\vrx.ps1 build -Image product.img`。这三条命令均可加 `-ArtBackend quest`。
- 在[源码导航](../src/README.md)找实现，在[镜像配方](../recipes/images/README.md)查分区，在[离线测试](../tests/README.md)查专项命令。设备取样、整包检查和直用分区导出都不属于五张镜像的构建步骤。

## 组件与专项脚本

下表按用途折叠。参数列只列参数名时，请按脚本的 `--help` 提供对应值。内部模块请从所属构建目标进入。常规测试文件可用 `.\vrx.ps1 scripts -Search test_` 查询单独运行方式。

<details>
<summary>分区配方</summary>

| 脚本 | 用途 | 主要参数或调用方 |
| --- | --- | --- |
| [verify_product_receipt.py](../recipes/images/product_b/verify_product_receipt.py) | 核对 PRODUCT 指定文件的树和摘要 | `--candidate-tree --receipt` |
| [art_guest.py](../recipes/images/system_art/art_guest.py) | 运行离线 ART 的 ARM64 环境 | `由 system-art 导入` |
| [art_inputs.py](../recipes/images/system_art/art_inputs.py) | 解析原厂 ART 和启动镜像 | `由 system-art 导入` |
| [vdex_order.py](../recipes/images/system_art/vdex_order.py) | 固定 VDEX 的类型名编号并核对逐类依赖 | `由 system-art 导入` |
| [check_system_ext4_capacity.py](../recipes/images/system_ext4_preflight/check_system_ext4_capacity.py) | 预检 SYSTEM 的 ext4 工具和空间 | `--self-test 只测预检逻辑` |
| [verify_vendor_multimedia.py](../recipes/images/vendor_multimedia/verify_vendor_multimedia.py) | 复核两份原厂音视频资源归档 | `--candidate --repeat` |
| [build_vendor_stock.py](../recipes/images/vendor_stock/build_vendor_stock.py) | 只提取 VRX 原厂 VENDOR | `--run-name` |

</details>

<details>
<summary>手柄与输入</summary>

| 脚本 | 用途 | 主要参数或调用方 |
| --- | --- | --- |
| [verify_event_cursor.py](../src/controller_channel_core/event_cursor/verify_event_cursor.py) | 验证手柄事件游标 | `--jdk-bin` |
| [verify_pose_tally.py](../src/controller_channel_core/pose_tally/verify_pose_tally.py) | 验证手柄位姿统计 | `--jdk-bin` |
| [verify_pose_vector.py](../src/controller_channel_core/pose_vector/verify_pose_vector.py) | 验证手柄位姿向量 | `--jdk-bin` |
| [verify_controller_channel.py](../src/controller_channel_core/verify_controller_channel.py) | 验证手柄 Java 通道 | `--jdk-bin` |
| [verify_pose_gateway_sample.py](../src/controller_channel_core/verify_pose_gateway_sample.py) | 对照手柄网关样本与 B 基础层 | `仅供样本核对，源码 APK 使用 pose-gateway` |
| [check_controller_input.py](../src/controller_input_functional/check_controller_input.py) | 手柄按键与输入回归 | `--sdk-root --run-name` |

</details>

<details>
<summary>ODM、XR 和光学</summary>

| 脚本 | 用途 | 主要参数或调用方 |
| --- | --- | --- |
| [build_qvr_pose_probe.py](../src/odm/qvr_pose_probe/build_qvr_pose_probe.py) | 从本机校准生成 QVR 追踪和相机探针 | `由 odm-b 调用` |
| [build_ssc_imu_temperature.py](../src/odm/ssc_imu_temperature/build_ssc_imu_temperature.py) | 编译 SSC 温度服务 | `由 odm-b 调用` |
| [audit_boot.py](../src/odm/xr_apex/audit_boot.py) | 比较启动候选与 VRX 原厂 | `inputs` |
| [avbtool_android_12l.py](../src/odm/xr_apex/avbtool_android_12l.py) | Android 启动校验工具 | `由 XR 配方调用` |
| [build_boot_probe.py](../src/odm/xr_apex/build_boot_probe.py) | 生成显示 HAL 诊断候选 | `inputs output` |
| [build_vrx_frame_trace.py](../src/odm/xr_apex/build_vrx_frame_trace.py) | 记录 OpenXR 帧调用 | `由 XR 配方导入` |
| [build_vrx_guardian_runtime.py](../src/odm/xr_apex/build_vrx_guardian_runtime.py) | 处理边界与场景查询依赖 | `由 XR 配方调用` |
| [build_vrx_performance_profile.py](../src/odm/xr_apex/build_vrx_performance_profile.py) | 生成性能配置 | `由 XR 配方调用` |
| [build_vrx_quest_mesh.py](../src/odm/xr_apex/build_vrx_quest_mesh.py) | 按原厂校准与面板几何生成光学网格 | `由 XR 配方传入校准与几何参数` |
| [build_xr_odm_probe.py](../src/odm/xr_apex/build_xr_odm_probe.py) | 构建 XR 运行时的 ODM 诊断样本 | `由 XR 配方调用` |
| [build_xr_runtime_rom.py](../src/odm/xr_apex/build_xr_runtime_rom.py) | 装配 XR 运行时 | `由 XR 配方调用` |
| [stage_xr_inputs.py](../src/odm/xr_apex/stage_xr_inputs.py) | 从原厂系统准备 XR 分区输入 | `--payload --super --slot --output` |
| [extract_panel_config.py](../src/odm/display/extract_panel_config.py) | 从锁定的 S1154 A/B DTBO 提取并交叉检查双屏扫描参数 | 由 XR APEX 配方和 ODM 核验器导入 |
| [vrx_compositor_timing.py](../src/odm/xr_apex/vrx_compositor_timing.py) | 编译 [VRX 合成计时适配](../src/odm/xr_apex/vrx_compositor_timing.S) 并接入原厂调度 | `由 XR 配方导入` |
| [vrx_subsampled_shader.py](../src/odm/xr_apex/vrx_subsampled_shader.py) | 适配 GLES 合成采样 | `由 XR 配方导入` |

</details>

<details>
<summary>空间桥和系统服务</summary>

| 脚本 | 用途 | 主要参数或调用方 |
| --- | --- | --- |
| [build_android_space_bridge.ps1](../src/system/build_android_space_bridge.ps1) | 编译 Android ARM64 空间桥 | `-SdkRoot <工具目录>` |
| [run_space_bridge_synthetic_test.ps1](../src/system/run_space_bridge_synthetic_test.ps1) | 合成数据验证空间桥 | `-SdkRoot <主机工具目录>` |
| [run_space_bridge_host_test.ps1](../src/system/run_space_bridge_host_test.ps1) | 运行空间桥主机测试 | `-SdkRoot <主机工具目录>` |
| [relink_camera_qvr.py](../src/system_ext/camera_qvr_pure/relink_camera_qvr.py) | 重编相机 QVR 纯函数并重新链接 | `--base-run --run-id` |
| [guardian_mr_button.py](../src/system_ext/config/guardian_mr_button.py) | 适配 VRX 机身透视键、灯环测地、绘制射线和笔迹连续性 | 由 SYSTEM_EXT 配方与核验器导入 |
| [vrx_controller_geometry.py](../src/system_ext/config/vrx_controller_geometry.py) | 从锁定的 S1154 手柄参数读取握持点和射线变换，生成左右手灯珠标定并核对成图内的手柄服务 | 由 ODM 和 SYSTEM_EXT 配方导入 |
| [controller_ring.py](../src/system_ext/config/controller_ring.py) | 根据 VRX 外圈灯珠与 Quest 模型顶点计算握持坐标中的安装姿态 | 由模型资源配方导入 |
| [controller_models.py](../src/system_ext/config/controller_models.py) | 编译、签名并验证左右手带环模型的资源覆盖包 | 由 SYSTEM_EXT 配方与核验器导入 |
| [controller_prompts.py](../src/system_ext/config/controller_prompts.py) | 用联想手柄的按键和灯环提示覆盖通知、系统设置、初始引导与边界说明 | 由 SYSTEM_EXT 配方与核验器导入 |
| [vrx_wm.sh](../src/system_ext/config/vrx_wm.sh) | 返回 VRX 面板尺寸 | `Android 系统脚本，不在 Windows 执行` |
| [imu_profile.py](../src/system_ext/native_services/imu_profile.py) | 生成 IMU 工厂配置 | `由 system-ext-native 导入` |

</details>

<details>
<summary>传感器、界面和接口回归</summary>

| 脚本 | 用途 | 主要参数或调用方 |
| --- | --- | --- |
| [run_space_contract_test.ps1](../src/system_recovery/run_space_contract_test.ps1) | 验证主机空间接口 | `-SdkRoot <主机工具目录>` |
| [build_stock_ui_subset.py](../src/system_recovery/build_stock_ui_subset.py) | 提取或复核三份原厂界面 APK | `build 或 verify，配合 --run-name` |
| [verify_camera_catalog.py](../src/system_recovery/camera_catalog/verify_camera_catalog.py) | 核对本次编译服务内的相机时序和手控等级 | `--run-id camera-from-persist运行名` |
| [build_camera_exposure.py](../src/system_recovery/camera_exposure/build_camera_exposure.py) | 单独编译相机曝光算法 | `--run-id` |
| [run_camera_exposure_test.py](../src/system_recovery/camera_exposure_pipeline_test/run_camera_exposure_test.py) | 用合成数据测试相机曝光流程 | `--run-id --sdk-root` |
| [build_camera_color_clock.py](../src/system_recovery/color_timing/build_camera_color_clock.py) | 编译相机彩色帧时钟 | `--run-id` |
| [build_imu_packet.py](../src/system_recovery/imu_packet/build_imu_packet.py) | 测试 IMU 数据包序列化 | `--run-name 可选` |
| [run_imu_rotation_test.py](../src/system_recovery/imu_rotation_test/run_imu_rotation_test.py) | 测试 IMU 旋转矩阵 | `--run-id --sdk-root` |
| [test_imu_startup_rate.py](../src/system_recovery/imu_startup_rate/test_imu_startup_rate.py) | 用合成事件验证 IMU 启动采样率 | `用项目 Python 直接执行，无参数` |
| [verify_imu_link_inputs.py](../src/system_recovery/imu_stock_link_inputs/verify_imu_link_inputs.py) | 核对 IMU 链接的原厂库 | `无参数` |
| [build_ordinary_framework_vintf.py](../src/system_recovery/vintf_framework_ordinary_hals/build_ordinary_framework_vintf.py) | 生成普通 HAL 的 VINTF 清单子集 | `--ordinary-only --run-name` |
| [check_vintf_inputs.py](../src/system_recovery/vintf_framework_ordinary_hals/check_vintf_inputs.py) | 检查 checkvintf 输入材料 | `--bundle-id` |

</details>

<details>
<summary>相机、显示、分区与整树测试</summary>

| 脚本 | 用途 | 主要参数或调用方 |
| --- | --- | --- |
| [run_camera_behavior_test.py](../tests/camera_core_behavior/run_camera_behavior_test.py) | 测试相机帧队列和行为 | `--sdk-root --run-id` |
| [check_camera_link.py](../tests/camera_core_link/check_camera_link.py) | 检查相机核心对象链接 | `--run-id` |
| [verify_stock_qvr_inputs.py](../tests/camera_core_link/verify_stock_qvr_inputs.py) | 核对原厂 QVR 相机依赖 | `无参数` |
| [check_display_viewport.py](../tests/display_geometry_offline/check_display_viewport.py) | 验证显示视口与合成帧 | `默认使用合成数据` |
| [optics_math.py](../tests/odm_optics_math/optics_math.py) | 计算光学网格和视场角 | `供光学数学测试导入` |
| [check_product_contract.py](../tests/product_contract/check_product_contract.py) | 检查 PRODUCT 资源和硬件声明 | `--candidate <镜像>` |
| [compare_product_layout.py](../tests/product_recovery/compare_product_layout.py) | 比对 PRODUCT 布局 | `--reviewed-b-table-sha256` |
| [assess_stock_layout_growth.py](../tests/product_staging/assess_stock_layout_growth.py) | 测算镜像扩容所需空间 | `--help 查看分区尺寸选项` |
| [stage_product_fixture.py](../tests/product_staging/stage_product_fixture.py) | 准备或检查 PRODUCT 主机测试容器 | `stage、verify 或 stock-fit，配合 --run` |
| [replay_stock_super_metadata.py](../tests/super_layout_recovery/replay_stock_super_metadata.py) | 在内存中复现原厂 super 元数据 | `--help 查看输入范围` |
| [stock_super_input.py](../tests/super_layout_recovery/stock_super_input.py) | 读取原厂 super 元数据 | `由布局脚本导入` |
| [verify_stock_super_metadata.py](../tests/super_layout_recovery/verify_stock_super_metadata.py) | 核对重放的 super 元数据 | `只检查布局记录` |
| [collect_system_ext_inventory.py](../tests/system_ext_b_tree_evidence/collect_system_ext_inventory.py) | 生成合成文件树清单 | `供整树测试导入` |
| [compare_system_ext_inventory.py](../tests/system_ext_b_tree_evidence/compare_system_ext_inventory.py) | 比较合成文件树 | `供整树测试导入` |

</details>

<details>
<summary>布局、原厂文件和手柄回调测试</summary>

| 脚本 | 用途 | 主要参数或调用方 |
| --- | --- | --- |
| [active_slot_coverage.py](../tests/package_validation/active_slot_coverage.py) | 统计活动槽证据覆盖 | `供槽位脚本导入` |
| [check_app_lifecycle.py](../tests/package_validation/check_app_lifecycle.py) | 检查应用生命周期合成数据 | `仅作离线测试` |
| [check_vrx_gpt_ordinary_headers.py](../tests/package_validation/check_vrx_gpt_ordinary_headers.py) | 检查 VRX GPT 标准头 | `--help 查看原厂目录要求` |
| [measure_readback_b_base.py](../tests/package_validation/measure_readback_b_base.py) | 测量手动回读的 B 基础层 | `--reviewed-b-table-sha256` |
| [preflight_readback_evidence.py](../tests/package_validation/preflight_readback_evidence.py) | 核对回读范围证据 | `供预检脚本导入` |
| [check_super_slot_coverage.py](../tests/package_validation/check_super_slot_coverage.py) | 按槽位和用途统计覆盖范围 | `限布局诊断` |
| [verify_active_slot.py](../tests/package_validation/verify_active_slot.py) | 核对独立确认的活动槽 | `--help 查看快照、布局和槽位参数` |
| [verify_build_metadata.py](../tests/package_validation/verify_build_metadata.py) | 检查构建元数据与镜像目录 | `--metadata --images-dir` |
| [verify_full_offline_candidate.py](../tests/package_validation/verify_full_offline_candidate.py) | 核验整包候选 | `--physical-stage 只检查原厂直用分区` |
| [verify_package_images.py](../tests/package_validation/verify_package_images.py) | 按固定清单比对镜像摘要 | `--images-dir` |
| [verify_slot_sizes.py](../tests/package_validation/verify_slot_sizes.py) | 核对分区长度 | `--help 查看范围` |
| [verify_preservation_inputs.py](../tests/stock_partitions/verify_preservation_inputs.py) | 核验原厂直用分区 | `--stock-dir` |
| [check_vendor_baseline.py](../tests/vendor/check_vendor_baseline.py) | 检查 VENDOR 原厂文件 | `原厂镜像路径和 --ext4-root` |
| [compare_vendor_b_candidate.py](../tests/vendor/compare_vendor_b_candidate.py) | 比较 VENDOR 候选的硬件文件 | `候选镜像路径` |
| [check_vendor_partition_scope.py](../tests/vendor/check_vendor_partition_scope.py) | 检查原厂 super 分区范围 | `原厂 super 路径` |
| [audit_vendor_delta.py](../tests/vendor/audit_vendor_delta.py) | 汇总 VENDOR 恢复差异 | `仅作摘要比对` |
| [run_controller_callback_test.ps1](../tests/xr_controller_callbacks/run_controller_callback_test.ps1) | 验证手柄 OpenXR 回调与震动参数 | `-SdkRoot <主机工具目录>` |

</details>
