# SYSTEM_EXT 的硬件适配

整图入口见 [SYSTEM_EXT 构建](../../docs/SYSTEM_EXT_B_USAGE.md)。先看[成员清单](../../docs/SYSTEM_EXT_B_USAGE.md#members)确定目标路径和来源，再选择下表的组件。所有脚本从主工程根目录运行。

## 相机与传感器

| 目标 | 生成规则 |
| --- | --- |
| 相机后端和服务 | [工厂组合配方](camera_backend_build2/build_camera_factory_pair.py) 从锁定的 VRX persist 生成本机校准。后端需要 19 个 C++ 单元、1 个汇编单元和 NDK r27d API 32 链接桩。校准头和产物留在私有目录 |
| 相机启动声明 | [generate_camera_init_rc.py](camera_init_rc/generate_camera_init_rc.py) 生成 `/etc/init/vrx-meta-camera-service.rc`。late start 时禁用，在启动完成且一次性验证服务停止后才启动。HIDL 接口由 VINTF 声明 |
| 相机 profile | [generate_camera_profile.py](camera_profile/generate_camera_profile.py) 固定 FromFile 路径、QVR 通道和四个方向代码。授权校准单独核对 |
| 框架 VINTF | [generate_system_ext_vintf.py](system_ext_vintf/generate_system_ext_vintf.py) 生成 739 字节的 `/etc/vintf/manifest.xml`，含 VNDK 32/30、电源、证书和四种传感器接口 |
| IMU | [库与服务](../../docs/SYSTEM_EXT_B_CAMERA_USAGE.md#imu)，另查 [启动声明与时序回归](../system_recovery/README.md) |

三个声明生成器分别使用 `--output-dir out/source_build/<新目录>`。在对应的模块目录执行 `python -B -m unittest discover` 可单独核验生成规则。相机来源和链接要求见 [相机说明](../../docs/SYSTEM_EXT_B_CAMERA_USAGE.md)。

## MR 引擎

[build_mrengine.py](mrengine/build_mrengine.py) 只读取 Quest Pro v74 原厂 `quest_system_ext.img` 中的 `lib64/libmrengine.so`，依序应用仓库里的汇编修改并逐段核验。

| 功能 | 变更 |
| --- | --- |
| 相机识别 | 双目检测和前向相机 ID、四镜头在线标签、深度分配与写入检查 |
| 双彩色通道 | 双彩色消费者数量、六镜头 FromFile 选择、六标签归一化 |
| 几何扩展 | `(4,4)/(4,6)/(6,6)` 标签桥和几何扩展，保留工厂彩色通道 4、5 |

```powershell
.\vrx.ps1 build -Target mrengine -RunName mr-check
```

最终库为 7,724,274 字节，SHA-256 为 `41121b3fa8d2f2d174a986e1e2240802810abc649178fae5f1ab1848f832c112`。

## 相机局部诊断

[核心对象](camera_core_recovery/build_camera_core.py) 取自 32 个锁定文件，输出 12 个 C++ 对象和 1 个汇编对象。只排查队列、图像和元数据问题时可运行以下两步。

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -B tests/camera_core_link/check_camera_link.py --run-id camera-link-01
& $py -B src/system-ext/camera_qvr_pure/relink_camera_qvr.py --base-run camera-link-01 --run-id pure-qvr-01
```

后一步核对前一步的回执，补入 `DecodeQvrCameraTiming`、`QvrCaptureMonotonic` 和 `SplitQvrCameraY8`。局部试验返回 2 时查看 `verification.json` 的剩余符号。完整相机以后端和服务的实际构建回执为准。
