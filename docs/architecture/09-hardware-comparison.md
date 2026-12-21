# Lenovo ThinkReality VRX、Quest 2、Quest 3、Quest Pro 硬件对照清单

[VRX 机型定义](README.md) · [原厂组件依据](07-review.md) · [运行控制图](08-runtime.md)

对照范围为四款量产头显及各自的原配手柄。Quest 3 不含 Quest 3S。相机数量按独立成像器件计，红外灯、投影器和手柄上的相机分别统计。

| 对比项目 | 与 VRX 最接近的机型 | 相同点 | 主要差别 |
| --- | --- | --- | --- |
| 主芯片与内存 | Quest Pro | 骁龙 XR2+ Gen 1、12 GB 内存 | 屏幕、相机组合、手柄不同 |
| 四颗外向追踪相机 | Quest 2 | 原厂配置均为 4 颗 OV7251 | 镜头、安装位置和同步电路未证实相同 |
| 原配手柄 | Quest 2 | 带红外灯环，头显观测灯珠，手柄提供惯性数据 | VRX 每只配置 14 颗灯，Quest 2 资料记载每只 15 颗 |
| 外向相机组合 | Quest 3 | 4 颗追踪相机、2 颗彩色相机 | 两类相机的具体型号组合不同，Quest 3 另有深度投影器 |
| 显示和光学 | Quest 3、Quest Pro | 双屏、Pancake 镜片 | VRX 每眼 2280 × 2280，三款 Quest 均不同 |
| 电池布局 | Quest Pro | 后置电池 | 重量与头带结构不同 |

## 1. 头显相机和红外器件

| 硬件项目 | Lenovo VRX S1154 | Quest 2 | Quest 3 | Quest Pro |
| --- | --- | --- | --- | --- |
| 外向灰度追踪相机 | 4 颗红外相机 | 4 颗红外追踪相机 | 4 颗红外追踪相机 | 4 颗灰度追踪相机，含近红外敏感型号 |
| 外向追踪传感器组合 | 4 × OV7251 | 4 × OV7251 | 2 × OG01A1B、2 × OV7251 | 2 × OG01A1B、2 × OV7251 |
| 外向 RGB 彩色相机 | 2 × S5KJD1SP | 0 | 2 × IMX471 | 1 × IMX471 |
| 外向相机合计 | **6** | **4** | **6** | **5** |
| 内向眼动相机 | 0 | 0 | 0 | 2，每眼 1 颗 |
| 内向面部表情相机 | 0 | 0 | 0 | 3 |
| 内向相机合计 | 0 | 0 | 0 | **5** |
| 头显相机总数 | **6** | **4** | **6** | **10** |
| 两只原配手柄上的相机合计 | 0 | 0 | 0 | 6 |
| 头显与原配双手柄相机总数 | **6** | **4** | **6** | **16** |
| 专用深度投影器 | 联想规格与已核对的配置未列出 | 无 | 有，位于正面中央 | 量产版无 |
| 透视成像 | 双目彩色 | 灰度 | 双目彩色 | 单颗 RGB 提供颜色，结合灰度双目图像 |
| 头部空间追踪 | 6DoF，机载相机和惯性传感器 | 6DoF，机载相机和惯性传感器 | 6DoF，机载相机和惯性传感器 | 6DoF，机载相机和惯性传感器 |
| 眼动及面部表情追踪 | 无专用内向相机 | 无专用内向相机 | 无专用内向相机 | 眼动和面部表情追踪 |

**红外接收与发射分开计数。** 外向灰度相机能接收近红外光，手柄灯珠发出红外光。Quest 3 的深度投影器也发光，不计入镜头数量。Quest Pro 的原配手柄自带相机，头显仍有四颗外向追踪相机。传感器具备近红外响应能力，整机的实际透光范围还取决于镜头和滤光片。

