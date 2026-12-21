# 五套系统的原厂文件与研究资料

在本机打开 [INDEX.html](local/INDEX.html)，按设备、类型、路径或 SHA-256 检索。原厂文件保存在 inputs，历史研究保存在 reference/local。历史条目与原厂普通文件的大小和摘要一致时，索引链接打开 inputs 中的原件。页面完全离线，重新放置整个项目后相对链接仍然有效。原件、工具链和设备私有资料见[输入说明](../inputs/README.md)。

| 系统 | 原厂包与工作分区 | 固件和拆包资料 | 展开的文件 | 旧分析 |
| --- | --- | --- | --- | --- |
| Quest 2 v74 · 51421800165500150 | [hollywood](../inputs/quest2_v74/) | [OTA](../inputs/quest2_v74/original/ota/) · [固件](../inputs/quest2_v74/partitions/) | [文件树](../inputs/quest2_v74/filesystem/) · [清单](local/quest2_v74/inventory/) | [原厂核对](../docs/architecture/07-review.md) |
| Quest 3 v74 · 50709660195100510 | [eureka](../inputs/quest3_v74/) | [OTA](../inputs/quest3_v74/original/ota/) · [固件](../inputs/quest3_v74/partitions/) | [文件树](../inputs/quest3_v74/filesystem/) · [清单](local/quest3_v74/inventory/) | [逆向](local/quest3_v74/reverse/) |
| Quest Pro v74 · 50658080129300330 | [seacliff](../inputs/quest_pro_v74/) | [OTA](../inputs/quest_pro_v74/original/ota/) · [固件](../inputs/quest_pro_v74/partitions/) | [文件树](../inputs/quest_pro_v74/filesystem/) · [清单](local/quest_pro_v74/inventory/) | [逆向](local/quest_pro_v74/reverse/) |
| Lenovo VRX 1154 · 2026-11-16 原始回读 | [原始 super 和 20 份直用分区](../inputs/vrx_1154/partitions/) · [B 基础层](../inputs/vrx_1154/) | [固件](../inputs/vrx_1154/partitions/) · [GPT 和 rawprogram](../inputs/vrx_1154/partitions/layout/) | [文件树](../inputs/vrx_1154/filesystem/) · [清单](local/vrx_1154/inventory/) | [逆向](local/vrx_1154/reverse/) |
| Lenovo VRX S1188 · 调试参考 | [原始回读](../inputs/vrx_1188/original/) | [固件](../inputs/vrx_1188/partitions/) | [文件树](../inputs/vrx_1188/filesystem/) · [清单](local/vrx_1188/inventory/) | 不参与默认构建 |

## 原厂展开结果

| 系统 | 文件树数 | 普通文件 | 普通文件字节数 | 软链接记录 |
| --- | ---: | ---: | ---: | ---: |
| Quest 2 | 6 | 4,482 | 2,920,085,009 | 501 |
| Quest 3 | 8 | 5,107 | 3,373,825,237 | 483 |
| Quest Pro | 6 | 4,547 | 3,310,025,745 | 498 |
| VRX S1154 | 5 | 8,527 | 5,253,366,599 | 696 |
| VRX S1188 | 5 | 8,783 | 6,309,007,785 | 698 |
| 合计 | 30 | 31,446 | 21,166,310,375 | 2,876 |

普通文件字节数按路径累计，包含共享块对应的文件和另行展开的 XR 包内容。三个 Quest v74 样本中的 `odm/apex/com.meta.xr.apex` 摘要相同。VRX 的 `product` 中有 7 个仅大小写不同的重名项，可查 [product 清单](local/vrx_1154/inventory/product.json) 的 `path` 和 `local`。

## 查找某个文件

