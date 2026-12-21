# PRODUCT_B 构建与核验

```powershell
.\vrx.ps1 plan -Target product-b
.\vrx.ps1 build -Target product-b -RunName product-first
.\vrx.ps1 verify -Target product-b -RunName product-first
```

[构建脚本](../recipes/images/product_b/build_product_b.py)从 `inputs/quest_pro_v74/partitions/quest_product.img` 读取原厂 PRODUCT。每次输出 `out/product/source-<运行名>/product.candidate.img`。

## 改动范围

1. 在 `/etc/build.prop` 将 `persist.sys.usb.config=none` 改为 `adb`，保留文件属性与 SELinux 标签。
2. 把 `ro.ovr.timewarpViewportWidth` 从 3600 调整为 4560。
3. 设置 `ro.ovr.sliceCountY=1`，让合成器沿竖直方向整幅调度，去掉画面中线处分开提交上下两段的边界。保留双眼布局、镜片畸变网格和原厂标定。
4. 移除 `/etc/permissions/oculus.hardware.vr.eyetracking.xml` 和 `/etc/permissions/oculus.hardware.vr.facetracking.xml` 两份硬件声明。

构建时一次写入上述属性，逐项核对原厂文件和生成结果，检查目录树、文件属性与文件系统。开发版可单独运行 `.\vrx.ps1 verify -Target product-b -RunName product-first`。双眼显示和运动时的清晰度由用户在头显内验收。

## 转头时画面上下错开

Quest Pro v74 的原厂 PRODUCT 没有指定竖直分段数。该版本 VrDriver 在从上到下扫描的路径上默认分两段。Quest 3 v74 显式配置为三段。VRX 的合成视口为 4560 × 2280，目标刷新率为 90 Hz。工程在 VRX 上选用一段。[选择逻辑测试](../recipes/images/product_b/test_build_product_b.py)使用项目内 Quest Pro 的原厂代码验证默认值、产品配置和临时覆盖的优先级。

`debug.oculus.sliceCountY` 优先于 `ro.ovr.sliceCountY`，由合成器在初始化时读取。单纯摘戴可能只让追踪进入待机。判断配置是否重新加载时，需在日志中看到旧 `CompositorVR` 退出和新实例创建。

本机临时设为一段、短按电源熄屏再唤醒后，用户确认中央横线消失。验收固件时需在无临时覆盖的启动环境下确认产品属性生效，分别检查横线和快速转头时的颗粒感。

## 地面和原地边界

PRODUCT 不设置自动原地边界的开关。原厂 Guardian 根据机型、用户偏好和已存地图决定是否沿用边界，镜像构建不改变设备已有数据。

分别验收手柄设地面、原地圆形边界预览与确认、房间模式手绘范围以及重新定位。原地模式的圆形预览和手绘房间轮廓各有独立流程。`audit_tracking_sessions.py` 区分自动跳过、默认高度、手动高度和锚点失败。仅有 6DoF 或地图定位成功仍无法证明地面正确。

## 排查

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B -m unittest discover -s recipes/images/product_b
& $py -I -B tests/product_contract/check_product_contract.py --candidate out/product/source-product-first/product.candidate.img
```

[专项测试](../tests/README.md)另有布局差分、资源合同和容量检查。`verify_product_receipt.py` 只核对指定范围的组件记录。
