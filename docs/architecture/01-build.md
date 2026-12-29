# 01　从原厂输入到可替换的镜像

[系统总图](README.md)　·　[下一页 · 追踪](02-tracking.md)

[vrx.ps1](../../vrx.ps1) 选择目标，[build_sources.py](../../tools/build_sources.py) 解析各目标的依赖图并并发执行互不依赖的目标。默认最多 4 路，`-Jobs N` 可调整，`-Jobs 1` 串行。依赖边是硬性汇合点：目标只在全部前置目标完成后启动；任一目标失败后不再启动新目标，并等待在途目标退出。下图只连出主要输入，底板和辅助输入见表。每个目标可以独立构建。

```mermaid
flowchart TB
    qp["Quest Pro v74"]:::quest
    len["VRX S1154"]:::vrx
    cal["本机 persist 与签名材料"]:::file
    jar["修改 services.jar"]:::patch
    art["目标 ART 编译"]:::bridge
    hw["服务、校准和配置"]:::bridge
    apex["重建 com.meta.xr.apex"]:::patch
    sys["system"]:::file
    ext["system_ext"]:::file
    prod["product"]:::file
    vendor["vendor"]:::file
    odm["odm"]:::file
    export["build_firmware.py"]:::bridge
    logical["单张逻辑镜像"]:::file
    superimg["super.img · 6 GiB"]:::file
    qp --> jar --> art
    qp -->|系统底板| sys
    art --> sys
    art --> ext
    qp -->|扩展底板| ext
    qp --> prod
    len --> hw
    cal --> hw
    hw --> ext
    qp -->|XR 运行时| apex
    len -->|显示参数| apex
    apex --> odm
    len --> odm
    len --> vendor
    sys --> export
    ext --> export
    prod --> export
    vendor --> export
    odm --> export
    export --> logical
    export --> superimg
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef patch fill:#F1E8FF,stroke:#8455BA,color:#492373
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

## 五张镜像的责任边界

| 镜像和配方 | 起点 | 主要改动与交叉输入 |
| --- | --- | --- |
| [system](../../recipes/images/system_b/build_system_b.py) | Quest Pro SYSTEM | [底板](../../recipes/images/system_base/build_system_base.py)还读取 Quest vendor、VRX system_ext 和锁定的 Google VNDK v30 APEX。适配 Composer 2.3 兼容矩阵，装入 [services.jar](../../recipes/images/system_services_jar/build_services_jar.py) 与 ART 成员，处理 watchdogd 启动项并选择带环手柄光学追踪。最终阶段按 `-AdbMode` 写入 ADB 策略，默认 `open-dev`：USB ADB 默认开启、`ro.adb.secure=0`、默认 Root shell、移除 `/adb_keys`，并只增加标准 `adbd → su` 调试切换规则；显式 `-AdbMode secure` 保留固定主机公钥认证。 |
| [system_ext](../../recipes/images/system_ext_b/build_system_ext_b.py) | [Quest Pro SYSTEM_EXT 与最终清单](../../recipes/images/system_ext_b/layout.lock.json) | 汇集相机、IMU、手柄、校准、追踪、MR、XRCB、配置和 ART。`collect` 对 60 个成员检查来源与重复项。安装 GPIO 键位，核对原厂 Guardian。直接从原厂写入当前成员，保留共享页归属检查。 |
| [product](../../recipes/images/product_b/build_product_b.py) | Quest Pro PRODUCT | 设置 4560 视口和单垂直切片，移除两份硬件声明。 |
| [vendor](../../recipes/images/vendor_b/build_vendor_b.py) | VRX S1154 VENDOR | 核对 Quest 依赖，调整 CVP、Nordic、DisplayConfig 标签、文件上下文和可选 poweropt 启动项。保留 VRX 驱动侧。 |
| [odm](../../recipes/images/odm_b/build_odm_b.py) | VRX S1154 ODM | 从 Quest ODM 重建 [XR APEX](../../recipes/images/odm_apex/build_xr_apex.py)，配置 OpenXR 运行时指向，装入时钟 HAL、QVR 辅助程序、SSC 温度服务和策略。 |

[ART 配方](../../recipes/images/system_art/build_system_art.py)有两种执行环境。默认 `-ArtBackend windows` 在主机运行目标编译器，`-ArtBackend quest` 使用 USB 头显临时编译。两条路径都向 SYSTEM 和 SYSTEM_EXT 提供成员。主机离线构建无需连接头显。

## 输入与导出规则

- [输入目录](../../inputs/README.md)中的 `quest_pro_v74` 和 `vrx_1154` 是主供体。Quest 3 v74 用于[机身键对照](../../recipes/images/system_ext_b/test_build_system_ext_b.py)与[显示库对照](../../recipes/images/odm_apex/test_compositor_timing.py)。S1188 是调试参考，默认五张配方没有切换到 S1188 底板。
- `inputs/device` 保存在私有 Git 仓库，包含参考机校准和签名相关材料。`inputs/dependencies`、构建所需原厂文件和 `toolchain/local` 由 `.\vrx.ps1 import-assets` 从锁定的资源包恢复。手柄配对界面由 [Java 源码构建并签名](../../src/system_ext/pose_gateway/build_pose_gateway.py)。回读镜像只用于比较。
- [固件导出](../../tools/build_firmware.py)默认用 S1154 的 super 几何。一个 super 有十个逻辑分区表项，默认 B 的五项有数据，A 的五项大小为零。选 `super-a` 时交换布局。设备原有 boot、引导链、用户数据和校准不在这五张逻辑镜像内。
- 默认导出与 S1154 原厂比较后有变化的镜像，`manifest.json` 记录导出和跳过项。`-IncludeStock` 才附带 56 张原厂配套镜像。`-Image system_ext.img` 等单图目标只导出所选文件，不重写已有 super。
- `open-dev` 是面向开源开发和测试的默认值，任何能接触 USB 的主机都可取得 Root；不要把该默认值当作面向普通用户的安全配置。最终 `system-b` 不携带固定 `/adb_keys`，`system-base` 的锁定中间态会在最终阶段被转换。

## 开发核对

```powershell
.\vrx.ps1 plan -Target firmware
.\vrx.ps1 plan -Target system-ext-b
.\vrx.ps1 build -Target system-b -Jobs 4
```

`plan` 输出保持依赖顺序，实际执行按依赖图并发。用 [verify_b_image_pair.py](../../tools/verify_b_image_pair.py) 区分开发单图和两轮对照。文件系统检查、装配成员校验、设备实际加载和佩戴体验分别记录。
