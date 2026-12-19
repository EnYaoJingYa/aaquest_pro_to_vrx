# PoseGateway V32 离线源码构建

`SYSTEM_EXT_B` 中的安装路径为 `/app/VrxPoseGatewayV7/PoseGateway.apk`。包名为
`local.vrx.posegateway.v2`，versionCode 为 32，versionName 为
`1.4.0-vrx-pose-gateway-ring-window`。验收固定为 1,213,002 字节，整包 SHA-256 为
`7355d76c25c7eb1a8ab3d4d0c755ad5c9e6d89dfded32b4e2451fab5cdb2f717`。

## 独立复现

在工程根目录使用 Windows Python 3.10 和本机 Android SDK。两个运行名均须使用新的组件输出目录。
脚本在忽略的 `out/` 下编译、验签和校验整包，成功后一起发布 APK 与回执。不会覆盖已有输出。

```powershell
$sdk = (Resolve-Path 'toolchain/local/android-sdk').Path
$src = 'src/system-ext/pose_gateway_v32'
python -I -B "$src/test_build_gateway.py" -v
python -I -B "$src/build_gateway.py" --sdk-root $sdk --output-dir out/source_build/pg32-a/pose-gateway-v32
python -I -B "$src/build_gateway.py" --sdk-root $sdk --output-dir out/source_build/pg32-b/pose-gateway-v32
python -I -B "$src/test_build_gateway.py" --pair pg32-a pg32-b
```

双份验证直接比较两个独立文件的全部字节，并复核每份回执、来源、ZIP 条目时间和 DEX、原生库摘要。
已用 `pose32-check-a` 与 `pose32-check-b` 完成两次独立构建和上述校验。该结果只覆盖 APK 组件。

## 源码及编译依赖

[源码锁](../src/system-ext/pose_gateway_v32/sources.lock.json) 记录原 V32 构建脚本和回执的摘要、
原源码相对路径以及工程内实际输入的 SHA-256。原回执列出的 8 个 Java 源、4 个 C++ 源和桥接头文件均按原字节核对。
历史路径仅用于记录来源。构建不会从历史目录、预编译 APK、设备或回读中取材，也不需要从三套原厂系统以外提取库。

- `java/` 收编了 V30 的服务与开机接收器、V32 的姿态桥及同级的宿主、预测和输入源码。
  通道与计数器复用 `src/controller-channel-core/` 的同摘要文件。
- `native/` 收编预测器和 V32 姿态桥。空间桥、QVR 头部处理及相关头文件复用 `src/system/`，
  时间头文件取自 `src/system-ext/native_services/`。这些间接依赖也已锁定。
- OpenXR 头文件使用工程已有的 `src/odm/qvr-pose-probe/include/openxr/`，对应 1.1.63 版。
  许可证保存在该目录。无需读取其他仓库。
- `AndroidManifest.xml` 来自原配方生成规则。JDK 17.0.20.1+1 以 Java 8 目标编译，
  D8 使用 min API 30。NDK 27.3.13750724 编译 Android API 32 的 ARM64 C++20 共享库。
  [工具链锁](../src/system-ext/pose_gateway_v32/toolchain.lock.json) 逐项检查 32 个工具和 SDK 文件，
  并按 SDK 相对路径排序，核对 Clang 报告的 818 个传递头文件的路径和内容合并摘要。

## 打包、签名及回执

Build Tools 35.0.0 的 aapt2 先链接清单。随后按原始顺序写入 DEX、预测库和姿态桥库。
构建脚本按 ZIP 本地时间固定这三项在 2026-12-17 的 23:41:58、23:41:48 和 23:41:54。
经 4 字节对齐后，仅由 apksigner 使用项目现有 `container` 开发签名身份签名。
脚本检查公开证书摘要，运行签名验证并要求整包长度和 SHA-256 同时命中。签名凭据独立于三套系统，
缺失时构建失败，不生成替代身份。私钥不复制、不进入回执。

统一入口可读取 `out/source_build/<tag>/pose-gateway-v32/pose-gateway.apk` 与同目录的 `receipt.json`。
接入时应限定当次运行目录，复算 APK 的摘要和大小，并用
[build_gateway.py](../src/system-ext/pose_gateway_v32/build_gateway.py) 的 `source_hashes()`
核对完整的 `sources` 映射。

| 回执字段 | 约定 |
|---|---|
| `status` | `exact_pose_gateway_v32_rebuilt` |
| `artifact` | `pose-gateway.apk` |
| `sha256`、`bytes` | 上述目标整包摘要和整数长度 |
| `sources` | 24 项工程相对路径到 SHA-256 的映射，含 21 项源码与清单、两个锁文件和构建脚本 |
| `members` | APK 内 DEX 和两个 ARM64 库的条目路径到 SHA-256 的映射 |
| `package`、`version_code`、`version_name` | 包标识与版本 |
| `signature_verified` | `true` |
| `readback_used_as_build_input`、`historical_binary_used_as_build_input`、`device_access` | 均为 `false` |
