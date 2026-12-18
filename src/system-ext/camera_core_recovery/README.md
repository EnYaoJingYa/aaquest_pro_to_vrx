# 相机核心源码恢复

此目录恢复了已留存 build2 快照中的 32 个源码/头文件，原始字节哈希由 source-lock.json 固定。不是通过复制旧动态库完成构建。

## 构建

在工程根目录运行：

    python -B src/system-ext/camera_core_recovery/build_core.py --run-id your-fresh-run
    python -B src/system-ext/camera_core_recovery/test_build_core.py

构建只读本工程中的源码、固定 NDK 和 AOSP 头文件，输出位于 out/camera_core_recovery/your-fresh-run。每次必须使用新的运行名，避免旧结果混入。编译后验证对象是 64 位 AArch64 relocatable ELF，保存各对象大小及 SHA-256、编译标准输出和错误输出。

## 目前边界

- 这是 12 个 C++ 翻译单元加 1 个汇编单元的编译恢复，包含相机管理、对象/帧、流、元数据、FMQ/队列、提供方/端点、图像缓冲和设备能力契约。
- 未链接完整 libvrx_meta_camera_backend.so，未构建相机服务，未生成镜像或刷机包，也未访问或运行于头显。
- 未导入设备校准数值、设备身份、原有生成私密头文件或伪造默认校准。
- platform、calibration、color bridge 和服务仍依赖正确的厂校准/头部生成契约以及原厂 transport 链接依赖；对象编译通过不代表这些缺口已经解决。
- 不作为完整系统、双目真彩透视或运行时 ABI 验收。result.json 的 full_backend/release/package/readback_used 均为 false。

保留源码当前行为，没有为了凑齐旧二进制而加入默认输入或忽略错误。回读仅在外部验收流程使用，构建不读取回读目录。
