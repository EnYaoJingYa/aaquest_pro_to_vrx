# ODM_B 构建与核验

```powershell
.\vrx.ps1 plan -Target odm-b
.\vrx.ps1 build -Target odm-b -RunName odm-first
.\vrx.ps1 build -Target odm-b -RunName odm-second
.\vrx.ps1 verify -Target odm-b -RunName odm-first -SecondRunName odm-second
```

[装配器](../recipes/images/odm_b/build_odm_b.py)在 `out/odm_b/source-<运行名>/odm.img` 生成整图。单独检查目标可用 `.\vrx.ps1 list -Search odm`。

## 成员来源

| 镜像成员 | 来源 | 验证依据 |
| --- | --- | --- |
| `/bin/hw/vrx-clocks-hal` | `src/odm/clocks` | HIDL 依赖、ARM64 可执行文件与当次产物 |
| `/bin/vrx-qvr-pose-probe` | `src/odm/qvr_pose_probe` + 工厂 `persist` | 标定来源、编译记录与当次产物 |
| `/bin/vrx-ssc-imu-temperature` | `src/odm/ssc_imu_temperature` | AIDL 接口、编译记录与当次产物 |
| `/bin/vrx-controller-session` | `src/odm/controller_session` | 动态依赖、ARM64 可执行文件与当次产物 |
| `/bin/vrx-controller-head-helper` | `src/odm/build_controller_head_helper.py` | 本机工厂配置、源码构建记录和装入镜像的实际内容 |
| `/apex/com.meta.xr.apex` | `recipes/images/odm_apex` + `src/odm/xr_apex` | 从本次签名的 APEX 回读合成库和畸变网格 |
| `odm_sepolicy.cil` / 三个 contexts | `src/odm/policy` 与配方内逐阶段规则 | 最终 `6ff81fec…0e70b` 等 |
| Composer / DSP 用户态库 | 锁定 Quest 原厂 ODM/VENDOR 成员 | 配方逐项锁哈希 |

校准头由 `vrx_persist.img` 的 `/slam/xr_device_config.json` 和 `/slam/device_calibration.xml` 生成。编译还会核对 Google VNDK 30 APEX、公共头文件与本机运行时签名身份。私有资料不进入 Git。

