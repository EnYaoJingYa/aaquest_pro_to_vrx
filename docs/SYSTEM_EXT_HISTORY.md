# SYSTEM_EXT B 槽装配历史对证

`tools/audit_system_ext_lineage.py` 独立审计 `recipes/images/system_ext_b/layout.lock.json`，只向标准输出写 JSON。失败时把原因写到标准错误并以非零状态退出。它不接入构建，不执行历史脚本、debugfs 或装配，不生成镜像，也不访问设备。历史文件仅用于核对来源。结果限于离线历史证据，不能作为现机或新构建产物的验收结果。

## 运行

从项目根目录执行。单元测试全部使用内存样例，可在没有历史文件和 ext4 读库时运行。

```powershell
python -I -B tests/test_system_ext_lineage.py -v
python -I -B tools/audit_system_ext_lineage.py
python -I -B tools/audit_system_ext_lineage.py --details
python -I -B tools/audit_system_ext_lineage.py --check-layout
```

| 选项 | 读取范围及结果 |
| --- | --- |
| 默认 | 仅锁、相关历史 Python 源码、构建回执和 debugfs 命令文件。整图 SHA 来自回执。 |
| `--details` | 在 JSON 的 `history` 中列出每步的名称、整图 SHA、命令 LF SHA、回执前序和复制来源及各自的 SHA。可与其他选项组合。 |
| `--check-layout` | 使用项目内 `toolchain/local/python-ext4` 只读打开第 84、147、148 步的历史镜像，核对文件系统元数据和残留块。 |
| `--hash-members` | 包含布局查询，再对这三份历史中跟踪的文件逐个流式计算内容 SHA。 |
| `--hash-images` | 包含布局查询，额外流式重算三份历史整图的 SHA-256。只有显式指定才读取整图。成员哈希可另外开启。 |

没有镜像时仍可做默认文本审计。指定的证据缺失、同名历史目录存在多份、父链断开或锁与证据不符都会报错。校验器不会从工作区其他位置寻找替代输入。

## 从回执确定顺序

从 `offline_vrx_full_candidate_system_ext_v365_20261218` 和 V365 的固定 SHA 倒查。只在 `../`、`../history/probe/`、`../history/offline/` 下查找指定名称的回执，目录名由历史引用给出。核对 `system_ext_b`、镜像名、分区大小和每一条 SHA 链接。第 23 步取 `partitions.system_ext` 及其 `changed_files`，忽略同一回执内的其他分区。

- 起点 `probe_usb_v4` 的 SHA-256 为 `0a08731fc7317ff6b3b2c2f243cf60fe47764a35380e9c55387bbee5e588b525`。
- 锁顺序为 1、2、3、4、7 至 148，共 146 步。末步 V365 的 SHA-256 为 `ab1fcbb19d96de4d52d656e2183a2771a9d9e29e47c61896bf0d7c41d96241f4`。
- 回执优先使用 `assembly_parent_sha256`，字段缺失才取 `previous_sha256`。目录优先取 `assembly_parent_build`，否则取 `previous_image` 的目录。第 35、36、43 步尤其需要区分装配来源与回退引用。
- 九份与复制来源、原位修改和末步相关的历史 Python 脚本用审阅过的 LF SHA 固定。脚本发生变化时应重新阅读相应语句。工具不导入这些文件。

**锁顺序和实际复制来源有三处差异。** `--details` 分别用 `receipt_parent` 和 `copy_parent` 展示。以下步号指锁的 `step`，与 ROM 版本号分开。

| 步 | 回执前序 | 实际复制来源 | 源码依据 |
| --- | --- | --- | --- |
| 3 | 2 | 1 | `../build_vrx_spaces_policy.py` 的 `BASE` 是 XRCB，复制 `original`。传入的 `previous` 用于回退与差异比较。 |
| 4 | 3 | 1 | `../build_vrx_hardware_features.py` 从 XRCB 读取 `source` 并复制。回执的 `files` 也从 XRCB 继承。 |
| 7 | 6 | 4 | `../build_vrx_powerstate_hal.py` 从硬件特征版 `BASE` 取得并复制 `original`。第 6、5 步只检查回退引用和 SHA，不引入它们的命令或成员。 |

