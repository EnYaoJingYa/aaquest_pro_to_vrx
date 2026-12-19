# ODM_B 整图源码离线重建说明

在工程根目录执行：

`E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx\aaquest_pro_to_vrx`

## 已闭环范围

[构建配方](../recipes/images/odm_b/build_odm_b.py)从锁定 Lenovo VRX 1154
原厂 ODM、Quest Pro v74 原厂 ODM/VENDOR、VRX 工厂 `persist` 和收进仓库的
源码出发，重建 2026-12-18 B 槽 ODM 基础镜像：

- 文件：`out/odm_b/<run>/odm.img`
- 大小：**83,886,080 字节**
- SHA-256：`eeebc0c84703662648f1e67e7ac2425f333fd6e42d08563193d597f798422fb5`
- `e2fsck -fn`：退出码 `0`
- 整张镜像逐字节对上 2026-12-18 手动回读的 B 槽基础层

这只关闭 `ODM_B` 基础镜像；不包含 A 槽、`super.img`、完整 A/B 刷卡包、
设备写入或实机功能验证。

## 锁定输入

所有镜像输入都固定在被忽略的 `inputs/blobs/`，不进入 Git，也不从历史成品
当构建输入：

| 输入 | 用途 |
| --- | --- |
| `vrx_1154/vrx_odm_b.img` | V7 重格式化底板 |
| `quest_pro_v74/quest_odm.img` | 原厂 XR APEX、Composer 库、权限 XML 与线程策略 |
| `quest_pro_v74/quest_vendor.img` | Hexagon/DSP 原厂用户态库 |
| `quest_pro_v74/quest_system.img` | QVR 相机辅助/图标依赖的原始库 |
| `vrx_1154/vrx_persist.img` | 生成最终 QVR 头/相机工厂校准头 |
| `android_12l_gsi/gsi_vndk_v30.apex` | clocks HAL 与 SSC 温度服务链接输入 |
| `toolchains/aosp_vndk31_headers_2df3781.tar.gz` | HIDL/AIDL 公共头文件 |
| `rom_runtime_dev_keys/` | 最终 XR APEX 的确定性签名钥匙 |

## 源码闭包

最终留在镜像中的新增/改版成员都由仓库内源码或锁定原厂输入生成：

| 镜像成员 | 来源 | SHA-256 |
| --- | --- | --- |
| `/bin/hw/vrx-clocks-hal` | `src/odm/clocks` | `49094ba2…7f710` |
| `/bin/vrx-qvr-pose-probe` | `src/odm/qvr-pose-probe` + 工厂 `persist` | `0d8099f3…18c70` |
| `/bin/vrx-ssc-imu-temperature` | `src/odm/ssc-imu-temperature` | `0c8fc80d…14592` |
| `/bin/vrx-controller-session` | `src/odm/controller-session` | `426104b6…14cab` |
| `/bin/vrx-controller-head-helper` | `src/odm/build_head_helper.py` | `576efbfc…a745` |
| `/apex/com.meta.xr.apex` | `recipes/images/odm_apex` + `src/odm/xr_apex` | `afb5d246…53fb9` |
| `odm_sepolicy.cil` / 三个 contexts | `src/odm/policy` 与配方内逐阶段规则 | 最终 `6ff81fec…0e70b` 等 |
| Composer / DSP 用户态库 | 锁定 Quest 原厂 ODM/VENDOR 成员 | 配方逐项锁哈希 |

QVR pose probe 的工厂头由 `vrx_persist.img` 的
`/slam/xr_device_config.json` 和 `/slam/device_calibration.xml` 生成，不在 Git
保存设备专属校准副本。SSC 温度服务编译时用 `-ffile-prefix-map` 固定历史
生成源码路径字符串，避免主机临时目录名改变 ELF `.rodata`。

## 主链与布局重放

旧目录里的 `build.json` 中 `previous_image` 有时是回滚镜像，而不是构建父镜像。
例如 `probe_usb_clocks_hal_vrx` 实际从 `probe_usb_v10_power` 构建，但
`previous_image` 指向 `clock_tables_kgsl`；`platform_permissions` 实际从
`probe_usb_vrx_qvr_camera_planes` 构建，但回滚字段指向 `sensor_permissions`。
配方按脚本 `BASELINE/ODM_BASE`、inode 顺序、时间戳和块布局恢复真实有效主链，
不重放这些废弃分支。

字节一致的 ext4 需要恢复历史写入顺序。配方按源码规则重放：

