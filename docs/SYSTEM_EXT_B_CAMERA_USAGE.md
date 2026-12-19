# SYSTEM_EXT_B 相机组件

当前工程已从锁定的工厂镜像直接生成校准并完成两次独立复编，两份相机成员均逐字节对上手动回读。请使用[相机组合配方与验证命令](SYSTEM_EXT_B_MEMBERS.md#私有相机产物)。下文保留早期追溯记录及当时的阻塞情况。

## 相机后端 `libvrx_meta_camera_backend.so`

- **当前手动 B 槽回读**：镜像内 `/lib64/libvrx_meta_camera_backend.so`，挂载路径 `/system_ext/lib64/libvrx_meta_camera_backend.so`。实测 **601,824 字节**，权限 `0644`，SHA-256 `a86b3c89b19dd921c1e8321cece0a8fcd5c3bffad54038f84d472d272029161e`。
- **历史构建已证实**：《查看 VRX 当前开发进度》中，V365 Build2 独立重跑从记录 57832 到 57849 退出 `0`（2026-12-17 17:35:24 UTC）。随后记录 57855 到 57860 的独立文件校验得到上述 SHA-256，早于记录 58002 的组包回执。因此成功的是 Build2 的编译，不只是复制或组包。
- **当时验证的范围**：历史哈希只绑定 B 槽工件和当时编译的产物。后续独立重建与校准步骤见[项目内的相机配方](../src/system-ext/camera_backend_build2/README.md)。

### 源码范围与顺序

[原 Build2 构建回执](../../_archive/rom/sensors/offline_vrx_camera_backend_v365_20261218_build2/build.json) 为 25,938 字节，SHA-256 `ccddb23e125579558ffc9abda474d1f2b5fa7de7f706d86286e5e6680b7e8adf`。回执绑定上述库摘要；[同级 `sources/` 快照](../../_archive/rom/sensors/offline_vrx_camera_backend_v365_20261218_build2/sources/) 实测 **45/45** 个普通源码文件与原清单摘要一致（20 个 `.cpp`、25 个头文件）。其中 `vrx_meta_camera_service.cpp` 是独立可执行程序的源文件，不属于下面的主 SO。

历史原生编译参数中记录的 19 个主 SO 编译单元顺序：

```text
vrx_meta_camera_backend.cpp
vrx_meta_image_buffer.cpp
vrx_qvr_camera.cpp
vrx_meta_camera_stream.cpp
vrx_meta_camera_frame.cpp
vrx_meta_camera_object.cpp
vrx_meta_camera_metadata.cpp
vrx_meta_camera_queue.cpp
vrx_meta_fmq_signal.cpp
vrx_meta_camera_fmq_source.cpp
vrx_meta_camera_endpoint.cpp
vrx_meta_camera_provider.cpp
vrx_meta_camera_calibration.cpp
vrx_meta_camera_platform.cpp
vrx_native_camera_limits.cpp
vrx_qxr_color.cpp
vrx_meta_color_bridge.cpp
vrx_gpu_yuv_copy.cpp
vrx_meta_color_endpoint.cpp
```

### 完整复编的首个阻塞

`vrx_meta_color_bridge.cpp`、`vrx_meta_color_endpoint.cpp` 和 `vrx_qxr_color.cpp` 都**无条件**包含 `vrx_qvr_camera_factory_calibration.h`。这个头由旧构建根据工厂回读中的校准材料生成，不在上述 45 个文件中，原回执也没有登记该头。普通 C++ 源和依赖库已经定位，这不等于生成头已恢复。

本次未读取或生成校准材料，没有用替代值、旧 SO 或回读数据补入新构建，也没有重启或刷写设备。缺失头的来源和授权范围未解决前，不将完整后端标记为可复编或可发布。

## 已能独立复编：相机 World Tracking 目录 JSON

按[组件说明](../src/system_recovery/README.md)，在工程根目录运行：

```powershell
python -B src/system_recovery/camera_catalog/build_catalog.py --run-id camera-catalog-first
python -B -m unittest discover -s src/system_recovery/camera_catalog
```

`--run-id` 使用未占用的名称。输入为项目锁定的 Quest Pro v74 原厂 ODM 中的 `/etc/cameramuxmode/configv2.json`，不使用历史成品。目录 JSON 结果为 **751 字节**，SHA-256 `0485faaa89b8cd754e00af867d8c3dc89903d30a456cfc7fcc2ee2eed0c51cdd`；[已完成构建回执](../out/system_recovery/camera_catalog/camera-catalog-b-check-20261219-2a91/receipt.json) 状态为 `stock_catalog_rebuilt_exact_historical_component`。此前对当前 B 的相机服务基线文件核对也得到一处相同的嵌入目录。该结果只验收目录 JSON，不验收相机后端 SO、双路透视或整张 SYSTEM_EXT_B。
