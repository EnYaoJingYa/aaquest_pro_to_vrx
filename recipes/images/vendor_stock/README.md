# 从原厂 super 生成 VENDOR 基线

这是可执行的原厂基线配方，**不是完整适配 VENDOR，更不是刷机包**。无需现机手动回读、旧发布包、预抽取 VENDOR 文件或设备。只读取 Lenovo VRX 1154 原厂 super 的已固定 B 表和单个 vendor_b 范围；重新生成 874,868,736 字节的独立原厂基线文件。脚本不会生成或修改安全策略、标签、功耗配置和设备校准。

在工程根目录运行：

```powershell
python -B -m unittest discover -s recipes/images/vendor_stock -p test_vendor_stock.py -v
python -B recipes/images/vendor_stock/build_vendor_stock.py --run-name recovery-vendor-new
```

输出均在 `out/vendor-stock/<run-name>/`。只可用新名字；不覆盖旧结果。目录中出现 `receipt.json` 才表示全部离线检查通过：原厂分区表、输入/读回 SHA-256、e2fsck 只读结果，以及 59 个厂商硬件文件。若当前回读的 VENDOR SHA 与输出不同，回执保留 `matches_current_vendor=false`，正常退出只表示原厂基线成功，不是整张当前 VENDOR 或发布通过。

`tests/vendor/VENDOR_RECOVERY_DELTA.md` 显示已对比的 2636 个普通文件都可沿用锁定原厂输入。当前版本仅已查到两个文件的长度有变化，属于尚未重建的特殊配置/策略范围；该对比没有覆盖扩展属性、符号链接目标和所有内容。不能用本配方掩盖差异，不能把回读或旧成品当构建输入，亦不能拿这个原厂输出替当前软件实际功能或刷机验收。