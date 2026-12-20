# 原厂输入

三套原件都位于项目内的 `inputs/blobs/`。迁移项目时需单独、安全地复制该目录。Git 只管理来源、摘要、提取配方和测试。文件树、OTA 拆包内容与逆向分析见[资料目录](../reference/README.md)。

| 原件 | 本地路径（相对 `inputs/blobs/`） | 用途 |
| --- | --- | --- |
| Quest 3 v74 / eureka | `quest3_v74/q3_50709660195100510.zip` | 控制器与硬件研究，分区为 `quest3_*.img` |
| Quest Pro v74 / seacliff | `quest_pro_v74/QPro_50658080129300330.zip` | 移植来源，分区为 `quest_*.img` |
| Lenovo VRX 1154 | `vrx_1154/factory/super.img`、同目录的 20 份直用分区、`vrx_1154/vrx_persist.img` | 原始回读 `GeekFlashTool_Readback_20261116195558772`。以逻辑槽 1 展开 `vrx_*_b.img`，persist 限本机授权校准 |
| 已单独批准的 Google 原件 | `android_12l_gsi/gsi_vndk_v30.apex` | 仅限这份已锁定的 VNDK 30 APEX，保留原签名封装 |

## 设备私有归档

经设备所有人授权，原始 1154 回读的 `keystore.img`、`vm-keystore.img` 和私有校验清单位于 `inputs/private/vrx_1154/`。Windows ACL 仅允许当前用户及 SYSTEM。两份分区保持原样，不能据此判断其中的密钥是否可导出或可供其他设备使用。它们不进入 Git、公共资料索引、镜像装配或签名流程。迁移时应在受控的本机位置单独保管，避免上传和共享。

Quest Pro 原厂 `CompanionServer.apk` 自带两份 PKCS#12 资源，曾从 APK 解到历史分析目录。已逐字节核实那两份旧文件，按原 APK 内容归档至 `inputs/private/quest_pro_v74/CompanionServer/res/raw/`，和 VRX 的分区备份分开。这两份应用资源不代表设备专属密钥。全程只核对不透明文件，不解密、不导入系统证书库、不用于签名。

PowerShell 7 下 `./tools/archive_device_keystores.ps1` 仅核验本地四份副本、各自的私有清单与 ACL。只有首次归档或补缺时才使用 `-ImportStock`。导入需要原始 1154 回读和已展开的 Quest Pro 原厂 APK，不替换已有文件。

## 校验与恢复

在工程根目录运行。校验读取两套 ZIP 的 payload 和 VRX 原始 super，核对 15 个动态分区的内容、20 份直用分区和 5 个从 VRX 原厂 VNDK 提取的链接库。校验 Quest 3 的本地分区副本使用下方第三条命令。

```powershell
.\toolchain\local\python310\python.exe -I -B tools/verify_factory_inputs.py
.\toolchain\local\python310\python.exe -I -B tools/verify_factory_inputs.py --restore-missing
.\toolchain\local\python310\python.exe -I -B tools/materialize_quest_ota.py
```

第一条只读。第二条只补齐缺失的 Quest Pro 和 VRX 动态分区及链接库。第三条从两套 OTA 补齐 Quest 3 分区、两套 OTA 成员和其余固件。已有文件校验失败时会停止，不覆盖。完整性依据见[原件锁](../manifests/factory-systems.lock.json)、[分区锁](../manifests/local-inputs.lock.json)、[直用分区](../tests/stock_partitions/)。

开发签名、Android SDK / NDK、编译头文件、Python 模块和 ext4 工具已存放于项目忽略目录，迁移时须一并保留。固件归档不会生成这些开发依赖。新构建从 [PoseGateway 源码](../docs/POSE_GATEWAY.md)编译 APK。旧成品、历史资料和 12 月 18 日 B 槽回读均不参与新装配。

## 原厂配套分区的来源

`.\vrx.ps1 build -IncludeStock` 导出全部系统镜像及 56 张配套镜像。其中 20 张来自 `inputs/blobs/vrx_1154/factory/`，其余 36 张来自 `reference/local/vrx_1154/partitions/`。原厂分区范围按 `reference/local/vrx_1154/layout/` 的清单核对。后两处资料由[补充固件锁](../manifests/vrx-firmware-reference.lock.json)约束。单张导出示例见[工程首页](../README.md)。

## 单独导出 20 份原厂直用分区

仅在需要核对原厂直用分区时运行。五张 B 槽逻辑镜像的日常构建不需要另行导出这些副本。

```powershell
.\toolchain\local\python310\python.exe -I -B tools/stage_vrx_stock_partitions.py --run-name stock-fresh-example
.\toolchain\local\python310\python.exe -I -B -m unittest discover -s tests/stock_partitions -v
```

从 `inputs/blobs/vrx_1154/factory/` 读取 boot、recovery、dtbo、dsp、bluetooth、aop、qupfw、modem、vm-linux、vm-system 各自的 A/B 原件。仅写新目录 `out/<run-name>/`，复制前后逐份核对大小和 SHA-256。以 `result.json` 的 `stock_partitions_staged` 为本项完成标志。输出不包含 super、用户数据或刷机脚本。
