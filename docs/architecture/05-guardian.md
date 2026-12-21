# 05　实体透视键、地面与空间边界

[系统总图](README.md)　·　[追踪供给](02-tracking.md)　·　[手柄输入](03-controllers.md)　·　[显示交付](04-display.md)

Guardian 管理切换与边界交互。透视需要另外的 MR 图像链路，地面和绘制需要有效的空间定位与输入。保留原版 `Guardian.apk`，在其 ABI 目录装入修改后的 `libguardian.so`。

## 实体键与面板是两条入口

```mermaid
flowchart TB
    key["VRX 机身键 · 扫描码 249"]:::vrx
    layout["gpio-keys.kl · TV_INPUT"]:::bridge
    check["Guardian 按键机型判断"]:::patch
    allow{"Guardian 允许切换？"}:::quest
    deny["记录拒绝原因"]:::file
    panel["Quest 快捷面板"]:::quest
    request["切换透视请求"]:::quest
    stream["相机适配 · 灰度与彩色帧"]:::bridge
    mr["MR 服务与引擎"]:::quest
    display["XR 合成与显示"]:::quest
    key --> layout --> check --> allow
    allow -->|否| deny
    allow -->|是 · method 6| request
    panel -->|method 5| request
    request --> mr
    stream --> mr
    mr --> display
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef patch fill:#F1E8FF,stroke:#8455BA,color:#492373
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

[键位表](../../src/system_ext/config/gpio-keys.kl)把内核 `00f9` 映射到 Quest 3 使用的 `TV_INPUT`。只作用于机身 GPIO 设备。[Guardian 适配](../../src/system_ext/config/guardian_mr_button.py)把机型条件从 `panther` 改到本系统的 `seacliff`，保留原有 `AllowMRVRSwitching` 判断。图中面板路径省略了面板自身的状态检查。

**排查顺序**　先看内核事件，再看 Android 键位、Guardian 按键日志、切换请求、首帧及持续提交。出现 `MR button pressed, but currently not allowed` 才能据此确认该次由 Guardian 拒绝。按下后没有画面还可能发生在 MR 数据链或显示端。上次故障窗口有 USB 日志中断，未确定本次按键停在哪一步。

## 地面和边界需要哪些输入

```mermaid
flowchart TB
    prefs["product · 自动原地边界默认值关闭"]:::file
    tracking["头姿、定位与空间锚点"]:::quest
    pad["VRX 手柄位姿、射线与扳机"]:::bridge
    entry{"Guardian · 进入哪条流程？"}:::quest
    old["确认已有边界"]:::quest
    floor["初始化手动地面预览"]:::patch
    choice{"用户选择边界类型"}:::quest
    ring["原地 · 预设圆形"]:::quest
    draw["游戏区移动 · 按住扳机绘制"]:::quest
    confirm["确认边界"]:::quest
    next["再次佩戴 · 核对房间定位与地面"]:::file
    prefs -.-> entry
    tracking --> entry
    entry -->|沿用| old
    entry -->|新建原地或游戏区移动| floor
    pad -->|高度与微调| floor
    floor -->|原地请求确认地面| ring
    floor -->|普通设置确认地面| choice
    choice --> ring
    choice --> draw
    pad -->|指向与按住| draw
    ring --> confirm
    draw --> hit["同一帧的瞄准姿态与地面求交"]:::patch
    hit --> initial{"首次落笔与已有确认高度一致？"}:::patch
    initial -->|冲突| retry["拒绝落笔 · 松开后重试"]:::patch
    retry --> draw
    retry -->|用户选择重新测地| floor
    initial -->|一致、未设偏好或已有笔迹| gate{"同一平面且笔迹连续？"}:::patch
    gate -->|否| resume["回到末端或重新绘制"]:::patch
    resume --> draw
    gate -->|是| paint["原厂笔刷、插值与网格填充"]:::quest
    paint --> valid{"轮廓生成与边界检查通过？"}:::quest
    valid -->|通过| confirm
    valid -->|需要重画| draw
    old --> next
    confirm --> next
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef patch fill:#F1E8FF,stroke:#8455BA,color:#492373
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

