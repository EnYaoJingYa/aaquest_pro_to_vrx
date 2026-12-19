# PRODUCT_B 离线构建与验收说明

在 Windows 工程根目录执行：

`E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx\aaquest_pro_to_vrx`

## 当前结果：2026-12-18 B 基础层已精确重建

当前配方从锁定的 Quest Pro v74 原厂 `quest_product.img` 直接生成：

- 大小：**339,931,136 字节**
- SHA-256：`6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d`
- 与 12 月 18 日手动回读的 `product_b` 基础层比较：**0 字节差异**
- `e2fsck -fn`：退出码 `0`

对应新构建输出：

- `out/product/product-exact-b-test/product.candidate.img`
- `out/product/product-exact-b-test/result.json`
- 独立比较：`candidate_vs_manual_b_base.differing_bytes = 0`，退出码 `0`

第二次在全新目录通过统一入口生成。下面是这次构建和双份只读验收的命令，重新构建时须更换运行名。

```powershell
python -I -B tools/build_sources.py --lanes product --run-name exact-b-second
python -I -B tools/verify_b_image_pair.py product_b out/product/product-exact-b-test out/product/source-exact-b-second
```

两份输出互比并各自与手动回读逐字节一致。两次全树核对均覆盖 206 条路径及 33 组共享块，`e2fsck -fn` 均退出 0。结论限于 PRODUCT_B 线性基础层。

## 源码规则与历史来源

配方只把锁定原厂镜像当构建输入，历史父镜像只用于核对阶段身份和时间来源：

1. **原厂输入**

   `inputs/blobs/quest_pro_v74/quest_product.img`，SHA-256
   `4752ae78d0cf103ad5a2849b26209879cefec362f22d663878832af079fc28da`

2. **V2 / `probe_usb_v2` 规则**

   把 `/etc/build.prop` 的 `persist.sys.usb.config=none` 改为 `adb`，保留
   Quest 系统文件属性和 SELinux 标签。历史 `probe_usb_v2` 构建时间为
   `2026-11-16T14:10:20Z`，阶段镜像 SHA-256：
   `d496483c7dc33a2dfa10d49d21bb485176735fe1df31c98fe7b7527f9f05eb76`

3. **TimeWarp 规则**

   在同一文件把 `ro.ovr.timewarpViewportWidth=3600` 改为 `4560`。历史
   `probe_usb_vrx_timewarp_native` 阶段镜像 SHA-256：
   `34d454887be1f89ec79d29c7afe899f0bfbf02904804962ab13a214ea75eff69`

4. **12 月 15 日清理规则**

   删除两份 VRX 不支持的硬件能力声明：

   - `/etc/permissions/oculus.hardware.vr.eyetracking.xml`
   - `/etc/permissions/oculus.hardware.vr.facetracking.xml`

   历史 `offline_vrx_product_features_20261215` 构建时间为
   `2026-12-14T17:00:13Z`。最终镜像即
   `6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d`。

历史 49 字节差异对应的旧候选 `a78810cd…c9217` 及旧比较回执仍保留为历史
记录；新配方已经补齐此前遗漏的 USB-ADB 规则和两段可追溯的 debugfs 写入时间。

## 构建入口

### 统一源码入口

```powershell
python -B tools/build_sources.py --lanes product --run-name product-b-new
```

### 独立驱动

使用 Windows x64 Python 3.10；每次换一个未使用的 `run-...` 名称：

```powershell
python -I -B tools/build_v365_offline.py `
  --mode components --targets product --run-name run-product-b-exact
```

输出：

- 驱动回执：`out/independent_build/<运行名>/result.json`
- 候选镜像：`out/independent_build/<运行名>/product/project/out/product/driver/product.candidate.img`
- 配方回执：同目录 `result.json`

### 单独运行公式

```powershell
python -I -B -u recipes/images/product/build_product.py `
  --source inputs/blobs/quest_pro_v74/quest_product.img `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --output out/product/product-b-local-new
```

`--features-only` 保留旧的有限诊断模式，只删除两份 XML，不应用 USB-ADB 和
显示视口规则，不用于精确重建 PRODUCT_B。

## 只读比较

```powershell
python -I -B tests/product_recovery_20261218/compare_product_layout.py `
  --candidate out/product/product-exact-b-test/product.candidate.img `
  --reviewed-b-table-sha256 b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb
```

退出 `0` 表示 339,931,136 字节全部相等。比较器只读 12 月 18 日手动回读和
候选，不把回读写进构建。

## 测试

```powershell
python -I -B recipes/images/product/test_product.py
python -I -B recipes/images/product/test_product_receipt.py
python -I -B tests/v365_driver/test_driver.py
python -I -B tests/product_recovery_20261218/test_compare_product_layout.py
```

## 仍需区分的验收层级

- 已通过：PRODUCT_B 基础层的离线源码重建、完整 SHA-256 与逐字节比较、只读
  `e2fsck`。
- 未包含：`product_b-cow` 合并运行态、A 槽、完整五分区包、设备刷写。
- 未进行：真机启动、应用运行、透视/追踪或性能验证。
- 当前仍有安全策略和 AVB 尾部不修改的边界；该镜像不是刷机交付包。
