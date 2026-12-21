# Lenovo ThinkReality VRX 专属 Quest 系统

**以 VRX 的实际硬件定义机型，以 Quest Pro v74 为软件基线。** 从首次开机、联想手柄配对到运行游戏，系统根据同一份 VRX 机型定义提供功能。Quest 负责 Android、XR、追踪解算、首次引导、Guardian 和应用。VRX S1154 提供板级支持包（BSP），控制主板、基带、供电、传感器、无线接收器和面板。项目在二者之间实现 Quest 需要的硬件接口。

**当前处于设计阶段。** 目标只有一套调试固件，构建时预授权指定的当前开发电脑。正常启动的原生 USB 和 adbd 就绪后，该电脑应能在没有界面、历史授权或已配对手柄时获得 Root Shell。

**[P0–P8 开发方案](docs/architecture/README.md) · [运行控制图](docs/architecture/08-runtime.md) · [硬件对照](docs/architecture/09-hardware-comparison.md) · [十项问题与验收依据](docs/architecture/07-review.md)**

优先复用原厂实现。依据同条件测量，可引入匹配的 Quest 2 追踪或 Quest 3 双摄组件，也可修改系统服务、驱动、内核、固件和硬件。每项职责只保留一个生效的提供者。先验证基础显示和时钟，再测手柄本体，最后用透视核对叠合与地面。

| 关注点 | 设计依据 |
| --- | --- |
| 首次开机、USB 默认 Root、取消眼动和面部设置及磁吸底座要求 | [板级支持和启动](docs/architecture/06-startup.md) |
| 联想手柄配对、激活教学、按键、灯环定位和模型 | [VRX 手柄](docs/architecture/03-controllers.md) |
| 头部定位、四路相机、惯性与时间 | [追踪采集](docs/architecture/02-tracking.md) |
| 双眼显示、运动重影、关机充电 | [显示与充电](docs/architecture/04-display.md) |
| 彩透、地面、边界、房间、大厅和游戏 | [空间交互与应用](docs/architecture/05-guardian.md) |
| 固件组成、分区和输出保留 | [工程交付](docs/architecture/01-build.md) |

原厂素材在 [inputs](inputs/README.md)，研究资料在 [reference](reference/README.md)。本地 [Python](docs/LOCAL_PYTHON.md) 和 [Android 工具链](docs/LOCAL_ANDROID_SDK.md) 随工作区保存。原件、设备密钥、私有标定和本地工具不进入 Git。
