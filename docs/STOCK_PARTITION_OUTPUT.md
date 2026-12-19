# VRX 1154 原厂分区输出

工程内的来源目录为 `inputs/blobs/vrx_1154/factory/`。20 份原件均独立校验原始大小及 SHA-256，构建无需访问工程外的备份目录。原始设备版本和范围见[原厂输入说明](../inputs/README.md)。

在本机工程根目录运行：

```powershell
python -B tools/stage_vrx_stock_partitions.py --run-name stock-fresh-example
python -B -m unittest discover -s tests/v365_ab_reference -v
```

输出到新的 `out/<run-name>/`，包括 A/B 各自的 boot、recovery、dtbo、dsp、bluetooth、aop、qupfw、modem、vm-linux、vm-system，共 20 张。仅从验收确认未变更的原厂 VRX 1154 基线读取镜像；手动实机回读只用于比对已有的大小与 SHA-256 记录，不读取回读镜像，也不作为构建输入。

脚本创建全新目录，不覆盖已有输出。复制时校验原厂输入，同时从磁盘重新读取生成文件核对大小和 SHA-256。输出目录只有存在 `result.json` 且状态为 `stock_partitions_staged` 才表示这一批完整。该目录并非完整 ROM 或刷机包，不包含尚未重建的适配分区、super 或用户数据，也没有刷机脚本。
