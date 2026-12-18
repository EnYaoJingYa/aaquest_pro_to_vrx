# 手柄位姿编解码源码

保留 V365 历史自研头文件的原始字节，不读取旧二进制或回读镜像。来源为原工作区 `offline_vrx_controller_gateway_v365_20261218/source/vrx_controller_pose_input.h`，SHA-256 为 `a87c4c5a64e08354ee97d86e7116c9164fd581fd1ca3681b6cd22c0ca49fdf30`。构建后不再依赖该历史目录。

源码负责 184 字节手柄网关数据的解码、有效性和时效检查，以及 152 字节身体位姿结构的编码；不负责设备通信、配对、校准或注入。历史文件注释的协议版本文字较旧，真实校验字段是版本 5；本次保留原码，没有改动行为。

在工程根目录执行：

```powershell
py -3 -I -B src/controller-pose-core/build_pose_codec.py --sdk-root 'E:\Gao_Ji\Ni_Xiang\android-sdk' --run-name local-1
```

每次用新的 `--run-name`，已有输出不会覆盖。主机工具要求 Clang 19.1.5、MSVC 14.44.35207 和 Windows SDK 10.0.22621.0；Android 使用工程内已锁定的 NDK r27d 与标准 libc++ 头文件。脚本会校验源码、Android 编译器及 C++ overlay 哈希，在 `out/controller-pose-core/<run-name>` 记录每条命令、退出码、输出与校验值。

合成主机测试验证双手标识、54.7 ms 和 80 ms 时效边界、过期或未来时间、epoch、连接状态、非有限数、四元数、原始 body 而非 grip 的字段及动力学布局、震动幅值和按钮输入错误。主机错误码别名仅为 Windows 测试适配；Android 源码不需要这些别名。

产物为测试程序和 AArch64 ELF 可重定位目标文件，不是完整手柄网关，也不是刷机镜像。通过测试不代表已验证真实手柄 6DoF、消费者接收或现机字节一致。实际构建不读取固件、回读、身份或校准。

## 仅用工程内工具链生成 Android 目标文件

```powershell
py -3 -I -B src/controller-pose-core/build_pose_codec.py --android-only --run-name android-local-1
```

此模式不要求外部 Windows SDK，只使用工程内已固定的 Android NDK 和 libc++ overlay。回执明确写 `host_result: not_run_android_only`，不能将其当作运行测试通过。

## 本轮实际结果

两个独立输出目录 `recovery-20261218-1` 和 `recovery-20261218-2` 都通过 36 项合成测试，主机测试程序 SHA-256 相同。两次 Android 目标文件也相同：5,232 字节，SHA-256 `72164357d4557d7db97a8ca6e7e4c0cc79e50231f5ef2266b4145e7fa3baf3fe`。这是编解码叶模块的重复构建结果，不是完整手柄程序或镜像验收。
