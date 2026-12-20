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
    entry -->|新建并进入地面步骤| floor
    pad -->|高度与微调| floor
    floor --> choice
    choice --> ring
    choice --> draw
    pad -->|指向与按住| draw
    ring --> confirm
    draw --> confirm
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
| 地面预览 | [manual_floor](../../src/system_ext/config/guardian_mr_button.py) | 新实例第一次有效的手动高度初始化预览。后续保留原厂的下压和微调。确认有手动更新记录。 |
| 绘制输入 | [状态与射线分析](../../tools/audit_tracking_sessions.py) | 关联同一设置会话内的地面、射线窗口、扳机和超时。输入采样本身不能证明射线命中了地面。 |
| 空间复用 | [状态采样](../../tools/capture_vrx_compat.py) | 锚点无效、定位失败和重新注册分别统计。重戴后核对同一房间的地面与边界。 |

用户实测仍有异常，定位与边界通过前请勿依赖虚拟边界走动。

[会话分析](../../tools/audit_tracking_sessions.py)将机身键、拒绝、面板与实体键请求、灰度启动、首个已观测提交分别记录在 `passthrough_attempts`。五秒内按事件顺序关联，遇到新请求、关闭或拒绝就截断。已运行的流可能不再启动，缺少日志不能判为显示失败。每个边界会话单列地面来源、选中的模式、射线窗口、扳机和超时，不从原地圆形推断自由绘制成功。
