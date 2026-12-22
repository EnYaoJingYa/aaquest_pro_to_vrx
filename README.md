# Lenovo ThinkReality VRX 专属 Quest 系统

**以 VRX 的实际硬件定义机型，以 Quest Pro v74 为软件基线。** 从首次开机、联想手柄配对到运行游戏，系统根据同一份 VRX 机型定义提供功能。Quest 负责 Android、XR、追踪解算、首次引导、Guardian 和应用。VRX S1154 提供板级支持包（BSP），控制主板、基带、供电、传感器、无线接收器和面板。项目在二者之间实现 Quest 需要的硬件接口。

**当前处于 P0 离线开发阶段。** [构建入口](docs/architecture/01-build.md)可以生成五张 B 槽开发文件系统和独立的 ARM64 采集组件。输出缺少启动链签名与运行接口，不能刷机。构建时预置指定电脑公钥，首次启动的 USB 枚举、授权和 Root Shell 尚未验证。联想手柄沿用现有固件。

**[62 项开发计划](plan/README.md) · [P0–P8 架构方案](docs/architecture/README.md) · [运行控制图](docs/architecture/08-runtime.md) · [硬件对照](docs/architecture/09-hardware-comparison.md) · [十项问题与验收依据](docs/architecture/07-review.md)**

当前采用 Quest 2 v74 的带环追踪服务与引擎、Quest Pro v74 的 MR 和系统框架。相机请求表沿用 Quest 2 的灰度时隙，按 Quest 3 的同槽双彩摄格式描述 VRX 两路彩色请求。实际曝光、联想手柄接入和双目透视仍待验证。每项职责只保留一个生效的提供者。先验证基础显示和时钟，再测手柄本体，最后用透视核对叠合与地面。

| 关注点 | 设计依据 |
| --- | --- |
| 首次开机、USB 默认 Root、取消眼动和面部设置及磁吸底座要求 | [板级支持和启动](docs/architecture/06-startup.md) |
| 联想手柄配对、激活教学、按键、灯环定位和模型 | [VRX 手柄](docs/architecture/03-controllers.md) |
| 头部定位、四路相机、惯性与时间 | [追踪采集](docs/architecture/02-tracking.md) |
| 双眼显示、运动重影、关机充电 | [显示与充电](docs/architecture/04-display.md) |
| 彩透、地面、边界、房间、大厅和游戏 | [空间交互与应用](docs/architecture/05-guardian.md) |
| 固件组成、分区和输出保留 | [工程交付](docs/architecture/01-build.md) |

原厂素材在 [inputs](inputs/README.md)，研究资料在 [reference](reference/README.md)。本地 [Python](docs/LOCAL_PYTHON.md) 和 [Android 工具链](docs/LOCAL_ANDROID_SDK.md) 随工作区保存。原件、设备密钥、私有标定和本地工具不进入 Git。
