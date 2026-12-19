# 2026-12-18 手动回读验收基准

项目内固定位置为 `reference/local/acceptance/20261218/super.img`。该文件受现有 Git 忽略规则保护，仅供离线验收。不要把它列入配方、构建输入、发布包或原厂输入锁。移动工程时需连同被忽略的本地文件一起移动。单独克隆 Git 仓库不含镜像。

| 项目 | 核定值 |
| --- | --- |
| 原始采集目录 | `GeekFlashTool_Readback_20261218033102366` |
| 大小 | 6,442,450,944 字节 |
| 整文件 SHA-256 | `abf4eed4d274c9e9536098d4c24b200927c476b6e0d5625817f4f826ad09eccb` |
| 原始修改时间（纳秒） | `1797536049455930700` |

整文件摘要在归档时从指定原件独立计算。原始来源、采集时间和五分区证据仍以 [基线](../manifests/baselines.json)、[B 基础层回执](../tests/v365/readback_b_base_receipt.json) 和 [槽位大小回执](../tests/v365/scoped_size_receipt_b.json) 为准。

## 项目内复核

在项目根目录运行。以下命令分别检查整份副本和五个逻辑分区基础层，均不需要原件。

```powershell
python -I -B tools/stage_manual_reference.py
python -I -B tools/stage_manual_reference.py --check-base
```

第一条核对整文件大小、修改时间、独立文件和 SHA-256。第二条核对锁定回执、分区表、槽位、范围及五个基础层摘要，成功返回 `five_b_bases_verified`。覆盖 `system_b`、`system_ext_b`、`product_b`、`vendor_b`、`odm_b`，共 3,947,589,632 字节。只把逻辑基础层计入分区摘要。排除三个已分配的 COW 区域，不推断 A 槽、合并后内容或当前运行状态。

需要分区明细或单独复核一份 ODM 输出时使用下列入口。

```powershell
python -I -B tests/v365/measure_readback_b_base.py --reviewed-b-table-sha256 b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb
python -I -B tools/verify_odm_b_readback.py --candidate out/odm_b/build-a1/odm.img
```

测量脚本退出 0 表示已取得摘要。旧回执中的 PRODUCT 候选是当时的有限范围试验，`candidate_matches_base_bytes=false` 仍保留。验收基准比较使用各分区的 `base_sha256` 和长度，历史候选结果与双份输出的验收结论分别记录。

## 首次归档

仅需在没有项目副本时执行。显式提供指定原件的本地绝对路径，下面使用本次的来源路径。脚本不按工作区深度推导外部目录。

```powershell
python -I -B tools/stage_manual_reference.py --source "E:/Gao_Ji/ThinkReality_VRX/vrx_device_firmware_backup/vrx_to_quest_Readback/GeekFlashTool_Readback_20261218033102366/super.img"
```

脚本以只读方式打开原件，在目标目录内创建临时副本，边复制边计算摘要，再重新打开副本核验。原件状态和摘要符合记录后才发布，保留原始修改时间。已有副本仅校验，任何不匹配均停止，不覆盖。整份复制与完整性检查会读取全部字节，分区验收只解释 B 槽基础层。

## 回执范围与搬迁注意事项

- [五分区双份验证命令](B_SLOT_VERIFICATION_STATUS.md) 通过 `audit_system_trees` 使用项目内基准。历史 SYSTEM_EXT 的 `source-a1` 和 `source-a2` 对应旧授权预构建 APK。其 [来源回执](../tests/v365/system_ext_b_pose_gateway_prebuilt_identity_receipt.json) 指向的文件已在 `inputs/blobs/approved/` 下。这批结论不覆盖其他源码构建批次。
- PRODUCT 和 ODM 有 4 份旧回执含绝对路径或按路径计算的标识。`tools/verify_b_image_pair.py` 只在原输出目录名和完整回执内容摘要同时匹配时，使用搬迁前的路径字符串核对历史字段，不打开旧路径。其余回执使用当前工程路径。
- 当前核验入口使用项目内的 12 月 18 日基准。随路径变更同步更新源码校验锁，保留历史构建回执和目标镜像摘要。
- [几何回执](../tests/vendor/v365_manual_readback_geometry_receipt.json) 还列出 `gpt_main0.bin` 至 `gpt_main5.bin` 和 `gpt_backup0.bin` 至 `gpt_backup5.bin`。[直接分区回执](../tests/v365_ab_reference/direct_preservation_receipt.json) 和 [附加固件回执](../tests/v365_ab_reference/additional_stock_firmware_receipt.json) 记录 boot、recovery、dtbo、dsp、bluetooth、aop、qupfw、modem、vm-linux、vm-system 的 A/B 共 20 个分区。项目已有 1154 原厂对应文件，12 月 18 日的这两组独立回读原件未随本次归档。五个 B 基础层的复核无需这些额外原件。
