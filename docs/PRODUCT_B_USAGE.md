# PRODUCT_B 构建与核验

```powershell
.\vrx.ps1 plan -Target product-b
.\vrx.ps1 build -Target product-b -RunName product-first
.\vrx.ps1 build -Target product-b -RunName product-second
.\vrx.ps1 verify -Target product-b -RunName product-first -SecondRunName product-second
```

[构建脚本](../recipes/images/product_b/build_product_b.py)从 `inputs/quest_pro_v74/partitions/quest_product.img` 读取原厂 PRODUCT。每次输出 `out/product/source-<运行名>/product.candidate.img`。

## 改动范围

1. 在 `/etc/build.prop` 将 `persist.sys.usb.config=none` 改为 `adb`，保留文件属性与 SELinux 标签。
2. 把 `ro.ovr.timewarpViewportWidth` 从 3600 调整为 4560。
3. 移除 `/etc/permissions/oculus.hardware.vr.eyetracking.xml` 和 `/etc/permissions/oculus.hardware.vr.facetracking.xml` 两份硬件声明。

脚本按顺序执行并逐步核对摘要。USB 属性和两次写入时间都会影响整图。必须通过[完整字节和文件系统核验](B_SLOT_VERIFICATION_STATUS.md)。视口宽度正确只能证明配置匹配，双眼显示由用户实测。

## 排查

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B -m unittest discover -s recipes/images/product_b
& $py -I -B tests/product_contract/check_product_contract.py --candidate out/product/source-product-first/product.candidate.img
```

[专项测试](../tests/README.md)另有布局差分、资源合同和容量检查。`verify_product_receipt.py` 只核对指定范围的组件记录。
