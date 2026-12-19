# B 槽构建与验收状态

这里的 B 是用户 2026-12-18 手动备份中可确认的逻辑分区基础层。以下只列已核实的小范围结果；A 槽、COW 合并后的运行态和真机功能不在这一页的验收范围内。用户区不进构建，手动回读只用于比对，不是构建输入。

| 对象 | 实际已通过 | 仍未通过 |
| --- | --- | --- |
| `SYSTEM_B` | 已从锁定 Quest Pro v74 `quest_system.img` 与锁定 VNDK v30 APEX 重建 `probe_usb_v2` SYSTEM 底板，1,291,124,736 字节，SHA-256 `ad596d8e1056a292d38934cef95167c3d3f0b514b1261703db9fbe4710924fb4`，逐字节对上历史 V2 且 `e2fsck -fn` 退出 `0`；VNDK `lib`/`lib64` 287/287 库存及兼容矩阵也已对上。V152 的 `services.jar` 两处 DEX 等长规则已离线重建，16,897,337 字节、SHA-256 `ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5`。见 [`SYSTEM_V2_USAGE.md`](SYSTEM_V2_USAGE.md) 与 [`SYSTEM_B_USAGE.md`](SYSTEM_B_USAGE.md)。 | 仍不是完整 `SYSTEM_B`。V152 还缺 6 份由目标 Android 12L ART 编译器生成的 ART/ODEZ 产物，当前缺离线等价 `dex2oat` 环境，不能把历史 ART 二进制作为源码输入；V161 的 `watchdogd.rc` 删除也尚未合入最终装配。 |
| `PRODUCT_B` | 已从锁定 Quest Pro v74 `quest_product.img` 和源码规则重建完整基础镜像，339,931,136 字节，SHA-256 `6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d`；与 2026-12-18 手动回读的 B 基础层整张比较为 **0 字节差异**，`e2fsck -fn` 退出 `0`。见[细项与比对层次](PRODUCT_B_USAGE.md)。 | 仅验收 `PRODUCT_B` 基础镜像；不代表 COW 合并态、A 槽、五分区整包或实机功能通过。 |
| `SYSTEM_EXT_B` | 工程内入口干净编出 ARM64 `libvrx_meta_imu.so`，226,560 字节，SHA-256 `5180d863…13ff`，与手动 B 同名成员的已登记大小和哈希一致。另有三个原厂 UI 文件的单独构建，不代表适配模块均已生成。见[IMU 工具与回执](SYSTEM_EXT_B_IMU_USAGE.md)。 | IMU 只验了一个库，不包括服务 EXE、相机后端或完整镜像；没有实机功能验收。 |
| `ODM_B` | 三项已有源码产物与手动 B 基础层逐项直接核对，同文件大小和 SHA-256 都一致：① [VINTF 时钟声明](../recipes/images/odm_clocks_manifest/README.md) `/etc/vintf/manifest.xml`，224 字节、权限 `0644`、SHA-256 `ab4af4376b0a5d0235da8acb3725bf0375edc7b4c00686305a15646f702e495a`；② [手柄程序](../out/independent_build/run-reconnection-full-1/controller-session/driver-result.json) `/bin/vrx-controller-session`，593,008 字节、B 中权限 `0755`、SHA-256 `426104b6f468468ed39c135400e58085a0506c7700309117a92abee47cf14cab`；③ [时钟 HAL](../out/independent_build/run-reconnection-full-1/clocks/driver-result.json) `/bin/hw/vrx-clocks-hal`，73,088 字节、B 中权限 `0755`、SHA-256 `49094ba24d4591cbb15a510437d00afa37baca4c7766b5bdcd19b6506857f710`。三次获准的只读校验均退出 `0`；没有重新编译。 | 两份改版 XR 原生库的可重编来源仍未验证；完整 `ODM_B` 未重建，也不代表时钟和手柄功能已实机验证。 |
| `VENDOR_B` | 已从锁定 VRX 1154 原厂 `vrx_vendor_b.img` 与源码规则顺序重建四段，四个阶段哈希全部对上历史构建；最终镜像 874,868,736 字节，SHA-256 `03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb`，整树差分仅 11 条登记路径，每阶段及最终 `e2fsck -fn` 退出 `0`。见[用法与验收](VENDOR_B_USAGE.md)。 | 仅验收 `VENDOR_B` 基础镜像；不代表 COW 合并态、A 槽、A/B/super、五分区整包或实机功能通过。原四个普通多媒体成员仍是独立细项证据。 |

## VENDOR_B：已直接核对的普通成员

从[原厂派生归档的构建产物](../out/vendor-multimedia-vendor-media-unified-a1/result.json)逐个选取下列成员，与[手动 B 基础层](../tests/v365/readback_b_base_receipt.json)的同名文件核对。四次只读校验均退出 `0`。

| 精确路径 | 两边字节数 | 两边权限 | 两边 SHA-256 |
| --- | ---: | --- | --- |
| `etc/media_codecs_google_audio.xml` | 4,831 | `0644` | `f33464aee38c30e1fe52764bdb1d98ccd56a8214618d03b061b0fd63c38b0000` |
| `etc/media_codecs_google_video.xml` | 6,411 | `0644` | `876f5f850cbb5ce4f7a9582654ce006888903e6016dd0b8053e61ab0fd993839` |
| `etc/media_codecs_kona_vendor.xml` | 26,983 | `0644` | `ac2d31841ca5df396745509c22ed590a0bbb6a2890f50adcf739b823e730ace2` |
| `etc/audio_policy_volumes.xml` | 13,561 | `0644` | `6732440a6237e80159e71cd4b861d94b9aed6908070a43786f9e216bfbb3f2c7` |

每次只读当次目标文件与定位所需的 B 槽元数据。前三项沿用原有 2 MiB 上限；音量曲线这一项单独获准核对，实际共读取 223,303 字节（包括目标文件的 13,561 字节），低于 8 MiB 上限。未整扫分区，也未将结果外推至其他归档成员、A 槽、COW 合并层或设备功能。

**结论：**这些是各对象不同层级的通过项，不是完整系统镜像验收。还需要各分区的独立构建、B 槽和 `super` 布局的整镜像比对，以及另行安排的真机功能测试。
