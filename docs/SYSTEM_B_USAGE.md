# SYSTEM_B 两文件组件使用说明

Windows 工程目录：`E:\Gao_Ji\ThinkReality_VRX\VRX_Work\rom_v74_vrx\aaquest_pro_to_vrx`。以下路径均相对工程目录。

## 使用已生成的包

打开 [SYSTEM_B 两文件 TAR](../out/system_overlay/unified-system-overlay-1/system-b-ordinary-overlay.tar)。这是已生成并核验的组件，不是完整的 `system_b.img`。

- 路径：`out/system_overlay/unified-system-overlay-1/system-b-ordinary-overlay.tar`
- 大小：114,790,400 字节
- SHA-256：`33bd00b1837a9f64d330173a8c0ca2efb827c3a54293022fd590034b864102c3`

从工程目录查看包的校验值和已有比较结果，不会重读镜像：

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath '.\out\system_overlay\unified-system-overlay-1\system-b-ordinary-overlay.tar'
Get-Content -Raw -LiteralPath '.\out\system_overlay\unified-system-overlay-1\compare-b-base.json'
```

## B 区比较范围

[已有比较回执](../out/system_overlay/unified-system-overlay-1/compare-b-base.json) 的状态是 `allowlisted_system_b_overlay_matches`。它比较的是 2026-12-18 手工回读 `super.img` 中的 `system_b` 基础层，不是 V152、A 槽或运行时合并结果。若另有一份单独的旧 B 镜像，这份回执不能视为已核对那份镜像。

| 包内文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| `system/apex/com.android.vndk.v30.apex` | 114,774,647 | `cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a` |
| `system/etc/vintf/compatibility_matrix.device.xml` | 7,815 | `1b84502b151dbc33121db0cd03158e593deabdf342aa6c3ed00cd3cbf78bd4cd` |

两个文件的 `matches_archive` 都是 `true`：内容、大小、权限 `0644`（JSON 中为 `420`）及属主/属组 `0:0` 对上。没有验收整分区、扩展属性、签名或实机功能。此 TAR 不可刷写。

## 构建入口和锁定输入

现有 [两文件构建说明](../recipes/images/system_overlay/README.md) 记录了 `recipes/images/system_overlay/build_system_overlay.py` 的正式入口及输出位置。[构建清单](../out/system_overlay/unified-system-overlay-1/manifest.json) 锁定以下输入和 Composer、VNDK 两个配方的具体 SHA-256：

| 工程输入 | SHA-256 |
| --- | --- |
| `inputs/blobs/quest_pro_v74/quest_system.img` | `9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf` |
| `inputs/blobs/vrx_1154/vrx_vendor_b.img` | `684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b` |
| `inputs/blobs/android_12l_gsi/gsi_vndk_v30.apex` | `cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a` |

旧包和手工回读不是构建输入。现有构建入口的原厂镜像校验会读取整个输入文件，因此本次没有重跑；当前只使用并检查已生成的 TAR 和既有回执。

## services.jar 是单独参考

[services.jar 只读提取说明](SERVICES_JAR_REFERENCE.md) 和 [现存参考副本](../out/reference-services-vrx-20261218-9bc8/services.jar) 不属于这个 TAR，也不能当作 JAR 修改源码或整镜像构建输入。
