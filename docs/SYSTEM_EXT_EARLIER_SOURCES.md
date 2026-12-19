# SYSTEM_EXT B 槽历史源码证据

离线重建的 10 个旧文件均匹配各自原构建的 SHA-256。表中列出前 12 位，完整值见各配方中的 `PINS`、`TARGETS` 和测试中的独立预期 `OUTPUTS`。这些版本用于复现旧写入释放后留下的内容，不会作为当前服务部署。

## 底板 V2 → V3 → V4

`recipes/images/system_ext_b/replay_base.py` 以 Quest Pro v74 的 `quest_system_ext.img`（`ff249729db14`）为唯一工作副本来源。VRX 1154 的 `vrx_system_ext_b.img`（`dac890fb7501`）只提供 V4 所需的 VNDK 30 声明。三步沿用同一副本，每步检查成员、写入命令、文件系统及阶段镜像哈希。

| 阶段 | 单项变化 | 阶段镜像 SHA-256 前缀 |
| --- | --- | --- |
| V2 | `/etc/build.prop` 中 `persist.sys.usb.config` 从 `none` 改为 `adb` | `f4fd9e5cd7ea` |
| V3 | composer 服务 RC 中 `ro.surface_flinger.has_writeback_dpu_cac` 从 1 改为 0 | `d83c78883252` |
| V4 | 在 `/etc/vintf/manifest.xml` 结束标签前插入唯一的 VNDK 30 声明 | `0a08731fc731` |

## 十个历史成员

| 版本 | 来源及与后续版本的区别 | 成员 SHA-256 前缀 |
| --- | --- | --- |
| V217 | `vrx_controller_unavailable.rc` 原文 | `16872ea22712` |
| V234 | `config.USB` 原文 | `9bb4d7f0c9ec` |
| V260 | V286 当时沿用的相机服务，和 V286 后端配对链接 | `f360abcda3c9` |
| V275 | Quest v74 的 `/system/bin/charger`，仅改旋转指令 | `302e5c31146d` |
| V282 | `libmrengine.so` 在 `labels4` 停止 | `eca09af0e46b` |
| V283 | 控制器 5 个编译单元，含还原的状态流源码 | `ee723f314ee8` |
| V284 | `system_ext_sepolicy.cil` 使用 `stop_at_v284=True` | `361074f2ab31` |
| V286 | 相机后端仅链接前 15 个 C++ 单元及汇编桥 | `cb9c68f5c3b6` |
| V288 | IMU 旧源码和时钟回退目录源码，7 个 C++ 单元及 V1 AIDL | `d445f38b2eac` |
| V289 | 从后续 devicecert 源码还原旧版不支持命令的应答布局，源码哈希前缀 `d3fc30b129e9` | `fe4c73d14a2d` |

`earlier_members.py` 负责 V217、V234、V275、V282、V284、V289。`earlier_motion.py` 负责 V283、V288。`src/system-ext/camera_v286/build_earlier_camera.py` 负责 V286、V260。

## 源码锁与复用

以下均为 `src/system-ext/` 下各目录的 `sources.lock.json`。

- `controller_v283`（`ec59e7d0c21b`）锁定本地 8 项、复用 9 项，另从 V288 补入 3 个间接头文件。按两个版本的源码哈希记录，V275 与 V280 的状态流源码相同。在该源码上依次应用 Windows Codex 12 月 13 日的补丁 24710、24724，得到 `vrx_controller_state_stream.cpp`。本次实读 SHA-256 为 `f149013b87197a219da9c935e39890b26bccfa8dad5f47847be7ea0f622930b7`。
- `imu_v288`（`6f6646344817`）锁定本地 5 项、复用 10 项及 2 份 AIDL，另按 V286 锁取 `vrx_qvr_camera.h`。
- `camera_v286`（`e1455541828d`）锁定本地 18 项和 `camera_backend_build2/sources` 的 19 项，排除私有校准及姿态头文件。

V283 的 FMQ 和 V288 的 AIDL/FMQ 会将 `__FILE__` 诊断路径写入 ELF。两处 `-ffile-prefix-map` 是复现旧哈希所需的编译参数。旧目录名只用作映射目标，无需访问历史目录。

## 无设备复核

在项目根目录运行 `python -I -B recipes/images/system_ext_b/test_earlier_sources.py -v`。测试直接读取源码、锁和文本成员。编译器、分区读写及检查工具使用模拟调用，样本留在项目内的临时目录，覆盖哈希失败、路径越界、停止条件和异常清理。

从历史写入记录和分区空闲块分配可追到 331 个非零块所对应的旧版文件，另有 3 个目录或索引块。独立的整图验收会覆盖包含这些块在内的全部分区字节。
