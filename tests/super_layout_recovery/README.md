# V365 super 元数据组件

默认只加载工程内 `inputs/vrx1154-original-ordinary-liblp.json` 与独立固定摘要的 `inputs/verified-metadata-only-proof.json`，不打开 6 GiB 原厂镜像，也不使用历史包或手动回读作为构建输入。输入来自授权读取的 Lenovo VRX 1154 原厂基线：仅 14 个物理窗口、6208 字节，保留两套几何字段和 A/B/A 各自的主备结构。白名单只含几何、已知分区名、范围与分组、`super` 承载区、普通布局标志。没有从原件读或复制头部 [132,256) 的保留填充、分区正文、设备身份或保护信息。验证时，仅按 AOSP liblp 10.2 定义在内存生成规范零填充来核对摘要和校验和。

在工程根目录运行：

```powershell
python -B -s tools/build_vrx_recovery.py --mode components --lanes layout-metadata --run-name my-layout-check
```

也可直接运行 `python -B -s tests/super_layout_recovery/replay_stock_super_metadata.py`。两个固定输入必须齐全且匹配自身及各段 SHA-256；缺失、异常字段、记录互换或把 B 代替 A 都拒绝，不回退。旧入口 `--stock-super` 仅供有独立授权时对照原厂整镜像，默认组件不会调用。

输出仍是 1168 字节的元数据记录，与原先原厂来源重放的头/表 SHA 和两个内嵌校验一致。重放只处理记录；原厂索引 2 的 A 记录不证明独立实机 A 的数据。来源证明只覆盖普通元数据，并无整镜像独立哈希。组件不生成 `super.img`、不刷机，也不代表整包交付通过。回读几何仍只能在单独的 `verify_stock_super_metadata.py` 对照步骤中使用，不参加候选生成。

布局重放的历史操作依据见 `replay_stock_super_metadata.py` 中引用的日志行；字段依据为 [AOSP liblp 结构定义](https://android.googlesource.com/platform/system/core/+/refs/heads/android14-release/fs_mgr/liblp/include/liblp/metadata_format.h)。
