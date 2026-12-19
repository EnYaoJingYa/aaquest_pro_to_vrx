# SYSTEM V2 底板离线重建说明

在 Windows 工程根目录执行：

`E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx\aaquest_pro_to_vrx`

## 已闭环范围：`probe_usb_v2` SYSTEM 底板

[源码配方](../recipes/images/system_v2/build_system_v2.py)从锁定 Quest Pro v74 原厂
`quest_system.img` 重建 `probe_usb_v2/system.img`：

- 大小：**1,291,124,736 字节**
- SHA-256：`ad596d8e1056a292d38934cef95167c3d3f0b514b1261703db9fbe4710924fb4`
- `e2fsck -fn`：退出码 `0`
- 历史 V2 比较：完整 1.2 GB 镜像逐字节一致

这不是完整 `SYSTEM_B`，只是完整 SYSTEM 装配链中已能纯离线复现的第一段。

## 输入和源码规则

锁定输入：

| 工程输入 | 字节 | SHA-256 | 用途 |
| --- | ---: | --- | --- |
| `inputs/blobs/quest_pro_v74/quest_system.img` | 1,178,271,744 | `9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf` | 唯一 SYSTEM 底板 |
| `inputs/blobs/quest_pro_v74/quest_vendor.img` | 274,432,000 | `9566f0befd444d8bfc591d5b40abdee7044fb005d3cd8c9e114ee14599b4fa84` | 只核对 Quest vendor 中的 APEX 模式 |
| `inputs/blobs/vrx_1154/vrx_system_ext_b.img` | 2,040,688,640 | `dac890fb750122be346524f3c38d4ed89ed963a7bf3ba01d9921057bc1743dcd` | 只核对 VNDK `lib`/`lib64` 库存 |
| `inputs/blobs/android_12l_gsi/gsi_vndk_v30.apex` | 114,774,647 | `cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a` | 原锁定 VNDK v30 APEX |

V2 配方执行的规则与历史 `build_boot_probe.py` / `debugfs.txt` 对应：

1. 复制 Quest 原厂 ext4 文件系统主体到 V2 固定几何 `315,216 × 4096` 字节，
   使用 `resize2fs` 扩容。
2. 在 `compatibility_matrix.device.xml` 中把 Quest 私有 Composer 3.0 改为
   optional，并新增标准 `android.hardware.graphics.composer/IComposer@2.3`
   的 `default` 声明；输出 SHA-256 为
   `1b84502b151dbc33121db0cd03158e593deabdf342aa6c3ed00cd3cbf78bd4cd`。
3. 在 `system/build.prop` 追加 `ro.apex.updatable=true`，把 USB 默认
   `none` 改为 `adb`；输出 SHA-256 为
   `8b1145b02f0b7dd2b5036193c1acce6fc41189eb220aeaecd106528c562a603b`。
4. 写入历史锁定的公开 ADB RSA 公钥（714 字节，SHA-256
   `8fc84871e744be02c1c5e1e970ce8b1eac7649623c5425c98e06485cd6a08677`）到
   `/adb_keys`，属主 `0:0`、权限 `0644`。
5. 把锁定 VNDK APEX 原样安装到
   `/system/apex/com.android.vndk.v30.apex`，元数据继承 Quest 原厂
   `com.android.vndk.current.apex`。

历史 `resize2fs` 把五个备份超级块的 `s_wtime` 写为
`2026-11-16T14:09:54Z`，随后 `debugfs` 把主超级块和重写 inode 时间固定在
`14:09:54`/`14:09:55`。配方显式通过 `E2FSPROGS_FAKE_TIME=1794838194` 和
`set_current_time` 固定这些秒数，不依赖当前主机时间。

## 从 V2 到完整 `SYSTEM_B` 的构建步骤

历史链后续还有两段：

1. **V152**：`services.jar` 的 WindowManager 显示尺寸查询规则补丁已由
   [独立源码配方](../recipes/images/system_services_jar/build_services_jar.py)
   离线复现并命中历史 SHA-256
   `ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5`
   （16,897,337 字节）。当年在头显使用 `/apex/com.android.art/bin/dex2oat64` 生成 8 份文件。
   V152 将 `services.art/odex/vdex` 与 `ethernet-service.odex/vdex` 共 5 份装入 SYSTEM，
   将 `oculus-system-services.art/odex/vdex` 共 3 份装入 SYSTEM_EXT。
   [整树核对](SYSTEM_EXT_B_MEMBERS.md)确认其中 6 份内容变化，另 2 份 VDEX 只变动时间字段。
   [离线 ART 配方](../recipes/images/system_art/build_art.py)从原厂 SYSTEM 读取目标编译器和 boot image，在本机复现 V149 编译命令。历史 ART 文件不作构建输入。
2. **V161**：在 V152 上删除 `/system/etc/init/watchdogd.rc`
   （历史文件 SHA-256
   `97e7d440eba1e9b18046b7dfdd22190c65edebd167af6a8a2de2401fe7a41a91`）。
   [SYSTEM_B 装配配方](../recipes/images/system_b/build_system_b.py)校验 V152 整图后执行此删除，并再次检查文件系统和整图哈希。

V2 回执仅覆盖底板。后续阶段另见 [ART 编译记录](SYSTEM_ART_USAGE.md)、[SYSTEM_B 装配](SYSTEM_B_USAGE.md)和[整图验收状态](B_SLOT_VERIFICATION_STATUS.md)。

## 运行

```powershell
python -I -B recipes/images/system_v2/build_system_v2.py `
  --quest-system inputs/blobs/quest_pro_v74/quest_system.img `
  --quest-vendor inputs/blobs/quest_pro_v74/quest_vendor.img `
  --vrx-system-ext inputs/blobs/vrx_1154/vrx_system_ext_b.img `
  --vndk-apex inputs/blobs/android_12l_gsi/gsi_vndk_v30.apex `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --output out/system_v2/exact-v2-a1
```

统一入口：

```powershell
python -I -B tools/build_sources.py --lanes system-v2 --run-name system-v2-check
```

单元测试：

```powershell
python -I -B -m unittest discover -s recipes/images/system_v2 -p "test_*.py" -v
```
