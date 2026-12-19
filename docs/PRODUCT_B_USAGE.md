# PRODUCT_B 离线构建与验收说明

在 Windows 工程根目录执行：

`E:\Gao_Ji\ThinkReality_VRX\VRX_Work\rom_v74_vrx\aaquest_pro_to_vrx`

## 只构建 PRODUCT

使用 Windows x64 Python 3.10。构建驱动把审核过的原厂输入、配方和工具复制到本次独立目录；回读和历史成品不参与构建。

```powershell
python -I -B tools/build_v365_offline.py --mode components --targets product --run-name run-product-b-new
```

每次换一个未使用的 `run-...` 名称，仅用小写字母、数字和连字符，不能覆盖旧目录。输出位于：

- 驱动回执：`out/independent_build/<运行名>/result.json`
- 候选镜像：`out/independent_build/<运行名>/product/project/out/product/driver/product.candidate.img`
- 配方回执：与候选镜像同目录的 `result.json`，含构建校验结果。

需要直接用单一 PRODUCT 配方时，可另选未使用的 `out/product/` 子目录：

```powershell
python -I -B -u recipes/images/product/build_product.py `
  --source inputs/blobs/quest_pro_v74/quest_product.img `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --output out/product/product-b-local-new
```

[本地输入锁](../manifests/local-inputs.lock.json) 和驱动的 [审核输入名单](../tests/v365_driver/reviewed-inputs.json) 固定原厂文件、配方和工具。原厂 Quest Pro v74 `quest_product.img` 大小为 339,931,136 字节，SHA-256 为 `4752ae78d0cf103ad5a2849b26209879cefec362f22d663878832af079fc28da`。配方使用工程随附的 Cygwin `debugfs` 和 `e2fsck` 1.44.5、DLL 及 Python ext4 读取模块，不要换成 PATH 中的同名工具。

- `debugfs` 只按现有审核配方处理新候选副本，不写入原厂输入、回读或设备。
- `e2fsck -fn` 分别强制只读检查原厂输入和候选的文件系统。不自动修复；退出 0 不代表候选与 B 区逐字节一致、不代表功能或发布验收。

## 与已授权的 12 月 18 日 B 区参考分开验收

只用于比较的基准，是手动回读 `super.img` 中的 `product_b` 基础层。不是 A 槽，不包含写时复制层或合并后的运行状态，也不是 V365 发布包。查看[已有只读比较回执](../tests/product_recovery_20261218/fresh_stock_only_receipt.json)不需要打开任何镜像：

```powershell
$r = Get-Content -Raw -LiteralPath '.\tests\product_recovery_20261218\fresh_stock_only_receipt.json' | ConvertFrom-Json
$r.comparison.candidate_vs_manual_b_base |
  Select-Object image_bytes, differing_bytes, bytes_equal, left_sha256, right_sha256
```

该既有回执记录：候选通过只读文件系统检查，但与 B 区基准差 **49 字节**，其中主超级块 5、inode 表 25、未归类 19。它只证明对应候选的结果，不能当作新一次构建或新一次比较。新运行需有自己的构建回执，再与同一获准基准单独比较；本说明未重新构建、读取回读或验证实机功能。

## 已验证的独立构建：run-product-b-20261219-r7f2

- [构建驱动回执](../out/independent_build/run-product-b-20261219-r7f2/result.json)：退出码 `0`，状态 `components_built_not_release`。
- [候选镜像](../out/independent_build/run-product-b-20261219-r7f2/product/project/out/product/driver/product.candidate.img)：339,931,136 字节，SHA-256 `a78810cde5ec4a32808c2fb3ffb13f4f62b6be247ecd08fd7eb5a6b4ed0c9217`。
- [配方回执](../out/independent_build/run-product-b-20261219-r7f2/product/project/out/product/driver/result.json)：`e2fsck_exit=0`，`reference_compared=false`，`deployable=false`。

新候选的 SHA-256 与上面既有 B 区比较回执对应的候选一致。49 字节是那次比较记录的差异；**本轮未重新比较 B 区**。

## 12 月 15 日改动已纳入现有配方

现有 [PRODUCT 构建配方](../recipes/images/product/build_product.py) 已经把下面两份硬件能力声明列为唯一允许删除的 XML，并核对原文件的哈希。最近一次 `run-product-b-20261219-r7f2` 使用的配方与当前工程文件逐字节一致，没有重复加规则：

- `/etc/permissions/oculus.hardware.vr.eyetracking.xml`
- `/etc/permissions/oculus.hardware.vr.facetracking.xml`

显示视口是单独的步骤，`--features-only` 会跳过它，不改变这两项 XML 删除规则。

12 月 15 日 01:03（北京时间）的聊天回执记录，当时的清理版正常开机，系统报告的能力为眼动 `false`、硬件面捕 `false`、手部追踪 `true`。`true` 只是手部追踪能力声明，不等于已验证实机手部动作。

这两项改动已在当前候选中，不能据此判整张 PRODUCT_B 一致。当前候选和先前参加比较的候选 SHA-256 相同；先前与 B 区基准仍有 49 字节差异，本轮未重新比较。

## 历史 PRODUCT 产物的衔接

已核对的历史顺序：V2 `product.img`（SHA-256 `d496483c…eb76`）→ timewarp 阶段的 PRODUCT（SHA-256 `34d454887be1f89ec79d29c7afe899f0bfbf02904804962ab13a214ea75eff69`）→ 12 月 15 日清理版 PRODUCT（SHA-256 `6e612ed0…c38d`）。

工程上一级的 `offline_vrx_product_features_20261215/build.json` 把 `34d45488…eff69` 明确记作 12 月 15 日 `product.img` 的 `previous_sha256`；该产物大小是 339,931,136 字节。这条记录和上一阶段的 V2 来源记录能确定产物的先后关系，但不把 timewarp 产物指定为某一个版本号，也不能定位文件系统元数据差异由哪个步骤写入。

这些历史产物只用于追溯，不参与当前构建。本次只补记来源，没有重建或重做 B 区比较。此前记录的 49 字节差异没有变化。

## V2 原始构建回执的边界

V2 的 PRODUCT 随构建完成，外层进程退出码为 `0`；历史记录中的 `debugfs` 和 `e2fsck` 都报告版本 `1.44.5`，PRODUCT 也有只读文件系统检查通过的回执。静态来源核对确认：旧流程在本地生成临时文本，再把它作为文件替换输入。这不是一条已经独立验证、可安全重建的普通改动规则，也没有找到当时可复跑的固定时钟或文件时间生成规则。

后来经核实的两份能力声明删除是另一项改动，现有配方已独立实现。当前候选与先前比较的候选哈希相同；先前对 B 区的比较仍差 49 字节：主超级块 5、inode 表 25、未分类的文件系统字节 19。本次只补记证据，未重建或重新比较。

## B 区三个普通项的核对结果

另行对 12 月 18 日手动回读中的 `PRODUCT_B` 基础层做了单项只读复核。显示视口字段只找到一次，值为 `4560`（返回 `{"value":4560,"count":1}`，退出码 `0`）；当前 `run-product-b-20261219-r7f2` 候选的该字段也是 `4560`。两份眼动和硬件面捕声明的缺失由已有 B 区 SHA-256 与 12 月 15 日清理后文件清单的对应关系确认，并非本次重新读取这两个文件。

这三个普通项与候选一致，但不是整张 PRODUCT_B 一致。本轮没有重新计算完整 B 区哈希、检查 A 区或合并层、连接实机或重新构建。仍以此前同 SHA-256 候选的比较结果为准：差 49 字节，本次单项核对不改变这个结论。
