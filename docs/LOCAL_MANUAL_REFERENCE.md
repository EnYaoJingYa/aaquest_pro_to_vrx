# 2026-12-18 手动回读验收基准

项目内固定位置为 `reference/local/acceptance/20261218/super.img`。该文件受现有 Git 忽略规则保护，仅供离线验收。不要把它列入配方、构建输入、发布包或原厂输入锁。移动工程时需连同被忽略的本地文件一起移动。单独克隆 Git 仓库不含镜像。

| 项目 | 核定值 |
| --- | --- |
| 原始采集目录 | `GeekFlashTool_Readback_20261218033102366` |
| 大小 | 6,442,450,944 字节 |
| 整文件 SHA-256 | `abf4eed4d274c9e9536098d4c24b200927c476b6e0d5625817f4f826ad09eccb` |
| 原始修改时间（纳秒） | `1797536049455930700` |

整文件摘要在归档时从指定原件独立计算。原始来源、采集时间和五分区证据仍以 [基线](../manifests/baselines.json)、[B 基础层回执](../tests/package_validation/readback_b_base_receipt.json) 和 [槽位大小回执](../tests/package_validation/scoped_size_receipt_b.json) 为准。

## 项目内复核

在项目根目录运行。以下命令分别检查整份副本和五个逻辑分区基础层，均不需要原件。

```powershell
.\toolchain\local\python310\python.exe -I -B tools/stage_manual_reference.py
.\toolchain\local\python310\python.exe -I -B tools/stage_manual_reference.py --check-base
```

第一条核对整文件大小、修改时间、独立文件和 SHA-256。第二条核对锁定回执、分区表、槽位、范围及五个基础层摘要，成功返回 `five_b_bases_verified`。覆盖 `system_b`、`system_ext_b`、`product_b`、`vendor_b`、`odm_b`，共 3,947,589,632 字节。只把逻辑基础层计入分区摘要。排除三个已分配的 COW 区域，不推断 A 槽、合并后内容或当前运行状态。

需要分区明细或单独复核一份 ODM 输出时使用下列入口。

```powershell
.\toolchain\local\python310\python.exe -I -B tests/package_validation/measure_readback_b_base.py --reviewed-b-table-sha256 b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb
.\toolchain\local\python310\python.exe -I -B tools/verify_odm_b_readback.py --candidate out/odm_b/source-odm-first/odm.img
```

测量脚本退出 0 只表示已取得摘要。

## 首次归档

仅需在没有项目副本时执行。显式提供指定原件的本地绝对路径，下面使用本次的来源路径。脚本不按工作区深度推导外部目录。

```powershell
.\toolchain\local\python310\python.exe -I -B tools/stage_manual_reference.py --source "E:/Gao_Ji/ThinkReality_VRX/vrx_device_firmware_backup/vrx_to_quest_Readback/GeekFlashTool_Readback_20261218033102366/super.img"
```

脚本以只读方式打开原件，在目标目录内创建临时副本，边复制边计算摘要，再重新打开副本核验。原件状态和摘要符合记录后才发布，保留原始修改时间。已有副本仅校验，任何不匹配均停止，不覆盖。整份复制与完整性检查会读取全部字节，分区验收只解释 B 槽基础层。

## 工程搬迁

将本机基准连同工程复制，使用 `.\vrx.ps1 check -Full` 核对文件。搬迁后重新构建再运行[双份验收](../README.md)。只核对五个 B 基础层时，无需另行提供 GPT 或直用分区的回读。