因此第 2、3 步仍须逐条核对，但它们写入的 SELinux 文件不会随第 4 步继承到第 84 步。只顺序应用每条命令会误判 `system_ext_mac_permissions.xml` 和 `system_ext_seapp_contexts` 的来源。

## 命令和成员

第 37、38 步读取 `debugfs.txt`，其他步读取 `system_ext.debugfs.txt`。只把 CRLF 转成 LF，保留末尾换行和原始命令顺序，对整个文件计算 SHA-256。解析时将 `cd` 和随后的相对 `write` 合成目标路径，并检查每次创建后的 uid、gid、mode 和 SELinux 属性命令。未知命令或缺行会失败。

| 锁记号 | 次数 | 核对方式 |
| --- | ---: | --- |
| `d/路径` | 9 | 创建目录。目录有 inode 和块记录，无文件 SHA。 |
| `+/路径` | 58 | 最终仍使用这次写入的分配。若以后有原位改写，采用改写后的内容 SHA。 |
| `-/路径` | 287 | 按原顺序删除文件，包括先删后写。 |
| `r/路径` | 3 | 按原顺序删除目录。 |
| `~/路径` | 246 | 临时写入，后续被覆盖或随分支结束。终态不需要保留它的旧内容。 |
| `Vxxx/路径` | 10 | 已被替换，但仍有块留在终态空闲区。版本号由写入阶段名提取，`members` 中用版本号作键。旧内容需由对应源码配方生成。 |

共 613 条操作，`members` 恰有 77 项。第 27 步从 `changed_file` 和 `adapted_service_sha256` 取证。第 68、81 步原位更新 `/bin/trackingservice`，保留第 64 步的分配。第 72 步的 `/lib64/libcmsservice-headset.so` 和第 81 步的 `/bin/mrsystemservice` 沿用原有 inode，单列在 `inplace`。第 85 步原位修改的 `/etc/build.prop` 后续又被替换。这些操作不会凭空增加 debugfs 写入行。

`lock_metadata_only` 表示通过封闭字段、类型和取值检查。路径及操作必须与脚本匹配，摘要与回执或脚本对应。成员只允许时间戳、gid、八进制模式、SELinux 类型、inode、物理区间和文件 SHA。每个区间是受限的两个正整数，分别表示起始块和块数。重复 JSON 键、额外字段、任意字节数组及嵌入载荷不符合结构。锁没有直接存放镜像字节。默认模式只检查物理字段的格式、范围和同时存活成员间的冲突，具体数值可用布局查询对证。

## 三个历史检查点

| 步 | 历史版本 | 超级块写入时间（Unix 秒） | 累计写入 KiB | 当时可核对的锁内成员 | 当时仍在用的 `~` 写入 |
| --- | --- | ---: | ---: | ---: | ---: |
| 84 | V289 | 1797171461 | 154373 | 51 | 6 |
| 147 | V363 | 1797527145 | 233333 | 64 | 3 |
| 148 | V365 | 1797529021 | 234265 | 67 | 0 |

布局查询按当时仍存活的写入核对 inode 号、mtime、所有者、模式、SELinux 标签、extent、分配位图和删除结果。数据区间按逻辑顺序排列，外部 extent 索引块追加在后面。`/lib64` 的扩展块是 326062。同一成员可在多个检查点出现，三份历史共核对 182 次锁内成员元数据。

对第 84、147 步还在用、到第 148 步已被替换的分配，查询终态块位图并逐块比较仍空闲的部分。下表中的数量指终态仍空闲且原内容相同的块，不能把整段旧分配都当成残留。