1. 从原厂 VRX ODM 用固定 UUID/hash seed 和 V7 历史时间重建 64 MiB V7；
2. 在 V10 时间戳下扩容到 80 MiB；
3. 依次写入 clocks HAL、QVR、Composer、DSP、SSC IMU、session、helper、
   SELinux、VINTF、init RC 与 `build.prop` 的最终源码产物；
4. 用 5 个由源码阶梯生成的 APEX 稀疏布局（`v10`、`perf`、`scene`、`mesh`、
   `frame`）和最终 `optics` APEX 控制 ext4 块分配。

对于后来被覆盖、已不在最终树中的中间 QVR/RC/helper 版本，配方只用记录在
源码规则中的**文件长度和零块位置**生成临时布局载体，使 `debugfs` 的块分配
顺序与历史一致。这些载体随后被最终源码产物覆盖或删除；整树和整图哈希验收
保证最终镜像没有载体内容残留。历史镜像、历史 APEX 或历史可执行文件均没有
作为构建输入。

## 超级块记账锁

最终 ext4 主超级块固定以下历史记账字段：

- `s_mkfs_time = 1794845363`
- `s_lastcheck = 1794847788`
- `s_wtime = 1797444139`
- `s_kbytes_written = 940783`

`s_kbytes_written` 是累计写入记账，不改变文件树或块分配。重放把多次零块布局
完全相同的中间 APEX 重写合并为必要布局阶段，因此显式固定历史累计值；这与
固定 inode 时间戳一样，属于可追溯的确定性构建规则，不是从回读镜像复制数据。

## 运行

直接构建：

```powershell
python -I -B recipes/images/odm_b/build_odm_b.py `
  --source inputs/blobs/vrx_1154/vrx_odm_b.img `
  --quest-odm inputs/blobs/quest_pro_v74/quest_odm.img `
  --quest-vendor inputs/blobs/quest_pro_v74/quest_vendor.img `
  --quest-system inputs/blobs/quest_pro_v74/quest_system.img `
  --vrx-persist inputs/blobs/vrx_1154/vrx_persist.img `
  --vndk-apex inputs/blobs/android_12l_gsi/gsi_vndk_v30.apex `
  --headers inputs/blobs/toolchains/aosp_vndk31_headers_2df3781.tar.gz `
  --runtime-keys inputs/blobs/rom_runtime_dev_keys `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --sdk-root (Resolve-Path .\toolchain\local\android-sdk).Path `
  --output out/odm_b/check-a1
```

可选 `--reference <odm_b.img>` 只做整张比较，绝不参与构建。

统一入口：

```powershell
python -I -B tools/build_sources.py --lanes odm-b `
  --sdk-root (Resolve-Path .\toolchain\local\android-sdk).Path --run-name odm-b-check-a1
```

对 2026-12-18 手动回读的 B 槽基础范围做只读比较：

```powershell
python -I -B tools/verify_odm_b_readback.py `
  --candidate out/odm_b/check-a1/odm.img
```

该验证器只读 `super.img` 元数据和 `odm_b` 的 83,886,080 字节基础 extent，
读到 6,984 字节元数据，不读同名 COW 或运行态。

单元测试：

```powershell
python -I -B -m unittest discover -s recipes/images/odm_b -p "test_*.py" -v
```

## 验收边界

- 2026-12-19 离线验收：`out/odm_b/build-a1/odm.img` 与
  `out/odm_b/build-a2/odm.img` 为两次从不同 `out` 运行目录、不同组件输出目录
  独立构建的结果，均 83,886,080 字节、SHA-256
  `eeebc0c8…2fb5`，两者逐字节一致；两次 `e2fsck -fn` 均退出 `0`。
- `tools/verify_odm_b_readback.py` 只读 2026-12-18 手动回读 `super.img` 的
  6,984 字节元数据和 83,886,080 字节 `odm_b` 基础 extent，与候选逐字节一致；
  同名 COW 未读取。
- 已验证：所有组件源码哈希、中间策略/上下文哈希、整张 ext4 SHA-256、
  `e2fsck -fn`、两次独立源码构建一致、对 12 月 18 日手动 B 基础层的整图比较。
- 未验证：刷写、启动、COW 合并态、A 槽、`super.img`、完整 A/B 包以及双眼显示、
  透视、6DoF、手势、联想手柄等实机功能。

<a id="xr-apex"></a>

## XR APEX 独立复核

[构建器](../recipes/images/odm_apex/build_xr_apex.py)从锁定 Quest Pro v74 原厂
`quest_odm.img` 内的原始 `com.meta.xr.apex` 出发，使用收进
`src/odm/xr_apex/` 的 Python/AArch64 汇编源码规则重建 ODM 中的最终 XR APEX。

