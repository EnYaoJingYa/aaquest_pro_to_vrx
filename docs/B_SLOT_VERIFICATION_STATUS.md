# B 槽构建与验收记录

## SYSTEM_EXT_B 源码 APK 切换进度

V32 源码 APK 两次构建的结果逐字节一致，含 APK 的 60 项成员已通过 `collect`。上轮中断时两张新镜像均未完成，**整图待重验**。

| [装配参数](SYSTEM_EXT_B_USAGE.md) | 计划输出目录 | 整图状态 |
| --- | --- | --- |
| `--pose-run pose32-check-a` | `out/system_ext_b/source-v32-a` | 未完成 |
| `--pose-run pose32-check-b` | `out/system_ext_b/source-v32-b` | 未完成 |

[成员核对](SYSTEM_EXT_B_MEMBERS.md)只覆盖装配输入。两张新镜像须按[整图验收规则](SYSTEM_EXT_B_RELEASE_ACCEPTANCE.md)单独出具回执。下方历史表格中的 SYSTEM_EXT_B 数据仅对应使用授权预构建 APK 的 `source-a1`、`source-a2`。

## 历史验收记录（2026-12-19）

**原有 5 张 B 槽逻辑分区全部通过双份离线构建和整图验收**。每组共 3,947,589,632 字节。10 份镜像均与对应的手动回读基础层逐字节一致。离线结果不涵盖设备运行状态。

工程从[锁定的原厂输入](../manifests/baselines.json)和 Git 中的源码、配方生成镜像。Quest Pro v74 对应 `50658080129300330`，VRX 1154 对应 `GeekFlashTool_Readback_20261116195558772`。该批次唯一获准的现成改版输入是 [PoseGateway.apk](SYSTEM_EXT_B_RELEASE_ACCEPTANCE.md)。私有校准由本机已锁定的原厂输入生成。原厂镜像、校准、签名密钥、编译输出与验收用回读均保留在 Git 之外。

### 五个分区的整图结果

[独立验证器](../tools/verify_b_image_pair.py)读取 2026-12-18 手动备份 `GeekFlashTool_Readback_20261218033102366`，核验[分区表及范围身份](../tests/v365/readback_b_base_receipt.json)，按逻辑顺序只读取所选 B 分区的线性基础层。下表每行均代表两份输出互比、各自与手动回读逐字节比对、完整 SHA-256、全树和共享块归属检查通过。字节比较覆盖空闲区域和分区尾部。路径数和共享组数均按每份镜像统计。

| 分区 | 每份字节数 | 路径数 | 共享块组 | 两份各自与回读差异 | 两次 `e2fsck -fn` 退出码 |
| --- | ---: | ---: | ---: | --- | --- |
| [SYSTEM_B](SYSTEM_B_USAGE.md) | 1,291,124,736 | 2,930 | 9,878 | 0 / 0 字节 | 0 / 0 |
| [SYSTEM_EXT_B](SYSTEM_EXT_B_USAGE.md) | 1,357,778,944 | 1,258 | 1,708 | 0 / 0 字节 | 0 / 0 |
| [PRODUCT_B](PRODUCT_B_USAGE.md) | 339,931,136 | 206 | 33 | 0 / 0 字节 | 0 / 0 |
| [VENDOR_B](VENDOR_B_USAGE.md) | 874,868,736 | 3,152 | 2,930 | 0 / 0 字节 | 0 / 0 |
| [ODM_B](ODM_B_USAGE.md) | 83,886,080 | 67 | 0 | 0 / 0 字节 | 0 / 0 |

| 分区 | 两份构建和手动回读共同的 SHA-256 |
| --- | --- |
| SYSTEM_B | `375c8a9351ea6107a2d8fbbb6a0ebafd88853fd99ea6cdd191d994acc5b94884` |
| SYSTEM_EXT_B | `ab1fcbb19d96de4d52d656e2183a2771a9d9e29e47c61896bf0d7c41d96241f4` |
| PRODUCT_B | `6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d` |
| VENDOR_B | `03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb` |
| ODM_B | `eeebc0c84703662648f1e67e7ac2425f333fd6e42d08563193d597f798422fb5` |

