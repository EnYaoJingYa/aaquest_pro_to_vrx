# 手柄位姿网关 PoseGateway

[构建脚本](../src/system-ext/pose_gateway_v32/build_pose_gateway.py)从 Java 和 C++ 源码生成签名 APK。`system-ext-b` 会自动执行此步骤。下面的命令只验证网关组件。

```powershell
.\vrx.ps1 build -Target pose-gateway -RunName gateway-a
.\vrx.ps1 build -Target pose-gateway -RunName gateway-b
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B src/system-ext/pose_gateway_v32/test_build_pose_gateway.py --pair gateway-a gateway-b
```

输出为 `out/source_build/<运行名>/pose-gateway/pose-gateway.apk`。镜像安装路径为 `/app/VrxPoseGatewayV7/PoseGateway.apk`。目标长度为 1,213,002 字节，SHA-256 为 `7355d76c25c7eb1a8ab3d4d0c755ad5c9e6d89dfded32b4e2451fab5cdb2f717`。

## 输入与检查

- [源码锁](../src/system-ext/pose_gateway_v32/sources.lock.json)核对 8 个 Java 源、4 个 C++ 源、头文件与清单。通道与计数器复用 `src/controller-channel-core/`，空间桥和头部处理复用 `src/system/`，OpenXR 头取自 `src/odm/qvr-pose-probe/include/openxr/`。
- [工具链锁](../src/system-ext/pose_gateway_v32/toolchain.lock.json)核对工具和传递头文件。编译使用 JDK 17、Java 8 目标、D8 min API 30、NDK API 32、ARM64 C++20。
- aapt2 链接清单，构建脚本固定 ZIP 顺序和时间，使用本机凭据签名并核对证书、DEX、两个 ARM64 库以及完整 APK。凭据不进入 Git。
- [整图核验](SYSTEM_EXT_B_USAGE.md#acceptance)要求两次独立源码构建，分别提供当次的网关输出。实机的配对、位姿、按键、震动和重连见[功能检查表](FUNCTIONAL_ACCEPTANCE.md)。
