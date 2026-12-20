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
3. 设置 `ro.ovr.sliceCountY=1`，让合成器沿竖直方向整幅调度，去掉画面中线处分开提交上下两段的边界。保留双眼布局、镜片畸变网格和原厂标定。
4. 把 `persist.oculus.auto_stationary_in_vr_home` 和 `persist.oculus.auto_stationary_in_vr_home_v2` 的默认值设为 `0`。保留原厂 Guardian 的地面设置、房间数据和安全边界。
5. 移除 `/etc/permissions/oculus.hardware.vr.eyetracking.xml` 和 `/etc/permissions/oculus.hardware.vr.facetracking.xml` 两份硬件声明。

构建时一次写入上述属性，逐项核对原厂文件和生成结果，检查目录树、文件属性与文件系统。开发版可单独运行 `.\vrx.ps1 verify -Target product-b -RunName product-first`。双眼显示和运动时的清晰度由用户在头显内验收。

## 转头时画面上下错开

Quest Pro v74 的原厂 PRODUCT 没有指定竖直分段数。该版本 VrDriver 在从上到下扫描的路径上默认分两段。Quest 3 v74 显式配置为三段。VRX 的合成视口为 4560 × 2280，目标刷新率为 90 Hz。工程在 VRX 上选用一段。[选择逻辑测试](../recipes/images/product_b/test_build_product_b.py)使用项目内 Quest Pro 的原厂代码验证默认值、产品配置和临时覆盖的优先级。

`debug.oculus.sliceCountY` 优先于 `ro.ovr.sliceCountY`，由合成器在初始化时读取。单纯摘戴可能只让追踪进入待机。判断配置是否重新加载时，需在日志中看到旧 `CompositorVR` 退出和新实例创建。

本机临时设为一段、短按电源熄屏再唤醒后，用户确认中央横线消失。验收固件时需在无临时覆盖的启动环境下确认产品属性生效，分别检查横线和快速转头时的颗粒感。

## 地面和原地边界

两套 v74 原厂 Guardian 的功能表都包含这两个属性。离线测试检查属性名称并执行原厂的数值选择逻辑。旧日志中 Guardian 曾直接创建无锚点的原地边界，缺少用户首选地面时使用相对头显 `-1.22 m` 的估计值。关闭这两项快捷设置后，仍需实机检查新建边界和手动重设地面两个入口。已有持久属性可能覆盖默认值，已有房间也可能直接复用。先读取生效值和日志，保留现有地图。

分别验收手柄设地面、原地圆形边界预览与确认、房间模式手绘范围以及重新定位。原地模式的圆形预览和手绘房间轮廓各有独立流程。`audit_tracking_sessions.py` 区分自动跳过、默认高度、手动高度和锚点失败。仅有 6DoF 或地图定位成功仍无法证明地面正确。

## 排查

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B -m unittest discover -s recipes/images/product_b
& $py -I -B tests/product_contract/check_product_contract.py --candidate out/product/source-product-first/product.candidate.img
```

[专项测试](../tests/README.md)另有布局差分、资源合同和容量检查。`verify_product_receipt.py` 只核对指定范围的组件记录。
