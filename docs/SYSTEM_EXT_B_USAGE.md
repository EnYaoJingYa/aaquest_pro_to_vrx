# SYSTEM_EXT_B 的离线装配

[装配配方](../recipes/images/system_ext_b/build_system_ext_b.py)使用 [V2 至 V4 的配方](../recipes/images/system_ext_b/replay_base.py)从原厂 Quest Pro v74 的 `quest_system_ext.img` 起步。VRX 1154 的 `vrx_system_ext_b.img` 提供原厂 VNDK 30 声明和工程成员。校准来自已锁定的本机 persist。历史目录只用于独立追溯。写入器不打开任何历史镜像或手动回读。

## 装配进度

| PoseGateway 来源 | SYSTEM_EXT_B 输出目录 | 验证进度 |
| --- | --- | --- |
| 历史授权预构建 APK | `source-a1`、`source-a2` | 两份整图均通过独立验收，与手动回读逐字节一致 |
| V32 源码构建 | `source-v32-a`、`source-v32-b` | 两次生成的 APK 逐字节一致，60 项成员已通过 `collect`。上轮中断时两张镜像均未完成，整图待重验 |

## V32 源码装配

在[工程根目录](../README.md)运行，使用项目内的 Android SDK。统一入口会构建依赖，包括 `pose-gateway-v32`，并将运行名传给装配器。以下为新运行示例。

```powershell
$sdk = (Resolve-Path .\toolchain\local\android-sdk).Path
.\toolchain\local\python310\python.exe -I -B tools/build_sources.py --lanes system-ext-b --run-name ext-fresh-01 --sdk-root $sdk
```

上轮直接装配时复用[两组已有组件](SYSTEM_EXT_B_MEMBERS.md)，分别用 `--pose-run` 指定各自的源码 APK 运行名。以下记录当时的命令，复跑须使用未占用的输出目录。

```powershell
python -I -B -u recipes/images/system_ext_b/build_system_ext_b.py --run ext-b-a2 --earlier verify-all-a3 --camera cam-b-1 --art out/system_art/oculus-a2 --pose-run pose32-check-a --sdk-root $sdk --output out/system_ext_b/source-v32-a
python -I -B -u recipes/images/system_ext_b/build_system_ext_b.py --run ext-b-a3 --earlier verify-src-a2 --camera cam-b-2 --art out/system_art/oculus-b2 --pose-run pose32-check-b --sdk-root $sdk --output out/system_ext_b/source-v32-b
```

## 写入规则

