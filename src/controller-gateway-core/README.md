# 可离线链接的手柄核心

把 V365 手柄链中不依赖设备的部分独立编译成 Android AArch64 共享库。四份历史头文件原样保留，并复用已恢复的按键、码流，以及 `src/odm/controller-session/vrx_qvr_head.cpp` 的实有源码。所有输入源码都锁定哈希，不读取历史目录、原厂镜像、回读、身份或校准。

链接的能力：两套头部参考对齐和预测、追踪时钟换算、左/右手角色判定、输入码流解码与按键映射、触感数据解码、电量返回值处理。输出库只有测试用接口，不包含服务注入、Binder 服务操作、真机连接或运行脚本，不是原刷机包的手柄 ABI。

```powershell
py -3 -I -B src/controller-gateway-core/build_gateway_core.py --run-name gateway-core-local-1
```

工程内 NDK r27d，Android API 32；不需要另一个 SDK。输出在 `out/controller-gateway-core/<run-name>`。CI/离线构建可检查 AArch64 对象和共享 ELF、精确导出列表、仅系统基础库依赖、不允许未定义引用链接、RELRO、立即绑定和不可执行栈。此次不运行 Android 产物、不验证真实硬件和完整网关。

工程内准备：共享库需要同版 Windows NDK r27d 的 API32/AArch64 `crtbegin_so.o`、`crtend_so.o` 和 `libc++.a` 链接脚本。三项已在工作站放入忽略 Git 的 `toolchain/local/controller-gateway-r27d`；新工作站从已授权的同版 SDK 对应目录离线复制同名文件即可，构建器直接核对固定哈希，不自动下载，也不接受旧镜像作工具输入。保留官方 NDK `NOTICE`、`NOTICE.toolchain`，不把工具二进制当作项目源码。
