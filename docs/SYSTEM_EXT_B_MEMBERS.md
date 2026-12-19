# SYSTEM_EXT_B 源码与整树核对

## V32 源码成员进度

[PoseGateway V32 构建配方](../src/system-ext/pose_gateway_v32/build_gateway.py)的两次运行 `pose32-check-a` 和 `pose32-check-b` 生成的 APK 逐字节一致，均匹配[锁定的 APK 身份](SYSTEM_EXT_B_USAGE.md#acceptance)。各自的 `pose-gateway.apk` 和 `receipt.json` 位于 `out/source_build/<运行名>/pose-gateway-v32/`。

[装配器](SYSTEM_EXT_B_USAGE.md)分别使用 `--pose-run pose32-check-a` 和 `--pose-run pose32-check-b`。含源码 APK 的 60 项已通过 `collect` 的路径和哈希检查。上轮中断时 `source-v32-a`、`source-v32-b` 均未完成，尚无这两张镜像的整图验收结果。

如需独立复核两组成员，可在成员验证器中用复数参数 `--pose-runs`。以下为复核命令，结果与装配前的 `collect` 分开记录。

```powershell
python -I -B tools/verify_system_ext_members.py ext-b-a2 ext-b-a3 --earlier-runs verify-all-a3 verify-src-a2 --pose-runs pose32-check-a pose32-check-b --camera-runs cam-b-1 cam-b-2 --art-runs out/system_art/oculus-a2 out/system_art/oculus-b2
```

## 历史成员回执（预构建 APK）

截至 2026-12-19，旧版 `source-a1`、`source-a2` 的两组 59 个源码或原厂派生成员均逐字节匹配 12 月 18 日手动回读 B 基础层。其中包括内容未变但重新编译的 Oculus VDEX。另核对 1 个授权预构建 `PoseGateway.apk`，共 60 个文件。两份[历史整图](B_SLOT_VERIFICATION_STATUS.md)均已通过验收。下文含 `--pose-apk` 的命令只用于复核这批历史结果。

## 当时的制作过程

按命令记录、实际建包脚本和回执定位改动。历史目录只用于追溯，以下构建入口无需访问历史脚本。

- Windows Codex《评估 Quest Pro 空间入口适配》对应 11 月 16 日会话。记录 41735、41792、41919、42011、43763、43770 对应 V051 的电源服务，两项构建开关是 `--mount-tracking` 和 `--dual-proximity`。48221 的 IMU 检测出现在后续版本。电源服务先链接 NDK 日志库，IAD 再使用平台日志库。V245 编译目录出现在诊断字符串内，通过编译器的路径映射复现。
- 同次历史记录 44280、44583 对应 V053 和 V054 的两段汇编。追踪配方在原厂文件上按阶段校验再应用，保留原来的调用结果。53881 创建 QXR 启动配置，54122 移除 `LD_LIBRARY_PATH`，`build_vrx_native_camera_validation.py` 随后给相机检查加上 `--native-configuration`。
- 12 月 13 日 Windows 历史中 985 对应 V234 USB 规则，14248 和 14276 对应 V262 的 DSP 模块，14565 对应 V263 的 CPU 分组，16212 对应 V267 的对象追踪分组。V268 佩戴触发来自 `build_vrx_imu_rewear_v268.py`。V288 使用 V287 功能差集和 VRX 1154 的无蜂窝声明，V302 追加 XRSP 处理。
- V274 的 CVP 策略由 Quest 平台和 VRX 供应商策略的 4 条及 11 条原规则派生。V284 的佩戴属性、V296 与 V299 的网关包名映射、V309 的缓存标签、V327 至 V362 的规则按源码顺序合入。相机 GPU 规则在 V357 加入一次。构建会重新计算 CIL 与原厂 32.0 映射的联合摘要。
- V365 的最后一步见 `build_vrx_full_package_v365.py`、`offline_vrx_full_candidate_system_ext_v365_20261218/build.json` 和 12 月 15 日开始的 Windows 会话记录 57984、58017。它从 V363 沿用已有 SYSTEM_EXT，只写相机后端、控制器和 `etc/build.prop`。从这个脚本单独起步会缺早期改动。旧 V365 镜像不参与本工程构建和基准验收。

## 历史构建入口

| 入口 | 文件数 | 来源 |
| --- | ---: | --- |
| [system-ext-native](../src/system-ext/native_services/build_native.py) | 16 | 5 个 C++ 可执行文件、3 个 RC、从本机锁定的 persist 与 vendor 生成的 IMU profile、原厂充电程序适配、VRX 原厂的 3 个 CVP 库、2 个 QXR 依赖及 XRCB 应用 |
| [system-ext-tracking](../src/system-ext/tracking/build_tracking.py) | 10 | Quest 原厂成员和汇编源码，覆盖追踪、内存服务、传感器变换、控制器发现、待机及开机显示 |
| [system-ext-config](../src/system-ext/config/build_config.py) | 19 | 启动脚本、属性、硬件声明、SELinux 上下文与策略、映射摘要。网关声明使用已锁定本地证书的公钥信息 |
| [system-ext-xrcb](../src/system-ext/xrcb_overlay/build_xrcb_overlay.py) | 1 | 从 Quest 原厂 framework-res 读取可见包清单，增加 XRCB 后用 aapt2 编译并用原本机 Android 调试身份签名，签名后校验完整 APK 哈希 |

使用本地 SDK 的 NDK 27.3.13750724、Build Tools 35.0.0、Android 32 与 JDK 17。XRCB 需要原来的用户目录下 `.android/debug.keystore`，缺少该身份时构建失败。私钥、校准值、生成的成员和镜像不进入 Git。除已授权的 PoseGateway 外，未从历史成品取用改版库或 APK。

在工程根目录使用两个未占用的运行名。下列为历史运行名，复跑需换名。

```powershell
$lanes = @('system-ext-native', 'system-ext-tracking', 'system-ext-config', 'system-ext-xrcb')
$androidSdk = (Resolve-Path 'toolchain/local/android-sdk').Path
python -I -B tools/build_sources.py --lanes $lanes --sdk-root $androidSdk --run-name ext-b-a2
python -I -B tools/build_sources.py --lanes $lanes --sdk-root $androidSdk --run-name ext-b-a3
python -I -B tools/verify_system_ext_members.py ext-b-a2 ext-b-a3
```

可在最后一条命令附加以下参数复核早期结果及唯一授权的 APK。验证器只读源文件和回读，拒绝同一输出文件冒充两次构建。

```powershell
python -I -B tools/verify_system_ext_members.py ext-b-a2 ext-b-a3 --earlier-run verify-all-a3 --pose-apk inputs/blobs/approved/offline_vrx_controller_pose_gateway_v32_20261217/candidate.v32-ring-window/pose-gateway.apk
```

早期 8 项含相机 RC、相机 profile、VINTF、MR 库、控制器、IMU 库、服务与 RC。

## 私有相机产物

[相机组合配方](../src/system-ext/camera_backend_build2/build_factory_pair.py)从工程锁定的 VRX 1154 persist 读取两份工厂配置及相机 XML 的原始 inode 修改时间。两份输入摘要已与历史 Build2 回执核对。编译时在仅当前用户可访问的目录生成校准头与摘要，从锁定的原厂 SYSTEM、SYSTEM_EXT 和 GSI VNDK 分别取得 9、1、4 个链接依赖。服务只链接本次编出的后端。结束时删除临时目录，保留两个已验证的 ELF 及其回执，独立配方先在项目同级创建受限的 `aaquest_camera_<运行名>`，统一入口再将成品和原始回执移入项目的 `inputs/private/`。历史 `cam-b-1` 与 `cam-b-2` 已按这一位置复验。早期 `camera-test-a1` 与 `camera-test-a2` 使用不同版本的后端配方，仅作历史证据。

历史批次的第一个运行直接使用配方，第二个运行使用统一入口，分别在全新目录编译。复跑请更换未占用的运行名。

```powershell
python -I -B src/system-ext/camera_backend_build2/build_factory_pair.py --run-name cam-b-1
python -I -B tools/build_sources.py --lanes camera-from-persist --run-name cam-b-2
python -I -B tools/verify_system_ext_members.py ext-b-a2 ext-b-a3 --earlier-run verify-all-a3 --pose-apk inputs/blobs/approved/offline_vrx_controller_pose_gateway_v32_20261217/candidate.v32-ring-window/pose-gateway.apk --camera-runs cam-b-1 cam-b-2
```

验证器只读两个运行的权限、回执和内容，再对照同一手动 B 基础层。实测后端 601,824 字节，服务 102,448 字节，两次输出均匹配。未把相机成员纳入现成输入。

## 基准与缺口

[差分锁](../tests/v365/system_tree_delta.lock.json)只供验证。程序先核对手动回读的 super 元数据、分区长度和基础范围哈希，再对照文件内容、权限、所有者、扩展属性、四类时间、硬链接和共享块逻辑所有者。不读 COW 数据。

```powershell
python -I -B tools/audit_system_trees.py system_ext_b --check-baseline
python -I -B tools/audit_system_trees.py system_b --system-v2 out/system_v2/source-system-v2-exact-a4/system.v2.img --check-baseline
python -I -B -m unittest discover -s tests -p test_system_ext_members.py
```

- SYSTEM_EXT 原厂 1,225 个路径，B 有 1,258 个。新增 41 个路径（9 个目录、32 个普通文件），删除 8 个，修改 31 个（27 个普通文件内容变化、1 个文件只有时间变化、3 个目录元数据变化）。新增或内容变化共 59 个文件。其中 `oculus-system-services.art/odex` 已由原厂 dex2oat64 离线生成，另一个同名 VDEX 只有时间差异。V2 至 V6 的网关目录为空，只在 V7 放 APK。
- SYSTEM_EXT 的共享块组由 1,711 变为 1,708。删除 OSUpdater.odex 的 4 个引用后，3 组只剩单个所有者，剩余所有者关系无差异。空闲块由 986 变为 1,169。写入器在删除前先从该 inode 分离四个共享引用，保留原来仍有所有者的物理页。
- SYSTEM 对照工程重建的 V2。V149 在头显上编译 ART，V152 跨两张分区安装。分区分配记录见 `build_vrx_wm_size.py` 和 `probe_usb_vrx_display_query_v152/build.json`。SYSTEM 只改变 services.jar 和 5 个编译文件，其中 ethernet-service.vdex 只改变时间。V161 删除 watchdogd.rc。两端 9,878 组共享引用完全相同。
- 整图另用 `tools/audit_system_trees.py <分区名> --candidate <新镜像>` 核对整图哈希、整树、共享块和逐字节比较，文件系统另用 `e2fsck -fn`。基准差分与组件核对均无法证明实机功能。

## 历史双份成员核对（预构建 APK）

`oculus-a2` 与 `oculus-b2` 分别使用两次构建生成的 `services.jar`。两组在 Windows 本机运行锁定 Quest Pro v74 的 ARM64 `dex2oat64`，读取同版 boot image 与依赖。原命令里记录的临时目录仅用作模拟进程内的路径。

```powershell
python -I -B tools/verify_system_ext_members.py ext-b-a2 ext-b-a3 --earlier-runs verify-all-a3 verify-src-a2 --pose-apk inputs/blobs/approved/offline_vrx_controller_pose_gateway_v32_20261217/candidate.v32-ring-window/pose-gateway.apk --camera-runs cam-b-1 cam-b-2 --art-runs out/system_art/oculus-a2 out/system_art/oculus-b2
```

旧回执中 `matches_both_runs_and_readback` 为 59，`distinct_paths` 为 60。V2 至 V4 的底板写入和 10 个旧版本的生成规则详见[历史源码证据](SYSTEM_EXT_HISTORY.md#earlier-sources)。