### 历史双份验收命令

在[工程根目录](../README.md)运行。每个参数对应一次实际生成镜像的独立目录，内含镜像和 `result.json`。该批次分阶段构建，装配时使用对应组已通过的源码产物。每条命令应退出 0 且返回 `status=verified`。

```powershell
python -I -B tools/verify_b_image_pair.py system_b out/system_b/source-a1 out/system_b/source-a2
python -I -B tools/verify_b_image_pair.py system_ext_b out/system_ext_b/source-a1 out/system_ext_b/source-a2
python -I -B tools/verify_b_image_pair.py product_b out/product/product-exact-b-test out/product/source-exact-b-second
python -I -B tools/verify_b_image_pair.py vendor_b out/vendor_b/exact-b-a2 out/vendor_b/source-vendor-b-exact-a3
python -I -B tools/verify_b_image_pair.py odm_b out/odm_b/build-a1 out/odm_b/build-a2
```

### 历史批次的来源与范围

- [SYSTEM_B](SYSTEM_B_USAGE.md) 从 [V2](SYSTEM_V2_USAGE.md) 出发，安装 [V149 编译结果](SYSTEM_ART_USAGE.md)中的 5 个文件及源码修改的 `services.jar`，再执行 V161 记录的删除。两份回执中 V152 和 V161 均通过阶段哈希、`debugfs` 和 `e2fsck` 核验。手动回读包含 SYSTEM 的 COW 条目，本次未读取该条目的数据。
- [SYSTEM_EXT_B](SYSTEM_EXT_B_MEMBERS.md) 逐组核对 59 个源码或原厂派生成员和 1 个授权预构建 APK。为恢复空闲页布局，另从源码重新生成 10 个旧成员。[历史链](SYSTEM_EXT_HISTORY.md)覆盖 146 份构建回执。V365 记录只用来追溯原有操作。
- PRODUCT 的旧候选曾差 49 字节。补入 V2 USB 规则和有回执的写入时间后，两份正式输出均与回读一致。VENDOR 的四次阶段哈希及 11 条改动路径均已核实。ODM 含 [XR APEX](ODM_XR_APEX_USAGE.md) 及设备服务的源码重建。
- 本次没有使用手动回读或历史镜像参与构建。没有合并 COW、制作完整 `super.img`、构建 A 槽或刷机包。未连接设备。双眼显示、透视、6DoF、手势以及联想手柄配对、位姿、按键、摇杆、震动和重连均待另行实测。

## 附录 · VENDOR_B 早期普通成员核对

从[原厂派生归档的构建产物](../out/vendor-multimedia-vendor-media-unified-a1/result.json)逐个选取下列成员，与[手动 B 基础层](../tests/v365/readback_b_base_receipt.json)的同名文件核对。四次只读校验均退出 `0`。

| 精确路径 | 两边字节数 | 两边权限 | 两边 SHA-256 |
| --- | ---: | --- | --- |
| `etc/media_codecs_google_audio.xml` | 4,831 | `0644` | `f33464aee38c30e1fe52764bdb1d98ccd56a8214618d03b061b0fd63c38b0000` |
| `etc/media_codecs_google_video.xml` | 6,411 | `0644` | `876f5f850cbb5ce4f7a9582654ce006888903e6016dd0b8053e61ab0fd993839` |
| `etc/media_codecs_kona_vendor.xml` | 26,983 | `0644` | `ac2d31841ca5df396745509c22ed590a0bbb6a2890f50adcf739b823e730ace2` |
| `etc/audio_policy_volumes.xml` | 13,561 | `0644` | `6732440a6237e80159e71cd4b861d94b9aed6908070a43786f9e216bfbb3f2c7` |

在这组早期组件核对中，每次只读当次目标文件与定位所需的 B 槽元数据。前三项沿用原有 2 MiB 上限；音量曲线这一项单独获准核对，实际共读取 223,303 字节（包括目标文件的 13,561 字节），低于 8 MiB 上限。未整扫分区，也未将结果外推至其他归档成员、A 槽、COW 合并层或设备功能。