### 已闭环结果

- 文件：`out/odm_apex/<run>/com.meta.xr.apex`
- 大小：**72,380,744 字节**
- SHA-256：`afb5d246c900e68ac9ff12e24f78b0b0e982d31921c251d24f9b408e9e053fb9`
- 内部 ext4 payload 主体：71,303,168 字节，SHA-256
  `b55e38b5ca42cbac2a7df99f88b63fea72a108ab35b8c879ca1b2dfd314f4774`
- AVB 哈希树与 v3 APEX 签名验证通过
- `result.json` 记录全部阶段 body SHA、最终 APEX SHA 和输入未变更标志

这不是整张 `odm_b.img`，也不是刷机包。

### 输入

镜像输入保持在被忽略的 `inputs/blobs/`，不进入 Git：

| 输入 | SHA-256 | 用途 |
| --- | --- | --- |
| `inputs/blobs/quest_pro_v74/quest_odm.img` | `cdd0593c60aa8a204a27ef3d9a7cdd1baf3e68942230cd8b95d924e638661a7e` | 原始 APEX、VrDriver APK 与改装前两份 XR 库 |
| `inputs/blobs/vrx_1154/vrx_persist.img` | `163d60cc37470d5d2a8969fd17f8e7a06a0fb9c74b48863a9e3f42d87ee49c5b` | 联想工厂镜片/显示校准 |
| `inputs/blobs/rom_runtime_dev_keys/avb.pem` | `292ce2fd…be15` | APEX 内部 AVB 开发签名 |
| `inputs/blobs/rom_runtime_dev_keys/container.pk8` | `c0b22de4…ede0` | APEX 容器 v3 签名 |
| `inputs/blobs/rom_runtime_dev_keys/container.x509.pem` | `221ee7de…9e68` | APEX 容器签名证书 |

这些输入都是锁定原厂或 ROM 开发配置，不来自头显实时数据或历史成品 APEX。

### 源码阶梯

`result.json` 依次验证以下确定性阶段：

1. `v10`：从原厂 VrDriver APK 中原始 `libvrruntimeservice.so` 应用 V8/V9/V10
   运行时 profile 规则，重建 64 MiB payload 文件系统。
2. `perf`、`shader`：编译并注入 `vrx_performance_profile.S`，应用子采样着色器
   适配。
3. `scene`：filesystem 扩容到 68 MiB，修复私有 compositor 依赖并加入外置
   `libvrapiimpl.so`。
4. `ctrl`、`faceeye`、`mesh`：控制器模型回退、无 FaceEye 路径和 V016 前向镜片
   网格。
5. `frame`、`aperture`、`stage`：从同一 lens 基线分别重建三条历史诊断分支；
   最终主线走 `stage_preview`。
6. `sampled`、`native`：RGB 预览和 native stage capability 注入。
7. `projection`、`factory`：校准投影默认值、1520×1520 factory 显示 profile。
8. `optics`：V287 反查镜片网格 `4ed74d2f…80ac`。

`frame`/`aperture` 与 `stage` 是独立分叉，历史构建并非串行累加；构建器按真实
亲缘关系复制基线，所以每个中间 payload 主体 SHA 都能逐段命中历史值。最后仅签
一次，ZIP 条目时间固定为历史
`apex_payload=2026-12-13 21:28:54`、其余条目 `21:28:56`（本地记录格式），
对应 payload 时间为 `2026-12-13T13:28:51Z`。

### 运行

```powershell
python -I -B recipes/images/odm_apex/build_xr_apex.py `
  --quest-odm inputs/blobs/quest_pro_v74/quest_odm.img `
  --vrx-persist inputs/blobs/vrx_1154/vrx_persist.img `
  --runtime-keys inputs/blobs/rom_runtime_dev_keys `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --sdk-root (Resolve-Path .\toolchain\local\android-sdk).Path `
  --output out/odm_apex/check-a1
```

也可通过统一入口：

```powershell
python -I -B tools/build_sources.py --lanes odm-xr-apex `
  --sdk-root (Resolve-Path .\toolchain\local\android-sdk).Path --run-name odm-apex-check
```

整图配方以 `--layout-apexes` 额外生成 `v10`、`perf`、`scene`、`mesh`、`frame` 五种零块布局，用于还原 ext4 分配顺序。它们仅存在于被忽略的 `out/`，最终保留一次签名的 `optics` APEX。