| 旧版本 | 写入步 | 成员 | 数据块 | 索引块 |
| --- | ---: | --- | ---: | ---: |
| V217 | 29 | `/etc/init/vrx-controller-scaffold.rc` | 1 | 0 |
| V234 | 40 | `/etc/init/vrx-usb-diagnostic.rc` | 1 | 0 |
| V260 | 63 | `/bin/vrx-meta-camera-service` | 25 | 0 |
| V275 | 74 | `/bin/vrx-charger` | 62 | 0 |
| V282 | 78 | `/lib64/libmrengine.so` | 1 | 0 |
| V283 | 79 | `/bin/vrx-controller-scaffold` | 51 | 1 |
| V284 | 80 | `/etc/selinux/system_ext_sepolicy.cil` | 5 | 1 |
| V286 | 82 | `/lib64/libvrx_meta_camera_backend.so` | 118 | 0 |
| V288 | 83 | `/lib64/libvrx_meta_imu.so` | 55 | 0 |
| V289 | 84 | `/bin/vrx-devicecert-unavailable` | 12 | 0 |
| 合计 | | | 331 | 2 |

这三份镜像能验证检查点上的分配和残留。更早已消失的临时写入依据脚本、回执与后续覆盖关系分类，无法据此逐步证明所有历史时刻的块内容。布局查询也不代替整图哈希或新镜像的构建验收。

<a id="earlier-sources"></a>

## V2 至 V4 和十个历史成员

离线重建的 10 个旧文件均匹配各自原构建的 SHA-256。表中列出前 12 位，完整值见各配方中的 `PINS`、`TARGETS` 和测试中的独立预期 `OUTPUTS`。这些版本用于复现旧写入释放后留下的内容，不会作为当前服务部署。

### 底板 V2 → V3 → V4

`recipes/images/system_ext_b/replay_base.py` 以 Quest Pro v74 的 `quest_system_ext.img`（`ff249729db14`）为唯一工作副本来源。VRX 1154 的 `vrx_system_ext_b.img`（`dac890fb7501`）只提供 V4 所需的 VNDK 30 声明。三步沿用同一副本，每步检查成员、写入命令、文件系统及阶段镜像哈希。

| 阶段 | 单项变化 | 阶段镜像 SHA-256 前缀 |
| --- | --- | --- |
| V2 | `/etc/build.prop` 中 `persist.sys.usb.config` 从 `none` 改为 `adb` | `f4fd9e5cd7ea` |
| V3 | composer 服务 RC 中 `ro.surface_flinger.has_writeback_dpu_cac` 从 1 改为 0 | `d83c78883252` |
| V4 | 在 `/etc/vintf/manifest.xml` 结束标签前插入唯一的 VNDK 30 声明 | `0a08731fc731` |

### 十个历史成员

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

### 源码锁与复用

以下均为 `src/system-ext/` 下各目录的 `sources.lock.json`。

- `controller_v283`（`ec59e7d0c21b`）锁定本地 8 项、复用 9 项，另从 V288 补入 3 个间接头文件。按两个版本的源码哈希记录，V275 与 V280 的状态流源码相同。在该源码上依次应用 Windows Codex 12 月 13 日的补丁 24710、24724，得到 `vrx_controller_state_stream.cpp`。本次实读 SHA-256 为 `f149013b87197a219da9c935e39890b26bccfa8dad5f47847be7ea0f622930b7`。
- `imu_v288`（`6f6646344817`）锁定本地 5 项、复用 10 项及 2 份 AIDL，另按 V286 锁取 `vrx_qvr_camera.h`。
- `camera_v286`（`e1455541828d`）锁定本地 18 项和 `camera_backend_build2/sources` 的 19 项，排除私有校准及姿态头文件。

V283 的 FMQ 和 V288 的 AIDL/FMQ 会将 `__FILE__` 诊断路径写入 ELF。两处 `-ffile-prefix-map` 是复现旧哈希所需的编译参数。旧目录名只用作映射目标，无需访问历史目录。

### 无设备复核

在项目根目录运行 `python -I -B recipes/images/system_ext_b/test_earlier_sources.py -v`。测试直接读取源码、锁和文本成员。编译器、分区读写及检查工具使用模拟调用，样本留在项目内的临时目录，覆盖哈希失败、路径越界、停止条件和异常清理。

从历史写入记录和分区空闲块分配可追到 331 个非零块所对应的旧版文件，另有 3 个目录或索引块。独立的整图验收会覆盖包含这些块在内的全部分区字节。
