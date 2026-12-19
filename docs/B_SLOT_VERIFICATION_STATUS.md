# B 槽构建与验收状态

这里的 B 是用户 2026-12-18 手动备份中可确认的逻辑分区基础层。以下只列已核实的小范围结果；A 槽、COW 合并后的运行态和真机功能不在这一页的验收范围内。用户区不进构建，手动回读只用于比对，不是构建输入。

| 对象 | 实际已通过 | 仍未通过 |
| --- | --- | --- |
| `SYSTEM_B` | 从锁定 Quest Pro v74 和 VNDK v30 重建的 [V2 底板](SYSTEM_V2_USAGE.md) 与历史 V2 字节一致且通过 `e2fsck -fn`。V152 的 `services.jar` 已按两条 DEX 规则重建。V2 与手动 B 的整树差分只有 6 个旧文件变化和 1 个删除，共享引用相同。 | 本分区的 `services.art/odex/vdex` 和 `ethernet-service.odex` 需离线复编。`ethernet-service.vdex` 仅时间字段变化。待装配 V152、V161 的删除规则并验收整图。 |
| `PRODUCT_B` | 已从锁定 Quest Pro v74 `quest_product.img` 和源码规则重建完整基础镜像，339,931,136 字节，SHA-256 `6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d`；与 2026-12-18 手动回读的 B 基础层整张比较为 **0 字节差异**，`e2fsck -fn` 退出 `0`。见[细项与比对层次](PRODUCT_B_USAGE.md)。 | 仅验收 `PRODUCT_B` 基础镜像；不代表 COW 合并态、A 槽、五分区整包或实机功能通过。 |
| `SYSTEM_EXT_B` | [源码和整树核对](SYSTEM_EXT_B_MEMBERS.md)覆盖 59 个新增或内容变化的普通文件。46 项经两次独立构建与回读逐字节核对，8 项复核已有工程产物，1 项为单独授权的 PoseGateway APK。已查明删除 OSUpdater 对共享块的影响。 | 两项相机产物已有早期组件证据，本次还要重新绑定本机校准。另缺 `oculus-system-services.art/odex` 的离线复编，同名 VDEX 只有时间差异。尚缺最终装配、两次独立整图构建和文件系统验收。 |
| `ODM_B` | 已从锁定 VRX 1154 原厂 ODM、Quest 原厂输入和收编源码完整重建 83,886,080 字节 `odm_b.img`，SHA-256 `eeebc0c84703662648f1e67e7ac2425f333fd6e42d08563193d597f798422fb5`，整张逐字节命中 2026-12-18 手动 B 基础层；两次独立源码构建一致，`e2fsck -fn` 退出 `0`。时钟 HAL、QVR pose/camera probe、SSC IMU temperature、controller session/helper、最终 72,380,744 字节 XR APEX、SELinux/init/VINTF/build.prop 和 Composer/DSP 成员均已按历史主链装配。见 [`ODM_B_USAGE.md`](ODM_B_USAGE.md) 与 [`ODM_XR_APEX_USAGE.md`](ODM_XR_APEX_USAGE.md)。 | 仅验收 2026-12-18 B 槽 `ODM_B` 基础镜像；不代表 COW 合并态、A 槽、`super.img`、完整 A/B 刷卡包或实机功能通过。 |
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

目前五张 B 基础镜像中有三张已完成整图重建。剩余两张按[整树差分锁](../tests/v365/system_tree_delta.lock.json)核对。整图验收和用户实机测试分开记录。