该图表示要区分的用户路径，省略取消、重置和系统异常分支。已有边界可直接进入确认。原地模式沿用预设圆形，游戏区移动模式才提供自由绘制。没有进入手动地面步骤时，地面预览补丁不会生效。

| 责任点 | 代码或记录 | 如何核对 |
| --- | --- | --- |
| 设置入口 | [产品默认值](../../recipes/images/product_b/build_product_b.py) | `auto_stationary_in_vr_home` 与 `auto_stationary_in_vr_home_v2` 默认设为 0。核对设备实际状态和是否沿用旧边界。 |
| 地面预览 | [manual_floor](../../src/system_ext/config/guardian_mr_button.py) | 进入或重设时清除本轮手动采样标记。自动地面仅供预览，收到有效手动高度后才能提交 `setFloorHeight`。保留下压、微调、取消和选择手动边界。确认后把同一个高度交给原厂 `SetUserPreferredGroundPlaneHeight`。地图切换、取消和清除仍由 Guardian 管理。检查实际高度、手动确认和偏好更新日志。 |
| 绘制输入 | [状态与射线分析](../../tools/audit_tracking_sessions.py) | 关联同一设置会话内的地面、射线窗口、扳机和超时。输入采样本身不能证明射线命中了地面。 |
| 空间复用 | [状态采样](../../tools/capture_vrx_compat.py) | 锚点无效、定位失败和重新注册分别统计。重戴后核对同一房间的地面与边界。 |

### 原厂 v74 怎样判断画线围出了区域

Quest Pro 和 Quest 3 的 `Guardian.apk` 包含逐字节相同的 `libguardian.so`。在房间尺度模式，用户把手柄指向地面，按住扳机沿空地边缘画线。可以让笔迹稍微越过起点。原地模式使用预设圆形。

1. `GuardianRoomscalePaintingHelper` 把地面落点转换到 256 × 256 的网格。第一点从 `0x410258` 开始处理，续笔从 `0x4107ac` 开始，沿同一笔的相邻点插值。
2. `0x4f2b28` 画有宽度的笔迹。网格发生变化时，`GuardianSystem::FloodFillTiles`（`0x4f25f0`）从外侧填充，判断哪些格子已被围住。按住扳机期间就会计算。
3. 后续从网格提取平滑轮廓（`0x4f3b68`）。`FinalizePoints` 检查的是生成的多边形首尾，不能据此推算用户松开扳机时的吸附距离。边界能否确认还取决于后续检查。

[离线回放测试](../../recipes/images/system_ext_b/test_build_system_ext_b.py)对照全部 65,536 个格子。2 米见方的轨迹中，留 10 厘米缺口时中心填满，留 20 厘米时中心为空。从末端重叠补笔可以填满。缺口结果只适用于这组轨迹。原厂允许异地另起一笔，VRX 适配会拒绝它。回放继续执行原厂轮廓提取和 `FinalizePoints`，判断输出多边形是否包住画布中心。半径 0.95 米的圆、带缺口的线和接回末端后的轮廓分别与原厂比较。测试没有模拟界面、保存或再次定位。

### 手柄触地

原厂 v74 的 `InputSourceView` 从手柄的局部几何点计算世界坐标最低点。S1154 的 VRX 有实体灯环。[测地适配](../../src/system_ext/config/guardian_mr_button.py)从 S1154 的 `vendor/etc/qvr/ivctrl.yaml` 读取左右各 14 个灯珠。通过联想 `Pose::to_qvr_pose` 和 `getPoseWithPrediction` 验证从 SCTRL 到手柄本体的轴映射为 `(x,z,-y)`。按手分别保留外排 7 个点，用单精度浮点数存储米值。

新建原地边界的 `stationaryStart` 先进入手动测地，确认后再进入原厂圆形流程。已有边界复用与取消保留原路径。[触地计算](../../src/system_ext/config/guardian_contact.S)和房间尺度指针都读取已跟踪的 `grd_aim_pose`。构建时把灯珠坐标减去射线原点 `a`，运行时计算 `aim_y + min(dot(up, p_i - a))`。其中 `up` 是射线旋转矩阵的第二行。此定义与 ODM 的 S1154 射线配套。

