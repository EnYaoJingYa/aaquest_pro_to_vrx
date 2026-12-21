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
    draw --> paint["投影地面点 · 插值绘制 · 网格填充"]:::quest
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

[离线回放测试](../../recipes/images/system_ext_b/test_build_system_ext_b.py)给原厂库和适配库输入相同的地面落点，比较全部 65,536 个格子。2 米见方的测试路径在一条边中间留 10 厘米缺口时中心填满，留 20 厘米时中心为空，补一笔跨过缺口后填满。两笔间缺一整边时中心仍为空。数值仅适用于该组轨迹，不能设为通用阈值。测试跳过界面、轮廓发布与保存，不覆盖实际射线投影、手柄失追或房间定位。

### 手柄触地

原厂 v74 的 `InputSourceView` 从手柄的局部几何点计算世界坐标最低点。S1154 的 VRX 有实体灯环。[测地适配](../../src/system_ext/config/guardian_mr_button.py)从 S1154 的 `vendor/etc/qvr/ivctrl.yaml` 读取左右各 14 个灯珠。通过联想 `Pose::to_qvr_pose` 和 `getPoseWithPrediction` 验证从 SCTRL 到手柄本体的轴映射为 `(x,z,-y)`。按手分别保留外排 7 个点，以 1/1024 米为单位存储。

新建原地边界的 `stationaryStart` 先进入手动测地，确认后再进入原厂圆形流程。已有边界复用与取消保留原路径。[触地计算](../../src/system_ext/config/guardian_contact.S)仅在测地调用拿到有效手柄时，读取 `grd_aim_pose`。S1154 射线与本体轴平行。构建时把各灯珠坐标减去射线原点 `a`，运行时计算 `aim_y + min(dot(up, p_i - a))`。`up` 是射线旋转矩阵的第二行。ODM 中的射线定义与本页测地算法需配套使用。其余调用保留模型处理。没有有效手柄测量时走无效返回，避免把错误的高度写入地面。轮廓填充和碰撞检测保留原厂逻辑。外排灯珠只能近似环面，配置未给出外壳厚度。须分别确认触地、抬手、开始绘制及重戴后的地面。

### 实机排查

开启诊断后，`VrxCompat floor_ray` 记录同一配准变换下的联想原厂射线原点和方向。分析工具仅在手动地面已确认、绘制窗口开启、对应手扳机按下且预测时间有效时，按该高度求交并记录 `estimated_floor_hits`。它用于核对空间基准，无法代替 Guardian 实际命中或保存结果。Quest 端继续接收手柄本体位姿，避免对握持点和射线做两次偏移。

用户已能用手柄定位地面。实测进入绘制后地面仍有偏差，轮廓未正常闭合。定位与边界通过前请勿依赖虚拟边界走动。

检查每个绘制窗口的 `pose_timeouts`、`prediction_warnings` 和 `failed_dialog`。超时记录附带最近一次扳机样本是否大于半量程，缺少样本时为未知。该字段不决定按键行为。v74 拒绝超过 200 毫秒的手柄预测，联想失追期间不应补画线段、伪造新位姿或自动认可尚未验证的活动区域。

[会话分析](../../tools/audit_tracking_sessions.py)将机身键、拒绝、面板与实体键请求、灰度启动、首个已观测提交分别记录在 `passthrough_attempts`。五秒内按事件顺序关联，遇到新请求、关闭或拒绝就截断。已运行的流可能不再启动，缺少日志不能判为显示失败。每个边界会话单列地面来源、选中的模式、射线窗口、扳机和超时，不从原地圆形推断自由绘制成功。
