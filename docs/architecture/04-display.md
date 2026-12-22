# VRX 的双眼显示与关机充电

[机型定义](README.md) · [运行控制图](08-runtime.md) · [板级启动](06-startup.md)

**正常运行由 Quest XR 负责图层、头姿预测和合成，VRX 显示接口负责让提交与面板实际扫描对应。** 关机充电沿用 VRX 自身的显示和供电路径，独立于 XR 会话。

| 显示阶段 | 使用的硬件事实 | 控制范围 |
| --- | --- | --- |
| 关机插电与开机画面 | 本机面板顺序、方向、光心及供电状态 | VRX 引导或充电程序按阶段绘制。数字、图标和指示点共用同一眼内变换 |
| Android 主屏 | 物理屏幕排列与产品方向 | 固定头显主屏方向，侧倾时不触发手机式自动旋转 |
| 游戏、大厅与透视 | 每眼 2280 × 2280、镜片畸变、眼距、真实刷新事件和扫描方向 | Quest 使用本机光学参数生成逐眼投影与预测。VRX 接口报告可用模式、缓冲完成与实际呈现时间 |

## P1 从硬件就绪到第一帧

S1154 同一显示服务声明私有 `IQtiComposer 2.1` 和标准 `IComposer 2.3`，Pro 对应为 3.0 与 2.4。两份厂商客户端导出均含 `createClient_2_3`，Pro 还提供 `createClient_2_4`、`registerCallback_2_4`、`getDisplayVsyncPeriod` 和 `setActiveConfigWithConstraints` 等方法。核实应用实际请求版本以及原生刷新回调、配置切换和呈现栅栏。仅匹配接口名称无法说明回调周期和物理扫描一致。

[显示服务适配](../../tools/vrx_display.py)从 S1154 原厂通信库的 `interfaceChain` 读取描述符引用，用原厂代理虚表和服务端入口核对 `createClient`、`createClient_2_3`。联想注册参数和 Pro 的 `debug.sf.hwc_service_name` 默认值均为 `default`。`vendor_b` 在同一个 QTI 服务下登记私有 2.1、2.0 和标准 2.3、2.2、2.1 五个 init 接口，保持原厂启动组、权限和进程。它们用于按接口定位服务，不能代替真实硬件注册。Pro 的 64 位 `libosndk.lazy.so` 在 `ro.ovr.hwc_service_name` 未设置时不启用 Strata，设为 `display` 时才启用。装配会拒绝两种服务名覆盖和其他默认合成服务声明。

`assembly.json` 的 `composer.selection` 记录已装配程序的 ARM64 回放。模拟接口查询结果，执行原厂分支至调用前。Pro 先查询标准 2.1，再尝试 2.4 和 2.3。联想接口链选中偏移 `0x80` 的 `createClient_2_3`，支持 2.4 的对照走 `0x88`，只有 2.1 时走 `0x78`，服务缺失时不创建客户端。扫描五张镜像内的 ELF、DEX、预编译代码和启动脚本，含 APK、JAR 及 APEX 内相应内容。私有接口的字面引用仅见于 S1154 服务、通信库及相关脚本。动态拼接的名称、内核 Binder 调用、实际创建客户端和第一帧仍待验证。保留 Pro 原厂设备矩阵的私有 3.0 要求，单列与联想 2.1 的差异。

同一报告的 `startup` 核对实际安装的 init 规则：composer 与 allocator 属于 `hal animation`，SurfaceFlinger 属于 `core animation`，`class_start hal` 位于 `class_start core` 之前，且五个分区脚本中不存在 `vendor.syncbosshal.fw_update_complete` 等待。上述内容只证明配置顺序，运行时的实际启动、阻塞和首帧仍须设备日志确认。

**刷新周期取值。** `board.json` 中的 `display_startup.period_selection` 用标记数区分返回值来源。原厂标准 2.4 的服务端分发与 Pro 的调用位置均为 `0x218`。在 Pro 的 `0x1346d8` 片段中，客户端指针为空时返回 −38。两个调用点 `0x11b34c` 和 `0x11b41c` 收到该结果时均从显示对象偏移 `0xa8` 所指结构的 `0x20` 字段取值，成功时用本次查询结果。标记数不代表刷新率。实测必须同时记录活动模式、该字段、VSync 和呈现栅栏。特别核对熄屏前、唤醒后和刷新率发生变化的首帧。

