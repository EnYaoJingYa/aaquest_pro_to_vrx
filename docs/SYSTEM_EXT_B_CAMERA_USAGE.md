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
| [camera-from-persist](../src/system-ext/camera_backend_build2/build_camera_factory_pair.py) | 从锁定的本机 persist 生成授权校准，编译后端库和相机服务 |
| `camera-profile` | 生成通道和方向配置 |
| `camera-init-rc` | 生成相机启动声明 |
| `system-ext-vintf` | 生成框架 VINTF 接口清单 |
| `camera-catalog` | 从 Quest 原厂 ODM 的相机配置生成 751 字节的世界追踪目录 |
| `camera-core`、`camera-backend-independent` | 诊断独立编译单元，不能代替完成链接的服务和后端 |

后端使用 19 个 C++ 单元和 1 个汇编单元。`libvrx_meta_camera_backend.so` 目标长度 601,824 字节，SHA-256 为 `a86b3c89b19dd921c1e8321cece0a8fcd5c3bffad54038f84d472d272029161e`。服务为 102,448 字节。后端及服务由同一轮工厂输入生成。

生成的私有文件保存在 `inputs/private/aaquest_camera_<运行名>/`。源码、工具、校准和目录权限均需核对。授权或路径校验失败时检查本机文件与 ACL，不能从其他目录复制生成头文件或旧产物替代。

<a id="imu"></a>
## IMU

- `imu-library` 先从接口生成 AIDL，再编译七个 C++ 单元，包括 `vrx_meta_camera_calibration.cpp`。若库尺寸偏小，先查该单元与两份关联头文件。`libvrx_meta_imu.so` 目标长度 226,560 字节，SHA-256 为 `5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff`。
- `imu-service` 构建服务，`imu-rc` 生成启动声明。IMU profile 由 `system-ext-native` 从本机原厂资料生成。
- 对照[传感器回归](../src/system_recovery/README.md)排查时序、坐标与曝光。组件比对不覆盖佩戴时的跟踪或透视。