1. `collect` 核对 60 个最终文件的路径与 SHA-256。新增或内容变化的 59 个文件中，58 个来自源码生成或按配方提取的原厂成员，另一个是本次由源码生成的 `PoseGateway.apk`。第 60 个文件 `oculus-system-services.vdex` 重新生成后与原厂内容一致，只有安装时间字段改变。
2. 新建权限受限的临时目录，从锁定输入复现 V2、V3、V4，逐步核对整图及 `e2fsck -fn`。对 `mrsystemservice` 和 `libcmsservice-headset.so` 按等长规则写入。删除 OSUpdater 前只摘除其对 5497、246496、246497、246498 四个共享页的引用。
3. [布局锁](../recipes/images/system_ext_b/layout.lock.json)记录 146 份历史构建回执的命令身份、文件操作次序和分配范围。历史 V289、V363、V365 的生成回执和当时文件系统元数据用于确定布局。现机判定单独取自 12 月 18 日手动回读。第 2、3 步是从第 1 步另起的分支，写入器只保留这些条目的临时占位操作，不继承两个分支的 SELinux 文件。第 4 步同样从第 1 步取底板。父版本判定和检查点的复核详见[历史对证](SYSTEM_EXT_HISTORY.md)。
4. 使用锁定的 `debugfs` 根据计划临时保留空闲块，再按顺序释放给真正的文件系统分配器。空闲页上仍可见的[十个旧成员](SYSTEM_EXT_HISTORY.md#earlier-sources)都在当次构建从源码和原厂输入重建。只有目录项会留下影响且数据完全被覆盖的写入，才使用空文件过渡。装配结束前移除所有过渡项并解除临时保留。
5. 写入器将原来的多次工具调用合并执行。为保留历史超级块记录，按原装配记录设置关闭时间 1797529021，并将合并写入后的累计写入量恢复到原来记录的 234265 KiB。该字段是文件系统记账值。检查所有成员、整图哈希和文件系统后才保留正式输出与回执，临时工作目录随即删除。

## 源码整图验收（待执行）

两份新镜像及各自的 `result.json` 齐备后，再按[验收规则](#acceptance)执行以下检查。

```powershell
python -I -B tools/audit_system_trees.py system_ext_b --check-baseline
python -I -B tools/verify_b_image_pair.py system_ext_b out/system_ext_b/source-v32-a out/system_ext_b/source-v32-b
```

手动回读锚点为 `super.img` 内从 1,846,542,336 字节处开始的 1,357,778,944 字节线性范围。只读检查包含全树的权限、扩展属性、链接、时间、共享块逻辑所有者及分区尾部。离线验收不涵盖刷写、启动或实机功能。

## 历史回执与命令（预构建 APK）

[原双份整图结果](B_SLOT_VERIFICATION_STATUS.md)对应下列旧命令。`$pose` 指向当时获准的预构建 APK，后续已逐字节归入 Git 忽略的本地输入区。旧版装配参数 `--pose-apk` 仅供追溯，当前装配器要求 `--pose-run`。

```powershell
python -I -B -u recipes/images/system_ext_b/build_system_ext_b.py --run ext-b-a2 --earlier verify-all-a3 --camera cam-b-1 --art out/system_art/oculus-a2 --pose-apk $pose --sdk-root $sdk --output out/system_ext_b/source-a1
python -I -B -u recipes/images/system_ext_b/build_system_ext_b.py --run ext-b-a3 --earlier verify-src-a2 --camera cam-b-2 --art out/system_art/oculus-b2 --pose-apk $pose --sdk-root $sdk --output out/system_ext_b/source-a2
```

```powershell
python -I -B tools/audit_system_trees.py system_ext_b --check-baseline
python -I -B tools/verify_b_image_pair.py system_ext_b out/system_ext_b/source-a1 out/system_ext_b/source-a2
```

<a id="acceptance"></a>

## 整图验收要求

当前批次与历史批次的结论见 [B 槽验收记录](B_SLOT_VERIFICATION_STATUS.md)。[旧预检](SYSTEM_EXT_B_STAGING_VALIDATION.md)及 `manifests/system-ext-b-staging.json` 只反映早期组件范围。正式写入计划见 [layout.lock.json](../recipes/images/system_ext_b/layout.lock.json)。

### 基准及 APK 的纳入规则

- **构建底图：** 只用工程锁定的 Quest Pro v74 原厂 `SYSTEM_EXT`、获准的输入和可复跑生成规则。原厂底图、历史派生镜像、手动回读都不改；历史成品和手动回读不作为构建输入。
- **对照基准：** 以 2026-12-18 手动回读的 `SYSTEM_EXT_B` 基础分区为验收参考，不等同合并后的运行态。先用原 SHA-256 固定基准身份，再单独记录新整图和该参考的 SHA-256 是否一致；无论是否相同，均须完成下面的结构、元数据和正式完整性验收。
- **APK 身份。** 目标路径为 `/app/VrxPoseGatewayV7/PoseGateway.apk`，大小为 **1,213,002 字节**，SHA-256 为 `7355d76c25c7eb1a8ab3d4d0c755ad5c9e6d89dfded32b4e2451fab5cdb2f717`。历史授权预构建 APK 和两份源码 APK 均匹配该身份。原厂缺该父目录，目标需添加 `0:0`、`0755` 的父目录并保留唯一 APK 成员。文件自身的元数据仍须独立核验。
- **来源核对。** 历史批次按原字节使用获准的预构建 APK，未修改或重签，单列为预构建输入。当前装配命令用 `--pose-run` 指向源码构建回执，核对源码摘要、版本、签名验证结果和 APK 内容。不得从 B 槽回读提取 APK 作输入。

### 必须通过的三项检查

1. **完整差分和文件树匹配。** 装配前独立核对原厂底图到目标的完整新增、替换、删除和元数据变更。实际组装后，对照 B 槽完整文件树，包括 `PoseGateway.apk`：路径不能多或少，文件类型必须一致；逐一比较常规文件的大小和完整 SHA-256、符号链接目标、硬链接关系、文件权限及 UID/GID，并验证要求保留的时间字段、标签和扩展属性。对不透明元数据只接受获准验证器提供的等同性证据，不展示、猜填或放宽值。无法核验的项算缺口，不算通过。
2. **两次全新独立构建一致。** 固定同一套输入、工具版本、生成规则、分区边界和装配要求，在两个干净输出目录分别实际生成完整镜像。第二次不得复制第一次镜像或复用旧输出。两份新镜像的大小与完整 SHA-256 必须一致，并且实际布局、格式和容量符合目标。两次构建一致只证明可重复，不能替代文件树比对。
3. **按正常完整性要求验收。** 保留原厂底图所需的共享块、链接及元数据语义，核对文件系统结构、分区大小与边界，通过适用的正式完整性验证。单独核验 ext4 共享块布局：已知原厂和 B 槽基准均为 326,237 个 4,096 字节块且启用 `shared_blocks`；新镜像必须保留该几何及其余成员的共享块引用关系，不能只查标志位，也不要求沿用原物理块号。共享引用或空闲计数若有差异，须由已核验的差分解释；不以计数相等代替普通文件树和引用关系对照。不通过就明确报错，不禁用保护、不回填旧包或回读，也不生成预览替代整图。

### 回执与放行

- **构建回执**分别绑定两次运行的锁定输入、工具及规则、运行身份、退出结果、对应的新镜像路径、大小及完整哈希。
- **区分两类整图回执。** 历史回执为 `source_file_count=59`，`prebuilt` 记录 APK 路径和摘要。源码整图回执须为 `source_file_count=60`、`prebuilt={}`，`pose_sha256` 匹配上述摘要，`pose_run` 分别对应两次独立运行。[双份验证器](../tools/verify_b_image_pair.py)拒绝混用两类回执或复用同一源码运行名。
- **参考锚点**单独绑定原厂底图和手动 B 槽基准的身份、范围及校验摘要。组件构建回执、单文件 B 槽回执和整图回执不能互相替代。
- **整图验收回执**绑定新镜像及参考锚点，确认完整树包含来源和内容均已核实的 APK，其他全树及元数据无未解释差异、两次完整构建一致，且正常完整性验证通过。缺完整差分、可复跑输入、受保护元数据证明或整图回执时，不得标为可交付。
- 整图通过也只表示本轮离线验收通过；不代表已刷机或完成实机功能测试，不据此自动刷写设备。

### 手柄功能验收

- **实机验证独立进行。** 无论 APK 来源如何，均须验证 APK 和原生 scaffold 能否正常加载，并检查配对、位姿、按键、摇杆与震动。
- **后续如获准实机验收，** 先确认没有用户数据区的残留版本掩盖 APK 缺席，再分别记录左右手柄的位姿、扳机、握压、按键、摇杆轴、震动和断线重连。未验的项目明确标记；本轮未操作设备。