- 例如查 Quest Pro 的系统服务，打开 [system/system/framework](../inputs/quest_pro_v74/filesystem/system/system/framework/)。每套系统展开 `system`、`system_ext`、`product`、`vendor` 和 `odm`。Quest 3 另展开两个内核模块分区。Quest 的 XR 包分别保留 [Quest 2 payload](../inputs/quest2_v74/partitions/apex/com.meta.xr/)、[Quest 3 payload](../inputs/quest3_v74/partitions/apex/com.meta.xr/) 和 [Quest Pro payload](../inputs/quest_pro_v74/partitions/apex/com.meta.xr/)，展开内容在各自文件树的 `com.meta.xr/`。
- Windows 目录保存普通文件的实际字节。原始 Linux 路径、inode、权限、用户组、修改时间、扩展属性和软链接目标保存在每个分区的 JSON 清单中。不会把设备软链接映射为本机链接。大小写冲突、保留名等通过可追溯的本地名称保存。
- [跨系统对照](local/comparison/reverse/)和[版本待核](local/unconfirmed/reverse/)与确认来源的逆向成果分开。历史文件在 `reverse/` 后保留原工作区相对路径，包括 Ghidra 项目、JADX、smali、反汇编、ELF 和分析脚本。索引对至少 128 字节且大小、SHA-256 均相同的原厂普通文件提供原件链接。历史副本保留在本地，资料完整性检查仍核对历史副本。
- [ROM 选择清单](../manifests/research-rom.json)和[工作区选择清单](../manifests/research-workspace.json)逐组记录纳入理由和排除项。目录中的临时编译产物、日志和个人数据不归档。旧分析只作为研究记录，禁止引用为装配输入。不要执行来源未核实的脚本。
- VRX S1154 展开 B 基础层，S1188 展开 A 基础层。原厂资料库不合并 COW，不收录设备密钥和个人数据。

## 历史资料范围

ROM 目录选取 939 组，涉及 50,522 个文件。其他工作区选取 95 组，涉及 916 个文件。共 51,438 个历史文件，按路径累计 6,351,990,748 字节。旧目录中两份原厂 APK 的 PKCS#12 资源另存于[本机私有目录](../inputs/README.md)，不进入历史索引。

## 迁移与重新核对

Git 保存提取代码、选择规则和[资料锁](../manifests/references.lock.json)。`reference/local/` 是须单独保存的本地实物资料，包含不可从原厂包重新推导的人工分析。仅克隆 Git 不能恢复这些成果。请连同 `inputs/` 和本地工具链在获授权的机器间安全迁移。完成首次归档后，检索和以下校验均在项目内运行，不需要原工作区目录。

```powershell
.\toolchain\local\python310\python.exe -I -B tools/index_reference.py
.\toolchain\local\python310\python.exe -I -B tools/index_reference.py --check-files --no-html
.\toolchain\local\python310\python.exe -I -B tools/collect_research.py --verify
.\toolchain\local\python310\python.exe -I -B tools/archive_vrx_firmware.py
```

第一条比对清单和资料锁，重建离线页。第二条额外读取所有已索引的实际文件并核对大小和 SHA-256，耗时较长。第三、四条分别单独核对历史资料和 VRX 补充固件。私有分区在[独立流程](../inputs/README.md)中检查。

## 从原件再次展开

原件布局见[输入说明](../inputs/README.md)。先准备对应 OTA、VRX 原厂分区和 Quest Pro 的五张动态分区。Quest 2 使用[独立来源锁](../manifests/quest2-reference.lock.json)，25 个分区单独登记。下列命令只操作本地资料，已有文件必须匹配。

```powershell
.\toolchain\local\python310\python.exe -I -B tools/materialize_quest_ota.py
.\toolchain\local\python310\python.exe -I -B tools/materialize_quest_ota.py --quest2
.\toolchain\local\python310\python.exe -I -B tools/extract_factory_tree.py
.\toolchain\local\python310\python.exe -I -B tools/extract_factory_tree.py --device vrx_1188
.\toolchain\local\python310\python.exe -I -B tools/extract_factory_tree.py --device quest3_v74 --partition odm_dlkm vendor_dlkm
.\toolchain\local\python310\python.exe -I -B tools/extract_factory_tree.py --device quest2_v74 quest3_v74 quest_pro_v74 --partition com.meta.xr
```

选择清单中的旧路径用于说明来源。旧串流分析中被选中的 513 个文件已逐项核对 SHA-256，现从项目内的 [工作区清单](local/research-workspace.json) 按 `local` 字段定位。旧目录已清理，日常使用请运行上面的校验命令。

以下是首次导入流程，仅适用于仍具有全部对应原始资料的环境。导入程序不移动旧文件，不覆盖不匹配的副本，不访问设备。

```powershell
.\toolchain\local\python310\python.exe -I -B tools/archive_vrx_firmware.py --import-stock
.\toolchain\local\python310\python.exe -I -B tools/collect_research.py --plan
.\toolchain\local\python310\python.exe -I -B tools/collect_research.py
.\toolchain\local\python310\python.exe -I -B tools/index_reference.py
```

每份 OTA 成员和分区见[Pro 与 Quest 3 清单](local/quest-ota-manifest.json)和 [Quest 2 清单](local/quest2_v74/ota.json)。历史散件的逐文件记录见 [ROM 清单](local/research-rom.json) 和[工作区清单](local/research-workspace.json)。资料锁覆盖清单摘要，只有首次建立且尚无锁文件时才可运行 `tools/index_reference.py --record`。
