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
