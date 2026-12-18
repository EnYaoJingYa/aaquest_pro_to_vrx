# 原厂直接分区保留输入

`direct_preservation_receipt.json` 记录原厂 1154 与用户手工回读之间十张镜像的完整大小和 SHA‑256；它不是重新编译的证明。构建用的是原厂文件，不是用户回读文件。针对这台 Windows 机器，把已批准的原厂目录显式传给验证工具：

```powershell
python -B tests/v365_ab_reference/verify_preservation_inputs.py --stock-dir 'E:\Gao_Ji\ThinkReality_VRX\vrx_device_firmware_backup\GeekFlashTool_Readback_20261116195558772'
python -B tests/v365_ab_reference/test_verify_preservation_inputs.py
```

工具只打开 `boot`、`recovery`、`dtbo`、`dsp`、`bluetooth` 的 A/B 文件。不遍历备份目录，拒绝链接、重解析点、硬链接、错误大小、摘要不符或检查中变化。成功时返回 0 并打印原厂相对文件名、字节数、SHA‑256 和角色组成的 JSON 计划；失败返回非零，不输出已验证计划。为防误用，当前只接受上面的原厂目录，换机或迁移目录须重新确认原厂来源后更新入口，不接受同名目录替代。

此计划不复制或打包镜像，不决定刷机脚本会不会写入这些分区，不补齐其余直接分区、super/A 槽逻辑内容或快照视图。若后续构建使用计划中的文件，需要在消费时按同一长度和摘要校验实际读到的字节，不能把这份计划当作对之后文件变化的保证。