[图形库对照](../../tools/vrx_abi.py)按每个符号的 ELF 版本索引找原始依赖库，再分别核对 S1154 和装配后的系统库。仅名称匹配的 42 项分布在 libEGL 15 项、libGLESv2 25 项、libsync 2 项。两边都导出了这些名称，也都没有相应的版本化导出。报告保留该差异，并将新增差异单列。实际链接仍取决于设备上的命名空间和链接器。

1. **确定启动条件。** [Pro init.kona.rc](../../inputs/quest_pro_v74/filesystem/vendor/etc/init/hw/init.kona.rc)原本等待 `vendor.syncbosshal.fw_update_complete`。VRX 按本机面板、SDE、图形分配器和驱动的实际就绪情况启动 [QTI 硬件合成服务](../../inputs/vrx_1154/filesystem/vendor/etc/init/vendor.qti.hardware.display.composer-service.rc)，服务可用后再让 SurfaceFlinger 获取显示。清除无对应设备的启动依赖，不伪造固件完成事件。
2. **确认提交归属。** 开发镜像移除 [Quest Strata 选择规则](../../inputs/quest_pro_v74/filesystem/system_ext/etc/init/vendor.oculus.hardware.composer-service.rc)和配套的 `IComposer/display` 覆盖声明，保留 S1154 的 `IComposer/default`。检查 XR、SurfaceFlinger 和硬件合成器各自负责的图层、缓冲和栅栏。常规系统画面先能显示，再用实际 VSync 和扫描反馈启用 XR 预测。
3. **核对 VRX 光学。** 同时处理 product 的 `timewarpViewportWidth`、system_ext 的 `ro.vros.composer.orientation` 与色差模式、odm 的 CAC 参数与面板拓扑。Pro 的 3600 和 180° 仅作溯源。根据本机眼序、逐眼可见区和光心决定参数，每次旋转、色差处理与姿态预测都只应用一次。区分屏幕物理尺寸、合成视口和应用渲染尺寸。
4. **证明图形缓冲可用。** 分别验证 EGL 和 Vulkan 应用产生的双眼缓冲能经实际分配器和映射器跨进程导入。追踪格式、布局、句柄、获取与释放栅栏、纹理销毁及休眠后重建。在无头姿时先验静态几何，P3 接入头姿后才判断运动重影和世界稳定性。

## P1 调度策略及持续负载

[原厂调度配置](../../inputs/quest_pro_v74/filesystem/vendor/etc/task_profiles.json)把 `trackingPolicy` 和 `mrSystemPolicy` 与 CPU 分组、实时调度能力关联。S1154 未提供这两项。[装配规则](../../tools/vrx_schedule.py)保留服务名、策略名和两项原厂分组动作。追踪和 MR 分别加入 `tracking` 和 `mrsystem` CPU 集合，共用 `cpu` 控制器的 `xr` 组。VRX 内核对 Pro 专用 `orchestrator_flags` 的支持未确认，开发配置未启用该操作。

[启动配置](../../src/hardware/vrx-xr-groups.rc)在 `early-boot` 建组，两项服务均属于 `late_start`。移除原 MR 文件中写死的 `0-3,7`，改为分别复制父组的 CPU 和内存节点范围。此范围只代表开机时的可用资源。装配检查覆盖两项服务声明、分组路径、控制器及初始化规则。实际加入结果、休眠后可用资源、实时调度和热稳定性须另测。

| 时机 | 必须观测的结果 |
| --- | --- |
| P1 开机与唤醒 | 显示和合成线程的实际策略、CPU 集合、等待时间、GPU 完成和刷新时刻。核对服务名、策略名与实际线程归组 |
| P2 至 P5 服务接入 | 逐步加入采集、追踪、灯环和 MR。分别核实线程是否得到调度、是否挤占其他流，以及队列积压最先出现在哪一段 |
| P7 至 P8 持续运行 | 相同场景比较冷机、热稳定、插电、游戏和透视切换下的帧时间、最长卡顿、追踪缺口、温度、频率、内存趋势和电量变化。保留系统温控和充电保护 |

P8 需复测持续负载后摘戴、休眠和重入。若出现持续隔帧、资源占用随循环增长、热保护失效或追踪停流，该场景未通过。通过线程时间线区分调度、GPU、光学和热降频，不能仅靠策略名判断原因。