手柄头姿服务从 `inputs/device/vrx_1154/vrx_persist.img` 读取锁定的 `0.1.7` 传感器配置，编译临时头文件在使用后删除。头姿预测与 [SYSTEM_EXT 手柄服务](SYSTEM_EXT_B_USAGE.md#acceptance) 配套验证。

XR APEX 内的 OpenXR 客户端从[联想工厂记录](../src/system_ext/config/vrx_controller_geometry.py)读取握持点和射线。VRX 头显未识别且无已记录手柄型号时，选用 Quest 2 的 JEDI 资源。已记录的型号保持原值。部署时与含带环模型和相同射线原点的 SYSTEM_EXT 成对使用。开发验收从成图读取六个绑定位置，并核对每个位置实际引用的坐标。可用[手柄日志回放](architecture/03-controllers.md)对照同一时刻的原厂预测。此检查不能证明透视画面中模型与实体已经重合。

### 透明手的食指弯曲

用本次 ODM 成图和项目内的 Quest Pro v74 原件[回放控制器关节](architecture/03-controllers.md#扳机输入与虚拟食指)。将 `<运行名>` 换成本次构建名。

```powershell
& .\toolchain\local\python310\python.exe -I -B tools\controller_probe\replay_index.py "out\odm_b\source-<运行名>\odm.img"
```

回放比较两手在不同初始姿势和行程下的全部关节。输出的角度为食指近端指间关节弯曲角。`runtime_validated=false` 表示仍需在大厅确认实际显示。

<a id="xr-apex"></a>
## XR APEX 与 ext4 布局

- [APEX 脚本](../recipes/images/odm_apex/build_xr_apex.py)使用 Quest 原厂 ODM、Vendor、SYSTEM 和[工程源码](../src/odm/xr_apex/)。`odm-xr-apex` 可独立执行。装配需要五种稀疏布局。在完成工厂光学配置后，构建脚本会安装合成计时适配，再签名生成最终 APEX。
- 从 VRX ODM 重建 64 MiB 底板，按配方扩展至 80 MiB。固定 UUID、哈希种子和时间。按顺序写入 HAL、QVR、Composer、DSP、传感器、手柄辅助服务、策略和配置。
- 对最终被覆盖的文件，仅重现长度与零块分布，完成分配后替换或清除。最终 APEX 的 SELinux 类型为 `vendor_apex_file`，SSC 启动声明为 `vendor_file`。开发版检查最终装入的 APEX、头姿服务与文件系统，原厂输入不变。

## 快速转头时面板边缘局部错位

在 Lenovo kona VRX 的 4560 × 2280 合成表面，`vrx_compositor_timing.S` 选择原厂 WindowSurface 后缓冲模式，激活时关闭配套的前缓冲自动刷新。原厂 v74 的 `0x704784` 生成 EGL 渲染缓冲属性，`0x704b88` 依据窗口模式决定是否调用 `eglSwapBuffers`。两处模式选择沿用同一套硬件和尺寸检查。其他设备、其他尺寸及原来就使用后缓冲的分支保留原逻辑。受保护表面的保护标记不变。

离线测试执行两套 v74 中相同的窗口和提交代码。后缓冲交换可能增加延迟或产生重复帧。需分别确认显示、唤醒、运动时清晰度及实机提交节奏，留意 `CreateWindowSurface`、`SetFrontBufferAutoRefresh` 和超时日志。

用户在镜片内拍摄的画面约 4.43–4.50 秒可见面板右侧局部错位。此前临时启用[单段刷新](PRODUCT_B_USAGE.md)并重建合成器后，用户确认中央横线消失，局部错位仍存在。手机曝光和面板扫描都会影响拍摄，单凭录像无法确定写入与扫描的相位。

- 现机报告设备类型为 `-1`，原厂 v74 的 `InitializeSliceTiming` 在两处机型判断中跳过了该类型。旧版 179 个配对样本从取缓冲区到 GPU 完成的中位耗时为 4.294 ms，P95 为 4.878 ms。这是独立采集，不能和手机视频逐帧对时。
- [适配代码](../src/odm/xr_apex/vrx_compositor_timing.S) 只在未知机型且厂商属性为 `Lenovo/kona/VRX` 时启用原厂计时和自适应调度的能力检查，保留关闭开关与驱动检查。优先采用原厂接口提供的有效时序。原厂 S1154 与混合版的显示驱动均报告同步脉宽 2 行、后肩 14 行、有效 2280 行、前肩 44 行，共 2340 行，两台均无 `/sys/class/drm/sde-crtc-0/vsync_timing` 节点。
- [原厂配置提取](../src/odm/display/extract_panel_config.py)从 `inputs/vrx_1154/partitions/dtbo_b.img` 读取，与 `dtbo_a.img` 交叉核对。两份各 14 项均须匹配 TCL 面板，单侧宽 2280，双侧宽 4560。独立 XR APEX、ODM、完整固件使用同一配方。直接调用底层脚本须传入 `--vrx-dtbo-a` 与 `--vrx-dtbo-b`。配置头只在构建目录生成。核验会重新读取两份 DTBO，检查成品中的参数、三个入口、重新编译的代码和其余运行库字节。
- 当原厂查询失败时，适配层在每帧的原厂时序读取点检查当前显示源。必须使用内屏 `/sys/class/drm/sde-crtc-0/vsync_event`，尺寸匹配、刷新率取整为 90 Hz，且当前会话最近两次真实事件间隔在标称周期 ±2% 内，最新事件距今最多两个周期。Vsync 初始化清空事件环，先读两次事件时间戳，再取当前时钟并复核计数。并发到帧时最多重读一次，仍不稳定或样本过期则推迟一帧。复用原厂事件线程，无额外设备轮询。暂报 72 Hz、读不到事件或关闭 GPU 计时时保持基础合成。计时恢复后仍遵守 `disableACK`。原厂成功读取时序时继续走原逻辑。
- VRX 主屏使用背缓冲和驱动默认的交换间隔。保留原厂交换和栅栏，不改背光。头姿推进、GPU 完成和 SDE 刷新按[显示验收说明](architecture/04-display.md)分开检查。
- 用 `tools/audit_tracking_sessions.py` 对照同一会话首次追踪停读前后 VrApi 报告的旧帧分布。只统计目标 90、报告 89 至 91 FPS 的记录。该统计无法测量物理刷新率，也不能单独证明重影的原因。
- 首个有效行按同步脉宽加后肩估算为第 16 行，约 76 微秒。v74 对 `lineptr_event` 和 `vsync_event` 的相位处理不同。此值没有经过光学测量，报告保留 `phase_verified=false`。两台设备均缺少 `backlight_timing`。亮度上下限不能证明点亮时刻和持续时间。保持 S1154 背光控制和原有光学网格、采样着色器、锐化设置。
- 旧试验 `panel-a` 曾被统一入口拒绝，`panel-b` 只提供固定参数。两者均不用于本轮测试。

Quest 3 与 Quest Pro v74 的原厂 VrDriver 合成库相同，设备参数不同。VRX 保持本机 DTBO 及单段刷新。使用 [可选采集](SYSTEM_EXT_B_USAGE.md#单手输入重定位和可选日志) 时，`log.tag.VrxCompat=D` 每八个 SDE 事件取样一次。`VrxCompat sde` 的 `n` 为事件计数，`now`、`vs`、`dt` 是单调时钟当前时间、最新事件时间与相邻事件间隔，单位纳秒。`audit_timewarp.py` 使用采样端时间对齐同一轮 trace。记录只能说明内屏事件时序，不能证明真实点亮相位。

离线运行本页测试和 `verify` 后，实机需检查加载的 `libvrruntimeservice.so` 与本次生成的 `result.json` 中 `compositor_timing.runtime_sha256` 一致。记录 `VRX timing ACK on` 和 `VRX timing ACK off` 的状态变化。`mode` 表示尺寸或频率不符，`source` 表示内屏源不可用，`cadence` 表示事件未就绪或周期异常。启动时出现一次 `Failed to get Vsync timing` 后要检查是否恢复。还可从合成器日志检查 `Slice[`、`ACK: SliceKickoff` 和 `Failed to get Vsync timing`，另用 `python -I -B tools/audit_timewarp.py gfx.trace --epoch-log logcat.txt` 分析 Android `atrace gfx sync` 文本。可选的日志来自同一时段的 `adb logcat -v epoch`，工具用 `realtime_ts` 对齐，报告取帧到完成窗口内的事件。没有事件时不能推断调度状态。计时数据只说明提交与完成情况。用户需在同一面板上确认转头时局部错位、横线和重影是否消失，同时检查连续摘戴、熄屏唤醒、透视、6DoF 和手柄。单段刷新持久化需要配套的 PRODUCT，重启后检查临时属性为空。

## 排查

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B -m unittest discover -s tests/display
& $py -I -B -m unittest discover -s recipes/images/odm_apex
& $py -I -B -m unittest discover -s recipes/images/odm_b
& $py -I -B tools/verify_odm_b_readback.py --candidate out/odm_b/source-odm-first/odm.img
```

最后一条命令仅用于旧回读对照。修改手柄头姿服务后预期字节不同。日常核对使用本页的 `verify`。
