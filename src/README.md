# 自研适配源码

源码按对象和构建入口组织，全部通过 `tools/build_sources.py` 汇总。

- `system-ext/`：SYSTEM_EXT_B 的相机后端/服务、IMU 库与服务、控制器
  scaffold、相机目录、`libmrengine.so` 源码补丁链，以及相机 profile、
  init RC 和 VINTF 生成器。
- `system_recovery/`：IMU/相机/显示等恢复源码、初始化文件和诊断构建入口。
- `odm/`：时钟 HAL、controller-session、头显/控制器 helper 源码。
- `controller-*`：手柄位姿、通道和网关核心。
- `system/`：空间桥、OpenXR 头文件和主机/Android 构建入口。
- `system_vendor_rebuild/`：显示诊断组件。

源码构建输出只写 `out/`。仓库不保存编译对象、日志、生成头文件或镜像；
原厂依赖与授权私有校准输入由命令行显式传入。
