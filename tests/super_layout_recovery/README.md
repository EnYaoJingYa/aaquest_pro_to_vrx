# V365：仅重建并验收 super 元数据记录

本阶段不生成 super.img、可刷机包或 GPT。重放使用 Lenovo VRX 1154 的原始 super.img；程序仅通过 liblp 元数据读取器读取保留前缀中的约 7 KiB，不读取任何分区、快照 COW、校准或用户数据载荷。构建程序不读手动回读的镜像或验收清单。独立验收程序只读锁定的回读元数据摘要清单，直接对候选记录重新计算摘要，不信任候选自报的摘要。

在仓库根目录（PowerShell）运行：

    $stock = 'E:\Gao_Ji\ThinkReality_VRX\vrx_device_firmware_backup\GeekFlashTool_Readback_20261116195558772\super.img'
    $metadata = python -B -s tests/super_layout_recovery/replay_stock_super_metadata.py --stock-super $stock | Out-String
    if ($LASTEXITCODE) { throw 'Stock-only metadata reconstruction failed' }
    $metadata | python -B -s tests/super_layout_recovery/verify_stock_super_metadata.py
    if ($LASTEXITCODE) { throw 'Independent metadata check failed' }
    python -B -s tests/super_layout_recovery/test_replay_stock_super_metadata.py

复建用的增减顺序和大小见旧工作区 usb_flash.log 第 52、88、126、786、950 行；按照原厂 B 表中的已占用范围寻找空闲空间，保留 COW 的元数据记录及保留范围。保留所有常规分区的 READONLY，仅将临时的 UPDATED 快照标志排除在静态基础分区记录之外；不改设备、签名、验证、授权或保护策略。规则依据 [AOSP liblp builder](https://android.googlesource.com/platform/system/core/+/refs/heads/android14-release/fs_mgr/liblp/builder.cpp) 和 [liblp metadata_format.h](https://android.googlesource.com/platform/system/core/+/refs/heads/main/fs_mgr/liblp/include/liblp/metadata_format.h)。

生成 1168 字节的活动头部和表记录，其摘要与已验收回读中的索引 0、1 一致。索引 2 的原厂头部和表摘要本来就一致，不另构造 A 槽。该结论不涵盖元数据填充、未分配空间、COW 数据、逻辑分区数据、签名、可刷性或任何实机功能。
