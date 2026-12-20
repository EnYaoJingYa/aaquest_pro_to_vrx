# 镜像配方与组件核对

平时从[工程入口](../../README.md)统一构建。分区说明记录正式输入、命令和整体验收。本页用于定位组件或单独排查配方。下列命令均在工程根目录执行，使用新的运行名。

| 分区 | 整图配方 | 需要单独排查的环节 |
| --- | --- | --- |
| SYSTEM | [离线装配](../../docs/SYSTEM_B_USAGE.md) | [底板](../../docs/SYSTEM_B_USAGE.md#base)、[ART](../../docs/SYSTEM_B_USAGE.md#art)、下方的两文件核对 |
| SYSTEM_EXT | [离线装配与验收](../../docs/SYSTEM_EXT_B_USAGE.md) | [60 个成员](../../docs/SYSTEM_EXT_B_USAGE.md#members)、[相机和 IMU](../../docs/SYSTEM_EXT_B_CAMERA_USAGE.md) |
| PRODUCT | [构建与核验](../../docs/PRODUCT_B_USAGE.md) | [写入规则](product_b/build_product_b.py)，包括坐标宽度 4560 及移除眼动和面捕两项声明 |
| VENDOR | [构建与核验](../../docs/VENDOR_B_USAGE.md) | [分阶段规则](vendor_b/build_vendor_b.py)、[59 个硬件文件与差分](../../tests/vendor/README.md) |
| ODM | [整图及 XR APEX](../../docs/ODM_B_USAGE.md) | [时钟接口](odm_clocks_manifest/generate_odm_clocks_manifest.py)、[传感器和控制器](../../src/README.md) |

## 固件导出

[固件装配器](../../tools/build_firmware.py)读取同一运行名下的五张分区镜像和构建记录，校验大小和摘要，组装 `super.img` 后重新解析各份主备元数据，逐字节核对已分配的数据范围。默认按原厂摘要筛选独立输出，未变化的逻辑分区仍参与 super 装配。使用 `-IncludeStock` 可额外导出未改变的分区和原厂配套镜像。运行命令及输出位置见[工程首页](../../README.md)。

## SYSTEM 两文件核对

[原厂 VNDK 30 APEX](system_vndk/build_system_vndk.py) 的锁定 SHA-256 为 `cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a`。[Composer 矩阵](system_composer/build_system_composer.py) 从 Quest 原厂矩阵生成设备兼容声明。[两文件配方](system_overlay/build_system_overlay.py) 生成确定性的 USTAR，条目均为 0644、0:0。

- `system/apex/com.android.vndk.v30.apex`
- `system/etc/vintf/compatibility_matrix.device.xml`

三个入口均接受 `build --run-name <新名称>` 和 `verify --run-name <已有名称>`。退出 0 表示所选组件通过，1 表示不匹配，2 表示输入或证据无效。该测试不写入目标镜像。

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B recipes/images/system_overlay/build_system_overlay.py build --run-name overlay-01
& $py -I -B recipes/images/system_overlay/build_system_overlay.py verify --run-name overlay-01
```

[ext4 预检](system_ext4_preflight/check_system_ext4_capacity.py)只检查工具能力与两文件空间。扣除文件系统外的 4,561 块，模型余量为 365 块，实际分配仍需整图核对。实际预检退出 1 表示仍待确认，退出 2 表示输入或环境不可用。`--self-test` 仅测分类逻辑。

## VRX 原厂与改动项

- [原厂 VENDOR 基线](vendor_stock/build_vendor_stock.py) 加 `--run-name stock-01`，只从锁定 1154 super 的 B 表和 vendor_b 范围重建 874,868,736 字节。检查 `out/vendor-stock/stock-01/receipt.json` 的分区表、读回摘要、文件系统和 59 个文件。
- [音量表](vendor_volume_tables/extract_vendor_volume_tables.py) 提取原厂 `/etc/default_volume_tables.xml`，核对 5,133 字节与 0644 权限。
- [ODM 时钟清单](odm_clocks_manifest/generate_odm_clocks_manifest.py) 生成 224 字节 `/etc/vintf/manifest.xml`，SHA-256 为 `ab4af4376b0a5d0235da8acb3725bf0375edc7b4c00686305a15646f702e495a`。只检查接口声明，不改变设备时钟。时钟和音量表分别用 `build --run-dir <新路径>` 生成，再以 `verify --run-dir <同一路径>` 核对。

九项未改动的影音与显示资源另做两次独立提取，验证器比较内容、时间、所有者、权限、链接数和块范围。

```powershell
$one = & $py -B recipes/images/vendor_multimedia/build_vendor_multimedia.py | ConvertFrom-Json
$two = & $py -B recipes/images/vendor_multimedia/build_vendor_multimedia.py | ConvertFrom-Json
& $py -B recipes/images/vendor_multimedia/verify_vendor_multimedia.py --candidate $one.archive --repeat $two.archive
```

原厂直用分区另见[输入说明](../../inputs/README.md)。分项通过只记在对应组件下，五张整图按[验收记录](../../docs/B_SLOT_VERIFICATION_STATUS.md)分别核对。