相机数量依据 [联想 VRX 规格表](https://psref.lenovo.com/syspool/Sys/PDF/ThinkReality/ThinkReality_VRX/ThinkReality_VRX_Spec.pdf)、[Meta Quest 3 官方规格](https://www.meta.com/quest/quest-3/)、[Quest 2 与 Quest 3 的相机布局对照](https://www.gsmarena.com/meta_quest_3_review-news-60375.php)和 [iFixit 的 Quest Pro 及 Touch Pro 拆解](https://www.ifixit.com/News/68350/if-the-meta-quest-pro-is-the-future-of-computing-well-never-be-able-to-fix-it)。传感器型号依据第 6 节的原厂固件记录。

## 2. 追踪相机规格

| 参数 | OV7251 | OG01A1B |
| --- | --- | --- |
| 厂商 | OMNIVISION | OMNIVISION |
| 传感器规格分辨率 | 640 × 480 | 1280 × 1024 |
| 单颗像素数 | 约 31 万 | 约 131 万 |
| 快门 | 全局快门 | 全局快门 |
| VRX | 4 颗 | 0 颗 |
| Quest 2 | 4 颗 | 0 颗 |
| Quest 3 | 2 颗 | 2 颗 |
| Quest Pro | 2 颗 | 2 颗 |

传感器规格见 [OV7251](https://www.ovt.com/products/ov7251/) 和 [OG01A1B](https://www.ovt.com/products/og01a1b/)。表内为芯片规格。整机输出分辨率还受裁剪、合并像素和采集模式影响。

| VRX 相机组 | 原厂物理编号 | 型号 | S1154 配置记录 |
| --- | --- | --- | --- |
| 第一组灰度双目 | 1、5 | OV7251 × 2 | 双目合计 1280 × 480，每眼 640 × 480，RAW10 |
| 第二组灰度双目 | 0、4 | OV7251 × 2 | 双目合计 1280 × 480，每眼 640 × 480，RAW10 |
| 左彩色 | 2 | S5KJD1SP | 2460 × 2460 |
| 右彩色 | 3 | S5KJD1SP | 2460 × 2460 |

VRX 两组灰度相机采用曝光中点同步，第二组为同步主组。S1154 记录了自动曝光和 300 微秒固定短曝光两种设置。相机物理编号仅属于本机。四机的镜头焦距、基线长度、相机朝向和滤光片参数缺少同一口径的实测值。

## 3. 原配手柄

| 硬件项目 | Lenovo VRX | Quest 2 | Quest 3 | Quest Pro |
| --- | --- | --- | --- | --- |
| 原配型号 | 联想 VRX 6DoF 手柄 | Touch 第三代 | Touch Plus | Touch Pro |
| 外置灯环 | 有 | 有 | 无 | 无 |
| 光学观测来源 | 头显相机看灯环 | 头显相机看灯环 | 头显相机看手柄上的红外灯 | 手柄自带相机观察环境 |
| 红外追踪灯位置 | 灯环两排 | 灯环 | 按键面板和握把底端 | 自追踪，无定位灯环 |
| 每只手柄定位灯数量 | 14，原厂左右手分别记录 | 15，公开课程资料记载 | 总数未核实 | 不适用 |
| 每只手柄相机 | 0 | 0 | 0 | 3 |
| 惯性测量 | 有，原厂手柄配置标称 833 Hz | 有 | 有 | 有 |
| 手柄独立视觉追踪 | 无 | 无 | 无 | 有 |
| 对头显视野的依赖 | 灯环需要头显相机可见 | 灯环需要头显相机可见 | 光学观测需要头显相机可见 | 手柄可在头显视野外自行观测环境 |
| 常用实体输入 | 摇杆、AB/XY、扳机、握把、菜单键 | 摇杆、AB/XY、扳机、握把、系统键 | 摇杆、AB/XY、扳机、握把、系统键 | 摇杆、AB/XY、扳机、握把、系统键 |
| 振动反馈 | 有 | 有 | TruTouch | TruTouch |
| 每只供电 | 1 节 AA | 1 节 AA | 1 节 AA | 内置充电电池 |

VRX 的灯珠数量、空间坐标和方向来自 [S1154 手柄配置](../../inputs/vrx_1154/filesystem/vendor/etc/qvr/ivctrl.yaml)。Quest 2 的数量见[斯坦福课程资料第 55 页](https://gfxcourses.stanford.edu/cs248a/winter25content/media/renderingvr/19_vr.pdf#page=55)。追踪原理和布局见 [Meta 手柄技术说明](https://developers.meta.com/vr/design/controllers-technology/)、[Touch Plus 灯珠布局](https://roadtovr.com/quest-3-touch-plus-tracking-coverage/)和 [Touch Pro 拆解](https://www.ifixit.com/News/68350/if-the-meta-quest-pro-is-the-future-of-computing-well-never-be-able-to-fix-it)。

## 4. 芯片、内存、显示和光学

| 硬件项目 | Lenovo VRX | Quest 2 | Quest 3 | Quest Pro |
| --- | --- | --- | --- | --- |
| 主芯片 | Snapdragon XR2+ Gen 1 | Snapdragon XR2 Gen 1 | Snapdragon XR2 Gen 2 | Snapdragon XR2+ Gen 1 |
| 内存 | 12 GB LPDDR5 | 6 GB | 8 GB | 12 GB |
| 存储版本 | 128 GB UFS 3.1 | 64、128、256 GB | 128、512 GB | 256 GB |
| 显示面板 | 双 LCD，每眼 2.1 英寸 | 单 LCD，左右眼共用 | 双 LCD | 双量子点 LCD |
| 单眼标称物理分辨率 | 2280 × 2280 | 1832 × 1920 | 2064 × 2208 | 1800 × 1920 |
| 单眼标称像素数 | 约 520 万 | 约 352 万 | 约 456 万 | 约 346 万 |
| 最高刷新率 | 90 Hz | 120 Hz | 120 Hz | 90 Hz |
| 镜片结构 | Pancake | 菲涅尔 | Pancake | Pancake |
| 视场角参考 | 95°，联想未注明方向 | 约 89°–96° | 水平 110°、垂直 96° | 约 106° |
| 镜片间距 | 未核实机械调节范围 | 58、63、68 mm 三挡 | 58–70 mm 连续调节 | 58–70 mm 连续调节 |
| 局部调光 | 未核实 | 无 | 无 | 有 |

分辨率采用面板标称值，视场角受佩戴、眼距和测量方向影响。镜片机械间距与可适用的用户瞳距属于不同指标。参数依据 [联想 PSREF](https://psref.lenovo.com/Product/ThinkReality/ThinkReality_VRX)、[Meta 单眼物理分辨率表](https://developers.meta.com/vr/documentation/unreal/os-render-scale/)、[高通 Quest Pro 平台资料](https://www.qualcomm.com/xr-vr-ar/device-finder/meta-quest-pro)、[三款 Quest 规格对照](https://www.uploadvr.com/quest-3-specs/)和 [Quest 3 官方规格](https://www.meta.com/quest/quest-3/)。

## 5. 供电、连接和机身

| 硬件项目 | Lenovo VRX | Quest 2 | Quest 3 | Quest Pro |
| --- | --- | --- | --- | --- |
| 标称重量 | 约 830 g | 约 503 g | 约 515 g | 约 722 g |
| 主电池位置 | 后置 | 前置 | 前置 | 后置 |
| 电池公开规格 | 6900 mAh | 14 Wh | 19.44 Wh | 本表未核实额定能量 |
| Wi-Fi | Wi-Fi 6E | Wi-Fi 6 | Wi-Fi 6E | Wi-Fi 6E |
| 有线连接 | USB-C 3.2 Gen 2 | USB-C | USB-C | USB-C |
| 扬声器 | 内置 | 内置 | 内置立体声 | 内置 |
| 3.5 mm 音频接口 | 1 个耳麦组合口 | 1 个 | 1 个 | 左右各 1 个 |
| 机身独立透视实体键 | 有 | 无 | 无 | 无 |

电池的 mAh 表示电荷容量，Wh 表示能量，两者需要结合额定电压才能比较。连接、重量及供电依据 [联想 VRX 规格表](https://psref.lenovo.com/syspool/Sys/PDF/ThinkReality/ThinkReality_VRX/ThinkReality_VRX_Spec.pdf)、[联想 VRX 发布资料](https://news.lenovo.com/pressroom/press-releases/thinkreality-vrx-now-available-select-markets-worldwide/)、[Quest 2 与 Pro 规格表](https://roadtovr.com/quest-pro-vs-quest-2-specs-comparison/)、[Quest 3 官方规格](https://www.meta.com/quest/quest-3/)和 [Quest 2 与 Quest 3 电池拆解对照](https://www.uploadvr.com/quest-3-teardown-battery/)。

## 6. 相机型号与数量的原厂记录

| 机型 | 核对的原厂版本 | 记录位置和识别依据 |
| --- | --- | --- |
| VRX | S1154 | [trinity.txt](../../inputs/vrx_1154/filesystem/vendor/etc/qvr/cfg/356/1/65536/trinity.txt) 的两组灰度双目及左右 RGB 配置 |
| Quest 2 | hollywood · 51421800165500150 | [相机模组目录](../../inputs/quest2_v74/filesystem/vendor/etc/camera/) 中四个 `liteon_ov7251_*_syncboss_cam_*` 模组，编号 0–3 |
| Quest 3 | eureka · 50709660195100510 | [相机模组目录](../../inputs/quest3_v74/filesystem/vendor/etc/camera/) 中 00、01 为 OG01A1B，02、03 为 OV7251，04、05 为 IMX471。[相机配置](../../inputs/quest3_v74/filesystem/odm/etc/cameramuxmode/configv2.json)另列深度投影器 |
| Quest Pro | seacliff · 50658080129300330 | [相机模组目录](../../inputs/quest_pro_v74/filesystem/vendor/etc/camera/) 中有左右 OG01A1B、左右 OV7251 和 IMX471。[相机配置](../../inputs/quest_pro_v74/filesystem/odm/etc/cameramuxmode/configv2.json)列出外向追踪 0–3、彩色 4、眼动 5–6、面部 7–9 |

型号按对应机型的原厂模组配置列出。通用驱动目录内出现的备用传感器不计入数量。固件记录不能证明每批实物所用镜头、滤光片和模组供应商完全相同。
