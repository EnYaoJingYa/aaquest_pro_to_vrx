# SYSTEM_EXT_B 构建与核验

```powershell
.\vrx.ps1 plan -Target system-ext-b
.\vrx.ps1 build -Target system-ext-b -RunName ext-first
.\vrx.ps1 build -Target system-ext-b -RunName ext-second
.\vrx.ps1 verify -Target system-ext-b -RunName ext-first -SecondRunName ext-second
```

[统一入口](../tools/build_sources.py)自动安排源码、ART、相机和网关依赖。每轮产出 `out/system_ext_b/source-<运行名>/system_ext_b.img`。本流程使用锁定的 Quest Pro SYSTEM_EXT、VRX SYSTEM_EXT、原厂依赖和本机 persist。无需手工指定以前的输出。

服务和网关允许随源码变化。装配时按当次构建记录核对可执行文件、依赖、镜像内的内容和权限，取消对旧服务大小及摘要的要求。原厂输入、补丁指令位置和来源记录仍需核验。

### 关机充电

关机插电时由 `vr_bootanim.rc` 声明 `/system_ext/bin/vrx-charger`。[原生组件配方](../src/system_ext/native_services/build_system_ext_native.py)沿用 S1154 的左右分屏和零旋转，保留左右眼顺序。每眼按 2280 × 2280 像素和本机 `xr_device_config.json` 里的 `meshOffsetLeft`、`meshOffsetRight` 计算偏移。只影响充电程序。关机插电后应看到正常可读的百分比、端子朝右且指示点在下的电池。需分别核对左右眼，再确认双眼是否重合。开机后的服务配置无法证明关机模式实际启动了哪个程序。

<a id="members"></a>
## 装配成员

[装配器](../recipes/images/system_ext_b/build_system_ext_b.py)先用 `collect` 核对 60 个成员，再把 [VRX 机身键位表](../src/system_ext/config/gpio-keys.kl) 写入 `/system_ext/usr/keylayout/gpio-keys.kl`。键位表、[手柄模型覆盖包](../src/system_ext/config/controller_models.py) 和 [Guardian 机身键适配库](../src/system_ext/config/guardian_mr_button.py) 单独检查，合计 63 个文件。以下统计沿用原有 60 项。59 个文件新增或内容改变。`oculus-system-services.vdex` 由编译器重建，内容与原厂一致，安装时间改变。

