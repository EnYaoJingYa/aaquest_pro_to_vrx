# SYSTEM_EXT_B：IMU 组件构建记录

Windows 工程：`E:\Gao_Ji\ThinkReality_VRX\VRX_Work\rom_v74_vrx\aaquest_pro_to_vrx`。

## 本轮成品和结果

本轮在 Windows 隔离目录实际编译并链接成功，退出码为 `0`。输出是 IMU 共享库，不是服务可执行程序，也不是 `SYSTEM_EXT_B` 镜像。

| 对象 | 大小 | SHA-256 |
| --- | ---: | --- |
| [本轮 `libvrx_meta_imu.so`](../out/system_recovery/imu-v336-native-20261219-a973/libvrx_meta_imu.so) | 186,312 字节 | `e7790412fc9dfdfbd97bc3c3a5cf5c2ab2eb467bf5f1c010d32ba202e229befc` |
| 手工 B 区参考中已登记的同名库 | 226,560 字节 | `5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff` |

[参考库的既有身份记录](../src/system_recovery/imu_rotation_test/source-lock.json) 是比较依据，不是构建输入。两个库的大小相差 **40,248 字节**，哈希不同，因此并不一致。40,248 是文件长度差，不是逐字节差异计数。没有重读手工回读或验证实机功能。

## 用了什么工具

- **SDK Build Tools AIDL 35.0.0**：从已锁定的两份 V1 AIDL 接口源重新生成 C++，不使用旧生成产物。
- **Android NDK 27.3.13750724，ARM64 Android API 32**：用 **Clang 18.0.4** 编译六份锁定的原始 C++ 源文件，使用七份锁定的项目头文件和经核对的 AOSP 头文件。
- **LLD 18.0.4**：链接本轮的对象代码和经核对的原厂库。八份原厂库用作链接输入，不用旧的改装库冒充输出。

本轮从独立输入生成了新的本地库，没有把旧改装成品或手工回读当输入，没有刷机。这是一次经审核的独立构建，不是工程里已经可复跑整张分区的正式入口。[现有 IMU 包组件说明](../src/system_recovery/imu_packet/README.md) 只覆盖另一个独立组件，不会生成本轮这份共享库。

已核对的普通编译目标、语言标准、优化和共享库链接模式与历史构建记录一致；现有记录不足以确定这次大小差异的原因。完整 IMU 库和 `SYSTEM_EXT_B` 仍未通过一致性验收。

## 两份共享库的 ELF 结构差异

对照的是本机留存的 V336 历史共享库（SHA-256 与既有 B 区参考记录相同）和本轮新库。两份文件先核验了哈希，再只读检查普通 ELF 元数据；没有重新读取回读镜像或连接设备。

| 项目 | V336 历史库 → 本轮候选 |
| --- | --- |
| 机器代码节 `.text` | 81,768 → 66,704 字节，减少 15,064 字节 |
| 四个符号表和字符串表合计 | 减少 17,201 字节 |
| 其余部分合计（净变化） | 减少 7,983 字节 |
| 整个文件 | 减少 40,248 字节 |

两份都是 AArch64 共享库，各有 28 个 ELF 节和 4 个按 4 KiB 对齐的 `PT_LOAD` 段。两份均有符号表，未发现 DWARF 调试节；`DT_NEEDED` 都有 12 项，仅确认数量，不代表依赖名称或顺序相同。上表是长度差，不是有差异的字节位置计数；现有证据还不能把差异归因于编译器、源码或某个选项。

## 更正：补齐源码后的独立编译

第一次试编（`a973`）漏了原构建中的第七个 C++ 编译单元 `vrx_meta_camera_calibration.cpp` 和它使用的两份已核对头文件。补齐后重新编译：SDK AIDL 35.0.0 从同一组接口源码生成 C++，NDK Clang 18.0.4 编译七个项目内的原始 C++ 编译单元，LLD 18.0.4 将这些对象和锁定的原厂依赖链接成 ARM64 动态库。没有更换 AIDL 源码或工具，没有取用本机专属校准值、旧 `.so` 或手动回读作为构建输入。

- [本次生成的 `libvrx_meta_imu.so`](../out/system_recovery/imu-v336-native-20261219-b2e7/libvrx_meta_imu.so)：编译、链接退出码 `0`；大小 **226,560 字节**；SHA-256 `5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff`。
- 大小、SHA-256 均与上文手动回读 B 槽中同一个文件的已登记结果一致。上文 `a973` 的 40,248 字节长度差仅保留为第一次试编记录，不是本次结果。
- 这是 Windows 上真正从源码编出并对齐的**单个动态库**。正式项目入口接入及干净复跑仍待完成；没有编译或验收服务 EXE、完整 `SYSTEM_EXT_B` 或刷机包，未上机验证。

## 工程内的独立入口已通过

正式配方已落在 [`src/system_recovery/imu_v336`](../src/system_recovery/imu_v336/README.md)。以下是实际通过的调用形式，从工程根目录运行；`<Windows SDK 目录>` 替换为本机 Android SDK，复跑请给一个**未使用过**的 `--run-id`：

```powershell
python -B src/system_recovery/imu_v336/build.py --sdk-root '<Windows SDK 目录>' --run-id canonical-20261219-e6c1
```

该次工程入口干净构建退出 `0`，四项配方检查通过。[本次产物](../out/system_recovery/imu_v336/canonical-20261219-e6c1/libvrx_meta_imu.so) 仍是 **226,560 字节**、SHA-256 `5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff`；[回执](../out/system_recovery/imu_v336/canonical-20261219-e6c1/result.json) 是 `component_byte_match`、`exact_b: true`、`deployable: false`。匹配对象仍是手动 B 槽备份里该库的已登记哈希，不使用回读或历史库作为构建输入。此入口没有构建服务 EXE、相机服务或完整分区，也未做真机功能测试。
