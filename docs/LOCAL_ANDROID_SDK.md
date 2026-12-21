# Windows 本地 Android 编译工具

迁移工程时请连同以下两个 Git 忽略项一起复制。单独克隆 Git 仓库会缺少这些文件。

- `toolchain/local/android-sdk/` 保存实际工具、头文件、库和随包许可声明。
- `toolchain/local/android-sdk.sha256.json` 按 SDK 相对路径登记 3,648 个文件的 SHA-256，共 1,032,604,029 字节。

在工程根目录用 PowerShell 运行以下命令即可离线复验。默认模式只读项目内的 SDK，无需设置全局环境变量。

```powershell
.\toolchain\local\python310\python.exe -I -B tools/stage_android_sdk.py
```

脚本按自身位置定位工程，用 Windows 扩展路径读写 SDK 文件。请使用较短的 ASCII 工程路径，以兼容第三方工具。初次验收时最长文件路径为 243 个字符。移动到更浅的目录无需重写清单。

工具链版本对照以本地清单和完整清单摘要为准。

## 版本与范围

| 目录 | 用途 |
| --- | --- |
| `jdk17tmp/jdk-17.0.20.1+1` | 完整本地 JDK 17 |
| `build-tools/35.0.0` | Build Tools，含 AAPT2、AIDL、D8、apksigner、zipalign |
| `platforms/android-32` | android.jar、framework.aidl、模块库和平台元数据 |
| `ndk/27.3.13750724` | r27d 的 Windows x64 Clang 18、LLD、LLVM 工具、编译器头文件、sysroot 头文件、AArch64 运行库及 API 30、32 链接库 |

本地保存 Android 32 平台。SDK 子集不含 Android 35 平台、其他 ABI 的链接库、SDK 管理器、设备工具、Gradle、MSVC 或 Windows Kits。另需 MSVC 和 Windows Kits 的主机测试不在本次验收范围内。

## 验收范围

脚本核对 SDK 的完整文件清单和摘要。清单独立于任何固件配方，不编译样例，不接设备。

## 从已有本机 SDK 补齐

仅在副本缺失且本机已有匹配的 SDK 时使用以下命令。将变量设为本机 SDK 的绝对路径。

```powershell
$sourceSdk = 'D:\Android\Sdk'
.\toolchain\local\python310\python.exe -I -B tools/stage_android_sdk.py --source $sourceSdk
```

源目录只读。脚本复制普通文件，拒绝重解析点和非本地占位文件，对已有目标逐个比对，遇到内容冲突会停止并保留现场。请勿将其他 SDK 版本混入此目录。
