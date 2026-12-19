# SYSTEM/VENDOR 重建支线：普通显示检查工具

这条支线目前交付 **可从源码离线重新编译的显示诊断工具**，不是完整 SYSTEM/VENDOR 镜像。没有创建、修补、刷写任何系统镜像，也没有运行 Android 程序或连接头显。

## 已纳入的实际源码

`test_vrx_meta_display.cpp` 与已有源码逐字节一致。运行时逻辑会调用显示 HAL 查询刷新率，并仅在默认和活动值均为 90Hz 时请求同一个 90Hz 模式。因此**编译成功不等于允许运行**；本次完全没有运行。它不包含校准数据，不修改访问策略，也不做 USB 授权/看门狗变更。

## 干净输出目录重新构建

在项目根目录执行：

```powershell
python -B src/system_vendor_rebuild/build_display_check.py --run-name display-check-first
```

再执行一次时换一个新名字，例如 `display-check-second`。脚本拒绝覆盖已有目录，所有输出都在 `out/system_vendor_rebuild/<run-name>/`。不导入历史构建脚本，不读取旧 ELF、不把旧镜像用作输入。输入使用工程内已有的 NDK r27d、AOSP 头文件包和原厂 GSI VNDK30 链接库；检查关键输入的 SHA-256，并去除可注入外部编译头/库的环境变量。

输出：
- `meta_display_check`：AArch64 ELF64，API 32。
- `verification.json`：源码/产物散列、依赖及明确的验收边界。
- `staging/`：本次头文件、链接库和临时编译目录。

历史独立诊断工具只提供比较用 SHA-256：
`6d193dcbb08aa4218ca2f4a0ba073b00c7774b14a5bb04451901d4de92403eee`

它不是必须覆盖到 ROM 的产物，不能充当系统分区复建成果。

## 剩余完整镜像缺口

1. 当前没有独立、已完整审阅的 SYSTEM/VENDOR 全分区配方。历史配方继承了旧试验镜像及访问/安全策略变更，不能直接执行它们来充数。
2. 本工具只检查显示接口，未重新编译原厂/改版 composer，也未证明其运行时 ABI 和 VRX 实际画面正确。
3. 不复制59文件硬件核验清单作为新进展。那只是已核验的原厂硬件子集，不能替代分区的全部源码/生成规则。
4. 系统/厂商镜像、全包、super、A/B、实机回读逐字节验收仍未通过；本支线报告显式 `system_image_built=false` 和 `vendor_image_built=false`。
5. 这不是操作系统级隔离构建。使用本机 Python 与 Windows 主机，完整工具链闭包仍需总工程独立验收。
