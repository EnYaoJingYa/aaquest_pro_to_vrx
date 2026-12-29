# 开发环境准备

GitHub 仓库包含源码、配方、测试、文档、设备校准和签名材料。`aaquest_pro_to_vrx_dev_assets.zip` 是不包含源码的外部资源包，只包含工具链、构建所需原厂分区与文件，以及确认版逆向资料。下载方式和完整操作步骤以主 [README](../README.md) 的“开发者快速开始”为准。

## 首次准备

要求 Windows x64、PowerShell 7、ASCII 工程路径和至少 60 GiB 可用空间。

```powershell
git clone https://github.com/EnYaoJingYa/aaquest_pro_to_vrx.git
cd aaquest_pro_to_vrx
.\vrx.ps1 import-assets -Archive D:\Downloads\aaquest_pro_to_vrx_dev_assets.zip
.\vrx.ps1 check
.\vrx.ps1 test
```

`import-assets` 会先按 [资源包锁](../manifests/developer-assets.json) 核对文件大小和 SHA-256，只允许解压 `inputs/`、`toolchain/local/` 和 `reference/local/`，拒绝绝对路径和目录穿越。已有不同资源时可以加 `-Force` 覆盖。

如果压缩包位于工程目录或其上级目录，并且名称仍为 `aaquest_pro_to_vrx_dev_assets.zip`，可以省略 `-Archive`。也可以通过环境变量指定路径：

```powershell
$env:VRX_DEV_ASSET_ARCHIVE = 'D:\vrx-assets\aaquest_pro_to_vrx_dev_assets.zip'
.\vrx.ps1 import-assets
```

## 日常命令

```powershell
.\vrx.ps1 check
.\vrx.ps1 test
.\vrx.ps1 plan -Target system-ext-b
.\vrx.ps1 build -Target system-ext-b -RunName dev-001
.\vrx.ps1 build -Target system-b -Jobs 4
```

`check` 核对项目 Python/Unicorn 和 Android SDK。`check -Full` 还核对完整历史回读、全套原厂资料和资料索引；该模式需要额外保留 `reference/local/acceptance` 等历史材料，不是日常开发必需项。

## 资源包内容

包含：

- `toolchain/local/`：CPython/Unicorn、Android SDK 子集、NDK、ext4 与链接工具。
- `inputs/dependencies/`：锁定的 VNDK 30 APEX 和头文件。
- `inputs/quest_pro_v74/`：五张主分区以及构建和测试直接读取的原厂文件。
- `inputs/vrx_1154/`：原始 `super.img`、五张 B 槽逻辑分区、DTBO 和构建直接读取的原厂文件。
- `inputs/quest3_v74/`：机身键和显示/控制器测试需要的三个原厂文件。
- `reference/local/` 中已确认的 Quest Pro、VRX S1154、Quest 3、Quest 2、S1188 和跨系统逆向资料。

不包含源码、`out/`、验收用 12 月 18 日 `super.img`、V365 参考、`unconfirmed/`、额外 56 张刷机分区和研究索引 HTML。以上内容不属于五张开发镜像和日常测试的执行依赖。

## 设备资料

`inputs/device/` 提交在 GitHub 仓库中，包括开发签名材料、VRX S1154 persist 校准、keystore 镜像和 Quest CompanionServer 资源。当前仓库为公开仓库，这些内容对所有访问者可见；将它们用于非开发用途或公开分发前，应重新评估签名凭据和设备私有数据的风险。文件一旦进入 Git 历史，只删除当前文件不足以清除历史副本。

多个实体 VRX 的工厂校准并不相同。当前仓库中的校准对应锁定的 S1154 参考设备；给另一台设备构建相机和 IMU 派生成员前，应使用该设备自己的校准替换并重新核对，不能把参考机校准当作通用参数。