测地要求方向、位置均有效并在追踪，且外排七个灯珠都低于瞄准原点。普通持握时指向确认按钮不再自动采样。将灯环向下贴地后再抬手，仍可用摇杆微调和确认。该条件只能辨认朝向，不能辨认桌子和地板，也无法推算外壳厚度。

### 同一地面上的连续笔迹

- v74 在 `0x4100a0` 读取指针姿态，随后在 `0x411adc` 再次取样。房间尺度手柄路径直接复用第一次的 VRX 姿态，保留原厂空间原点、地面高度读取和 `0x51742c` 射线求交。普通菜单和手势仍走原路径。
- 原厂 `GuardianMapDataMgr` 在 `0x28a568` 优先读取当前房间的地面高度，没有房间时读取地图服务。手动确认的偏好由 `GuardianMapMgr` 单独保存。模拟确认后切入旧高度的房间，原有逻辑会把错误的第一笔锁为整张画布的高度。
- 首次用手柄落笔时通过同一个地图管理器读取原厂偏好（`0x28a528 → 0x2933e8`）。有效偏好和落点高度相差超过 1 毫米时拒绝起笔。房间恢复一致后可重新扣扳机。持续冲突时需用户返回重新测地，适配层不自动更改地图或切换界面。没有偏好时沿用原厂投影平面。
- 每张画布在原生网格末尾增加 12 字节，四个分配位置都会清零。首个有效落笔记录世界高度。续画仅检查画布高度，允许 1 毫米浮点误差，超出时断笔。重新绘制会释放旧画布。高度改变时须重新确认地面并重画。
- 连续移动沿用原厂插值。超过 100 个原厂插值步长、无有效命中、手柄切换或失追都会中断。每次更新指针时核对手别，两次落笔之间短暂换手也会断笔。松手时即使房间数据已释放，也会结束当前笔画。松手再扣或失追后续画，须从前一笔末端两格半径内接回。异地重新扣下会拒绝整笔，需松手后回到末端再扣。要选新起点请使用重画。
- 原厂填充仍按已围住的区域判断，适配层不会跨缺口补线或代替用户确认。

### 实机排查

开启诊断后，`VrxCompat floor_ray` 记录同一配准变换下的联想原厂射线原点和方向。分析工具仅在手动地面已确认、绘制窗口开启、对应手扳机按下且预测时间有效时，按该高度求交并记录 `estimated_floor_hits`。它用于核对空间基准，无法代替 Guardian 实际命中或保存结果。Quest 端继续接收手柄本体位姿，避免对握持点和射线做两次偏移。

诊断开关 `log.tag.VrxCompat=D` 启用后，`VrxCompat boundary` 只在落笔、拒绝、中断、续接和松手等状态变化时输出。`slot_change` 表示按住扳机时指针换手，`no_pose` 表示缺少可用位姿。会话报告的 `brush_events` 记录画布高度和相对确认值的差，同一会话重新测地时清除上次确认值和扳机状态，缺少新确认值时不推算。落笔只证明进入笔刷，不能证明边界通过、已保存或已对齐实体地面。实机确认前请勿依赖虚拟边界走动。

检查每个绘制窗口的 `pose_timeouts`、`prediction_warnings` 和 `failed_dialog`。超时记录附带最近一次扳机样本是否大于半量程，缺少样本时为未知。该字段不决定按键行为。v74 拒绝超过 200 毫秒的手柄预测，联想失追期间不应补画线段、伪造新位姿或自动认可尚未验证的活动区域。

[会话分析](../../tools/audit_tracking_sessions.py)将机身键、拒绝、面板与实体键请求、灰度启动、首个已观测提交分别记录在 `passthrough_attempts`。五秒内按事件顺序关联，遇到新请求、关闭或拒绝就截断。已运行的流可能不再启动，缺少日志不能判为显示失败。每个边界会话单列地面来源、选中的模式、射线窗口、扳机和超时，不从原地圆形推断自由绘制成功。