## 区分面板跟头、撕裂与重影

可观测性契约 [vrx-observability.json](../../device/vrx-observability.json) 为 `display_vsync`、`display_submit` 和 `panel_scan` 分别记录生产者、消费者、时钟、单位、观测入口与缺口；`assembly.json` 的 `observability` 核对显示客户端选择、调度策略、手动只读探针和默认关闭的追踪属性。下面的时间线和休眠检查按这份契约取证。

1. **静态几何**。显示带方向标志的左右眼网格，检查屏幕实际模式、光心、视口、IPD、镜片畸变网格和色差。本机标定参数需要确认单位与使用阶段。侧倾头显时 Android 主屏保持方向，XR 按真实头姿绘制。
2. **世界固定测试**。同一场景放一个固定标记和一个随头标记，记录应用提交的位姿、预测时间与最后合成的位姿。若世界标记和实物参照一起漂移，先查头部定位及原点。若仅系统面板跟动，查图层空间、预测与合成。
3. **时间线**。绑定应用帧号、合成帧号、姿态时刻、GPU 完成、缓冲出队和入队、呈现栅栏、SDE 的 VSync 与扫描位置。90 Hz 的周期约为 11.11 ms。区分应用未产生新帧、重投影复用、合成器错过提交、显示重复扫描四种情形。旧帧计数不能直接换算为物理帧率。
4. **定位改动层**。中线接缝对照分片边界与真实扫描。提交阻塞检查双重等待和栅栏顺序，预测偏差核对目标扫描时刻。若提交正常而镜片内仍有重影，用高速相机或光电测量核对面板响应、背光时序与持续点亮时间。只在掌握面板规格和安全范围后考虑驱动调整。
5. **休眠**。先停止新提交，再等在途缓冲及栅栏完成，最后销毁纹理与表面。对照 SurfaceFlinger 崩溃时的实际栈与图层所有者。唤醒创建新表面后重测基础刷新，不能沿用上次会话的时序估值。

## 关机插电时由谁绘制

S1154 的 [init.qcom.rc](../../inputs/vrx_1154/filesystem/vendor/etc/init/hw/init.qcom.rc)启动 `/system/bin/charger`。开发镜像的[充电配方](../../tools/vrx_charger.py)从锁定的 S1154 system 分区取回原厂程序与两套六帧电池图，开启原厂双眼分屏。该程序会读取 `dsi_display0` 判断面板。移除 Pro product 的专属旋转、重复像素格式、十二帧动画、旧面板 `bootloader_screen_rotation`/IAD `ipd_offset`/`mipi_padding` 属性和电量文字位置覆盖，像素格式由 VRX vendor 提供。保留公共字体、原厂健康服务和供电保护。充电修改需同时更新 system 和 product，装配时核对两者及 vendor。仅能确认 Linux 充电分支，实际使用的面板、显示朝向、双眼融合和进入 Linux 之前的画面仍需逐阶段观察。

电池与数字同时倒置时，先检查两者共用的坐标变换。双眼无法融合时，独立核实每眼光心和眼序。正常 XR 的视口设置不应影响关机充电。

| 分辨步骤 | 证据与处理 |
| --- | --- |
| 上电到 Linux 启动前 | 对照原厂和候选的首个画面及串口或持久启动记录。Linux 之前出现的图层要查引导固件的绘图路径 |
| Linux 充电模式 | 核对启动原因、实际解析的 init 服务、进程路径和资源来源。调试构建只为候选绘制者加入可关闭的非对称角标，各眼使用不同标记 |
| 画面变换 | 用单眼方向标志确认左右和上下。电量数字、电池、闪电和指示点共用同一眼内变换。先分眼，再按各自面板方向和光心放置，避免整幅旋转交换双眼 |
| 关闭条件 | 冷机插电、熄屏后再亮、低电量和正常电量下逐眼可读，双眼融合无重影。拔线、充电保护和长按开机正常。移除诊断标记后再核实 |

**显示阶段建议目标**。稳定 90 Hz 场景连续观测 60 秒，统计合成错过目标刷新次数和连续重复呈现的最长长度。首轮以错过目标少于 1%、无持续隔帧重复为目标。左右转头与摘戴后复查中线、局部错位、红点红线和重影。最终以镜片内观察及真实呈现记录共同判定。