| 入口 | 文件数 | 来源 |
| --- | ---: | --- |
| [system-ext-native](../src/system_ext/native_services/build_system_ext_native.py) | 16 | 5 个 C++ 可执行文件、3 个 RC、从本机锁定的 persist 与 vendor 生成的 IMU profile、原厂充电程序适配、VRX 原厂的 3 个 CVP 库、2 个 QXR 依赖及 XRCB 应用 |
| [system-ext-tracking](../src/system_ext/tracking/build_system_ext_tracking.py) | 10 | Quest 原厂成员和汇编源码，覆盖追踪、内存服务、传感器变换、控制器发现、待机及开机显示 |
| [system-ext-config](../src/system_ext/config/build_system_ext_config.py) | 19 | 启动脚本、属性、硬件声明、SELinux 上下文与策略、映射摘要。网关声明使用已锁定本地证书的公钥信息 |
| [system-ext-xrcb](../src/system_ext/xrcb_overlay/build_xrcb_overlay.py) | 1 | 从 Quest 原厂 framework-res 读取可见包清单，增加 XRCB 后用 aapt2 编译并用原本机 Android 调试身份签名，签名后校验完整 APK 哈希 |
| [相机和 IMU](SYSTEM_EXT_B_CAMERA_USAGE.md) | 8 | 相机后端、服务、profile、启动声明、IMU 库、服务、启动声明和框架 VINTF |
| [手柄及 MR](../src/system_ext/README.md) | 2 | `controller-registered` 和 `mrengine` |
| [ART](SYSTEM_B_USAGE.md#art) | 3 | Oculus 系统服务的 ART、ODEX、VDEX |
| [pose-gateway](POSE_GATEWAY.md) | 1 | 从源码构建并签名的手柄网关 APK |

使用 `.\vrx.ps1 list -Search 相机` 或 `.\vrx.ps1 scripts -Search tracking` 查具体组件。`tools/verify_system_ext_members.py` 可单独比较两次成员构建，`tools/validate_system_ext_b_staging.py --run-name <构建名>` 调用同一装配清单和来源校验，不写入镜像。两者都不能替代整图核验。

## 文件系统写入

1. [装配入口](../recipes/images/system_ext_b/build_system_ext_b.py)复制和校验原厂 Quest Pro SYSTEM_EXT，在副本上等长改写 `mrsystemservice` 和 `libcmsservice-headset.so`。移除 OSUpdater 前只解除其对四个共享页的引用。
2. [最终清单](../recipes/images/system_ext_b/layout.lock.json)规定原厂移除项、当前目录、权限和标签。先删除原厂替换项，再按父目录优先写入。控制器、IMU 库及服务、相机后端与网关按当前源码回执核对。IMU 服务链接库还要和独立编出的库吻合。增量装配可分别指定 `--controller-run`、`--imu-run`、`--config-run`。日常统一入口使用同一轮标识。
3. GPIO 映射与 Guardian 共享页独立检查。对照源码核验成员、剩余空间和 `e2fsck -fn`，导出前再校验整图及标签。旧成品和设备回读不参与装配。

<a id="acceptance"></a>
## 机身透视键

VRX 的 GPIO 扫描码 249 映射到 `TV_INPUT`。Quest Pro v74 的 `OnMRButtonPress` 在调用 `AllowMRVRSwitching` 前要求机型为 `panther`（6）。机身键分支将该比较改为 `seacliff`（3），继续由 Guardian 决定是否允许切换。无需修改全局设备型号。

## 手动地面与边界

新建或重置地面时，VRX 使用首次有效的灯环向下样本更新预览。将灯环朝下贴地，再抬手微调、确认。普通持握指向菜单不能作为初次测地。向下的姿态无法证明已经碰到地板，请核对网格高度。未完成实机验证前请勿依赖预览或边界走动。

“原地边界”沿用预设圆形。自定义范围需选择“游戏区移动边界”，指向地面按住扳机画回起点。断笔后请从上一笔末端接回，在别处重新扣下会拒绝该笔。需要更换起点或地面高度时请重画。轮廓检查和保存沿用 Quest 原厂流程。

`tools/capture_vrx_compat.py` 采集原厂地面设置日志。`tools/audit_tracking_sessions.py` 的 `boundary_sessions` 按会话记录设置步骤、绘制射线生效时间、左右手超时和桥接层扳机采样。未启用输入诊断时峰值可为空。扳机记录不能证明 Guardian 已将轨迹画到地面。开启诊断后，`brush_events` 记录 Guardian 实际落笔和断笔，`minus_confirmed_mm` 对照画布与本次确认的高度。

若首次扣下扳机记录 `plane_conflict`，表示投影落点与 Guardian 当前保存的地面偏好冲突，尚未起笔。若本轮日志里有手动确认值，`hit_minus_confirmed_mm` 给出落点相对确认值的高度差，正值代表落点偏高。松开扳机后可以再试，持续冲突请返回重新确认地面。

构建时从锁定的 Quest Pro 分区读取原始 APK。原 APK、证书和权限不变。适配库安装在 `/system_ext/priv-app/Guardian/lib/arm64/libguardian.so`。原有 1483 个完整页与 APK 共享，另外使用 11 个私有数据块和一个 ext4 extent 叶节点。附加的只读可执行页容纳新段表和边界适配代码。更换 APK 或文件系统布局时构建会停止。

[手柄触地计算](architecture/05-guardian.md#手柄触地)读取项目内 `inputs/vrx_1154/filesystem/vendor/etc/qvr/ivctrl.yaml`。在 `result.json` 的 `guardian_mr_button` 下核对配置摘要和每只手的七个测地点。原厂坐标转换及测地回放用 `python -B -m unittest discover -s recipes/images/system_ext_b -p test_build_system_ext_b.py` 检查，需使用工程附带的 Python、NDK 和原厂 S1154 手柄插件。

实机须确认 Guardian 使用该库。按键应触发 `MR button pressed to enable/disable Passthrough` 和 `method: 6`，再核对状态转换与实际画面。面板的 `method: 5` 不计作实体键验收。原有状态检查依旧可能拒绝切换。

早先单次实测机身按键可用，后续已有失效反馈，当前版本待复测。一次连续操作中 Guardian 记录了关闭、开启、关闭三次 `method: 6` 请求并完成过渡。该结论只覆盖机身键，不能据此确认透视画面质量、房间重定位或手柄位姿。

## 单手输入、重定位和可选日志

联想 S1154 的 ScHandShankOpenxrPlugin 和 Snapdragon Spaces 按手读取预测位姿与握持、射线标定。原厂 `SnapdragonInputDevice::getTrackingPose` 分别选择 grip 和 aim。保持 VRX 原点与工厂标定，向 Quest 传递注册后的本体。未对静止位置或倾角增加固定补偿。

- 手柄到达次序独立。已有在线地址时立即返回枚举结果，后到的 VRX 手柄沿用 CMS 状态流注册。只有该手的有效输入事件才能接管 Nordic 按键。纯光学丢失继续支持握压。连接结束时网关发送类型 5 的单手清空通知，服务同时处理换绑、断线和重连。输入队列满时保留最近状态以补发最后一次松开。两端修改一起编译进 `system_ext_b`。
- 刚接入、会话变化、间隔至少 250 ms 或异常跳变后，至少收到 4 个不同的采样，累计跨度达到 90 ms 才开始发布。确认期间相邻采样超过 80 ms 时重新计数。正常跟踪时不附加这段等待。判断突变的距离上限为 0.12 m 加帧间隔乘以两端最大速度与 2 m/s 之和。这是工程保护阈值，仍需实机检查快速挥手与重连延迟。正常位姿不平滑、不缩放。可用 [ARM64 回放工具](../tools/controller_probe/replay_acquisition.py) 检查原厂样本。
- 手柄采样线程同读 `init.svc.trackingservice` 的状态与变更序号。服务重启或采样期间切换时，销毁旧头姿句柄，丢弃本批两手位姿，保留配对，分别重新采集。无效头姿只记录错误并拒绝当前样本。QVR 读失败独立记录，不延长手柄的失追期限。
- `head session reset reason=` 报告重建原因。打开下述诊断后可按同一手和目标时间关联 `VrxCompat local` 与 `VrxCompat local_q`，分别比对联想手柄本体、握把和射线在头部坐标系中的位置与旋转。几何回放只检查坐标变换，不能证明 Quest 最终渲染模型贴合实体手柄。
- 新增日志默认关闭。经授权在混合版运行 `python -I -B tools/capture_vrx_compat.py --serial USB序列号 --seconds 30`。工具只在指定 USB 混合版上临时将 `log.tag.VrxCompat` 设为 `D`，完成或异常时尝试恢复原值。USB 短时断开时最多重试恢复六次。重启后或用户已改动日志级别时跳过写入。持续断线时恢复可能失败，重新连接后检查该值。原值为空时用 `adb -s USB序列号 shell "setprop log.tag.VrxCompat ''"` 清空。未更改持久属性。采集文件保存在 `out/diagnostics/compat-*/`，可能包含设备标识和姿态，仅在本机使用。
- 用 `tools/verify_controller_alignment.py device.log --hand left` 或 `--hand right` 单独验收一侧。省略参数要求两只手。区分 `VrxCompat event` 的原始事件和 `VrxCompat input` 的队列写入。界面是否点击仍需结合实际操作。SCTRL 直接报告的图像间隔、编号帧间隔和网关恢复耗时分列。
- `prediction_clock` 按同一进程、线程和手别关联 `SCTRL_CLIENT: predict_dt`、`VrxCompat request` 与 `VrxCompat prediction`。后两条必须使用同一目标时间。比较预测时间相对采集时间的间隔，避免直接比较休眠后不同的时钟。误差超过 53 微秒单列为时序异常，其中 50 微秒来自时钟取样窗口，3 微秒用于日志舍入。`matched_by_hand` 为零时没有该手的实测证据。`max_time_error_us` 为 `null` 表示没有匹配，不能按零误差处理。
- 需同时核对新 `odm_b` 内的 OpenXR 动作参数。执行 `python -I -B tools/verify_controller_alignment.py device.log --odm out/odm_b/source-运行名/odm.img`。`openxr_replay` 只验证握持点和射线的同帧变换。旧日志中的丢失事件依旧会让综合检查失败。
- 用 `tools/audit_tracking_sessions.py device.log tracking.jsonl` 对照重定位事件和 Guardian 锚点、地面回退。追踪服务的历史事件可能早于录制窗口。单次定位成功不能证明房间边界有效。保持原有安全检查，保留房间数据。

## 手柄定位和镜像检查

装配器从锁定的 Quest Pro `framework-res.apk` 和 S1154 `ivctrl.yaml` 生成 `/system_ext/overlay/VrxControllerModels.apk`。它只覆盖 `jedi`、`lcon`、`default` 的左右手带环 GLB。沿用 PoseGateway 的项目内签名材料。独立 Quest 2 固件只用于一次性对照。编译后检查资源均以未压缩形式存放，按[手柄坐标说明](architecture/03-controllers.md)回读和计算校正前后的圆心、法向与半径，结果记录在 `result.json` 的 `controller_models`。实机上须另行确认 Android 已启用 `local.vrx.controllermodels` 且应用没有优先使用缓存模型。

编译 `vrx-controller-scaffold` 时从 S1154 的 `ivctrl.yaml` 生成追踪标定。构建器核对 CMS 工厂记录、左右手顺序及每手 14 颗灯珠的位置和法向。镜像验收直接读取 `/bin/vrx-controller-scaffold`，检查两份 `TrackedObject` 都与预测本体坐标一致。此项不验证运行时光学可见性或实机定位精度。

原厂 S1154 手柄可用[临时只读采样程序](../tools/controller_probe/build_controller_probe.py)对照。程序通过联想服务取得预测和标定参数，使用本机联想预测库，在客户端计算握持点和射线。它不会注册新手柄回调。采样程序与系统镜像分开，安装前确认包名未占用，采完卸载。使用 `adb -s <原厂设备> shell am instrument -w -r local.vrx.controllerprobe/local.vrx.bridge.ControllerProbe` 保存单次输出，传给[运动分析器](../tools/controller_probe/analyze_controller_motion.py)。原始记录留在 `out`。

两轮原厂采样共 401 条，按手分组，间隔小于 75 ms 且末帧角速度超过 0.35 rad/s 的 338 对用来区分角速度坐标系。对比 `inverse(q0) * q1` 和 `q1 * inverse(q0)` 与两帧角速度均值的误差。四组均支持本体轴。该证据只覆盖联想输入端，Quest 消费后的动态位置、静态偏差和模型原点仍需分开验收。

默认装配 `controller-registered`。单独编译可用 `.\vrx.ps1 build -Target controller-registered -RunName test01`，输出目录为 `out/system_ext/controller-aligned-test01/`。

- [ODM 头姿服务](../src/odm/vrx_controller_qvr_helper.cpp)从本机 S1154 工厂配置生成标定参数。两手按各自的目标时间从最近 32 个有效观测中选取相邻帧。先在传感器原点对 QVR 观测插值或短时外推，再按目标朝向旋转传感器到头部的偏移。外推采用两帧差分，未复刻原厂完整 IMU 预测器。
- [手柄服务](../src/system_ext/controller/gateway_state/source/vrx_controller_state_stream.cpp)按联想预测目标时间取得两套头姿，通过 Quest 的 `ITrackingDataInjectionService` 提交。位置和朝向使用同一套刚体变换。线速度和线加速度沿用世界坐标系间的旋转。联想手柄角速度以手柄自身为坐标系，使用配准后的手柄完整朝向转换到 Quest 参考系。没有额外平移、缩放或调平。两套头姿的相对误差也会传递到手柄，需在实机核对。
- v74 接收位姿字段时读取单调时钟。适配层在首次发送前按实际排队时长推进位置和朝向，最多一个 90 Hz 周期。只补预测目标至提交之间的耗时，静止时无补偿。过期门限保持不变。
- 预测目标必须严格递增。同一次相机观测的跨时钟换算允许最多 50 微秒的抖动，不能用重复观测确认重定位。若位移或朝向突变超出速度所支持的范围，重新等待跨帧确认。朝向按最短旋转检查，等价的正负四元数不会触发丢失。
- 可选日志 `VrxCompat local` 记录同一时刻相对头部的本体、握持点和射线原点。`verify_controller_alignment.py` 检查这三点之间的距离是否符合 S1154 标定，按手输出源端距离范围。`delivery_us` 为预测目标到准备提交的时间差。源端标定通过仍需核对 Quest 模型原点与真实位置。
- Quest 拒收全部字段或传输失败时，同一帧在 8 ms 后最多重试一次。新帧直接替换等待中的旧帧。已接受部分字段时不重放，等待下一帧。入队成功和五项均获接收分开记录。
- [网关](../src/system_ext/pose_gateway/java/ControllerPoseGateway.java)直接发送两次原始观测之间的同一份预测。SCTRL 在 30 Hz 下每帧间隔约 33.33 ms。预测前后要求同一采样时间、同一槽位、相同状态和质量。即使只跨一帧，原时间也可能选错用于撤销发布位移的头姿。撞上写入或换帧时最多重新取样和预测一次，仍不匹配就拒绝该结果。原始样本时限保持 80 ms。短暂丢失后保持正常轮询 500 ms，等候新样本，不重发旧位姿。连续 250 ms 没有有效注入时仍要上报丢失。
- 两端共同限制 QVR 观测到预测目标的时间差，最长 100 ms。只有一帧时最多容许 5 ms。手柄目标时间落后提交检查超过 80 ms 或超前超过 5 ms 时拒绝注入。
- 头姿服务位于 `odm_b`，手柄服务位于 `system_ext_b`。修改两端后应配套构建和验证。单刷一张无法验证整条链路。 两端现在使用第 2 版头姿协议，旧版不能混搭。厂商 SCTRL 的正常追踪路径在发布时加入随头旋转的平移。ODM 根据工厂标定和手柄光学测量时刻的头姿计算这段位移，SYSTEM_EXT 在配准前撤销它。

### 离线回归和设备日志

```powershell
.\vrx.ps1 test
.\vrx.ps1 verify -Target system-ext-b -RunName ext-first
.\vrx.ps1 verify -Target odm-b -RunName odm-first
& .\toolchain\local\python310\python.exe -I -B tools/verify_controller_alignment.py out/diagnostics/controller.log
```

只有在确认两只手柄静止的时段内才使用 `--stationary-targets 起始纳秒 结束纳秒`。检查器按 `contact` 和 `floor_ray` 还原灯环中心，`stationary_drift.pair_motion` 报告两手中点位移、间距范围和最大的目标时间差。只匹配同一参考系与采样时间的两手，跳过无法从竖直射线确定朝向的记录。相同采样时间仍可能对应不同预测时刻。结果用于比较漂移，不能测量手柄的绝对位置误差。 新日志通过 `published_y`、`shift` 和 `source_y` 比较撤销发布位移前后的高度。旧日志缺这些字段时不判定修正已生效。

[自动化测试](../tests/test_controller_registration.py)离线调用项目内 S1154 原版坐标转换函数，并编译执行两端 ARM64 位姿代码。测试覆盖转头、时间边界、重新居中、双手静止，以及本机两颗手柄追踪相机和左右 RGB 相机外参下的合成点往返。相机测试验证三维坐标的一致性，未覆盖实拍图像、镜头畸变、合成器延迟和真实手柄模型。

[日志检查](../tools/verify_controller_alignment.py)接受同一次服务运行的 UTF-8 logcat。按手检查预测目标时间递增、两手样本是否齐备以及头到手的距离在变换前后是否一致。距离容差来自四组三维坐标的毫米舍入，不能当作物理定位精度。旧日志缺少 `target_ns` 时才使用 `--allow-legacy`。`head_side_y` 比较两套头部坐标系下手柄横轴的垂直分量，旧日志的 `side_y` 比较世界坐标系分量。两者都不能证明实体手柄与虚拟模型对齐。日志中出现 `pose_timeout` 或 `pose_loss` 会使整体检查失败，几何检查单独报告。保留 SCTRL 帧号和追踪状态，才能区分图像中断和单手 `Lost`。帧号不连续时不从缺行推断相机故障。过期拒绝行只做计数，日志限频会造成漏计。

`audit_tracking_sessions.py` 的 `awake_cached_controller_samples` 单独统计唤醒中标为有效但比头显时间旧 250 ms 以上的手柄缓存。手柄休眠也会留下缓存，不能据此推断佩戴中丢失。`immutable_component_requests` 区分原厂 OpenXR 的三维包围盒和三角网格状态修改请求。结合 `slam_anchor_reregistration` 与地面设置记录排查，不把查询失败直接判成头显失去 6DoF。

### 回归记录

- 运行时降级和摘戴休眠需要分开判断。实测中，三条相机流的回收线程曾在 27 ms 内全部退出，随后约 0.8 秒头显在 Running 状态退到 3DoF。旧实现唤醒后每路仅能提交缓冲池容量内的图像。相机重开和队列生命周期的处理见[相机回归](SYSTEM_EXT_B_CAMERA_USAGE.md)。
- Quest 侧 `getHeadTrackerState` 返回一次读数及其成功标志，手柄桥接层没有单独拿到位置有效位。对齐日志需要同时核对 TrackingService 的 PT 和 PV。仅有姿态有效、位置无效的样本不能用来验收手柄距离。
- 手柄 `Submit` 成功只表示样本已入队。实际注入由另一个线程完成，需检查 `quest injection` 的 `accepted=1`。排队、重试和异步发布前均复核预测时间。发布前还要确认手柄未失效、队列中没有更新的样本，设备地址变化后撤销旧样本。断连和重连时要核对 accepted 日志里的 target_ns。

- 佩戴中曾观察到相邻 SCTRL 图像间隔 200、250 和 300 ms，另有独立的单手 `Lost`。原始质量为零时不能依靠网关恢复真实位置。需同时观察相机输入、联想识别状态、网关恢复和 Quest 的 `accepted=1`。
- 禁用试验构建 `level-a` 及对应装配 `source-motion-d`。该方案在位置上也只保留水平旋转，四路相机往返测试失败。后续构建保留完整位置变换，测试还覆盖手柄静放、主动侧倾和转头。
- 验收时应区分休眠、唤醒初期和持续佩戴，分别确认双手恢复、单手离开视野后重新进入、静放时转头和主动转腕。新样本恢复后不得持续停留在旧坐标。

镜像验证核对本次构建记录、成员、共享块和 `e2fsck -fn`。实机验收还需佩戴者确认静止和转头时的近远位置、握持、射线、单手重连及休眠唤醒。
