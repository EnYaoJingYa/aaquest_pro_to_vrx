# Quest Pro 系统移植到 ThinkReality VRX

用 PowerShell 7 在工程根目录运行 [vrx.ps1](vrx.ps1)。日常按功能和分区选目标，无需选择开发版本。所有命令都在本机离线执行，范围限 B 槽五张镜像。

**从这里开始**　[脚本与参数速查](docs/SCRIPTS.md) · [源码位置](src/README.md) · [输入清单](inputs/README.md) · [验收状态](docs/B_SLOT_VERIFICATION_STATUS.md)

## 找脚本和看执行顺序

```powershell
.\vrx.ps1 list
.\vrx.ps1 list -Search 手柄
.\vrx.ps1 scripts -Search camera
.\vrx.ps1 plan -Target system-ext-b
```

`list` 查可构建的目标。`scripts` 查脚本路径、对应目标、工具用途或测试命令。`plan` 按实际顺序列出目标及依赖，省略 `-Target` 可预览五张镜像。这三项都不创建输出，可加 `-Json`。

## 选一项构建

```powershell
.\vrx.ps1 check
.\vrx.ps1 test
.\vrx.ps1 build -Target imu-library,imu-service -RunName imu-check
```

运行名用 1 至 21 个小写字母、数字或连字符，以字母或数字开头。每次构建换一个名称，多个目标用英文逗号分隔。`verify` 只接受整图目标。

| 构建目标 | 主要内容 | `out/` 下的正式输出 |
| --- | --- | --- |
| [system-b](docs/SYSTEM_B_USAGE.md) | 系统底板、框架与 ART | `system_b/source-<运行名>/system_b.img` |
| [system-ext-b](docs/SYSTEM_EXT_B_USAGE.md) | IMU、相机、手柄、追踪和服务 | `system_ext_b/source-<运行名>/system_ext_b.img` |
| [product-b](docs/PRODUCT_B_USAGE.md) | 双眼视口和硬件声明 | `product/source-<运行名>/product.candidate.img` |
| [vendor-b](docs/VENDOR_B_USAGE.md) | 设备接口、标签和资源 | `vendor_b/source-<运行名>/vendor.candidate.img` |
| [odm-b](docs/ODM_B_USAGE.md) | XR、时钟、传感器和设备策略 | `odm_b/source-<运行名>/odm.img` |

## 构建并核验全部五张镜像

```powershell
.\vrx.ps1 plan
.\vrx.ps1 build -RunName rebuild-a
.\vrx.ps1 build -RunName rebuild-b
.\vrx.ps1 verify -RunName rebuild-a -SecondRunName rebuild-b
```

`rebuild-a` 和 `rebuild-b` 是两次运行名，目标都是 B 槽。单分区复验时，给上面三条构建和验收命令都加上同一个 `-Target`。每轮共享依赖只执行一次。查看 `out/source_build/<运行名>/result.json` 了解本次实际执行的脚本。验证器对比两次独立输出，并分别核对 [12 月 18 日手动回读](docs/LOCAL_MANUAL_REFERENCE.md) 的 B 基础层。回读只用于验收，不合并 COW。

**当前进度**　五张 B 槽镜像均已从头独立构建两次。两轮互比、各自对 12 月 18 日 B 基础层逐字节比较均为零差异。SYSTEM_EXT 使用当轮源码编译的 [PoseGateway](docs/POSE_GATEWAY.md)。详见[离线验收结果](docs/B_SLOT_VERIFICATION_STATUS.md)。[实机功能](docs/FUNCTIONAL_ACCEPTANCE.md)仍待验证。

## 迁移开发环境

复制工程时保留 `inputs/blobs/`、`inputs/private/`、`toolchain/local/` 和 `reference/local/` 及访问权限。使用 Windows x64 和 ASCII 路径。迁移后运行 `.\vrx.ps1 check -Full`。Git 只管理源码、配方、锁、测试和文档。

- [原厂分区与逆向资料](reference/README.md)和[本机索引](reference/local/INDEX.html)覆盖 Quest Pro v74、Quest 3 v74 和 VRX 1154。另用已批准的原版 Google VNDK 30 APEX。校准来自锁定的本机 persist。
- [Python 与 Unicorn](docs/LOCAL_PYTHON.md)、[Android 工具链](docs/LOCAL_ANDROID_SDK.md)与本机签名凭据在工程本地使用。
- [镜像配方](recipes/images/README.md)和[专项测试](tests/README.md)用于定位失败。当前入口不刷机，不生成整套 A/B 包。
