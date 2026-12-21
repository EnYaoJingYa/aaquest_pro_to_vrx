# 08　运行控制图

[系统总图](README.md)　·　[故障证据与验收范围](07-review.md)

Quest Pro v74 保留追踪算法、Guardian 和显示合成。VRX S1154 提供硬件和工厂标定。联想 SCTRL 解算带环手柄位姿，Quest 按头显追踪接口接入，JEDI 模型在握持坐标中对齐 VRX 灯环。下图与总图描述同一套代码，箭头表示运行期的控制流。

```mermaid
flowchart TD
    source["VRX 相机与 IMU"] --> deliver["队列交付与客户端归还"]
    source -->|采集异常| local["各自有限恢复"]
    deliver -->|定位队列空闲可写<br/>三秒无首次提交| reopen{"本轮重开少于两次"}
    reopen -->|是| local
    reopen -->|否| heartbeat["相机报告首帧失败<br/>提交首帧或停流后撤销"]
    local --> source
    deliver -->|无空槽| waitSlot["等待归还并保留租约"]
    waitSlot --> deliver
    deliver --> track["Quest TrackingService"]
    track --> monitor["独立监测线程每两秒检查"]
    monitor --> credible{"佩戴中且引擎运行<br/>同一服务与佩戴代次<br/>时间和状态有效"}
    credible -->|缺少证据| unknown["重建观测基线<br/>禁止重启"]
    credible -->|6DoF| advances{"头姿源时间推进"}
    credible -->|仅旋转有效| noPosition["暂停双手空间配准<br/>保留配对和按键"]
    noPosition --> stalled{"已消费过图像且计数停更<br/>新鲜头姿和 IMU 连续推进<br/>至少五段共十秒"}
    stalled -->|否| cold{"无首帧且相机仍报告本次失败<br/>头姿和 IMU 连续推进<br/>至少五段共十秒"}
    heartbeat --> cold
    cold -->|否| observe
    cold -->|是且佩戴及服务代次未变| report
    stalled -->|是| report
    advances -->|是且样本新鲜| ready["解除冻结<br/>丢弃旧坐标系内的手柄样本"]
    advances -->|停更达到三秒| hold["停止空间注入<br/>保留配对和按键"]
    hold --> confirmed{"连续至少三段共六秒<br/>相机和惯性消费都增加"}
    confirmed -->|否| stuck{"头姿及两项非零消费计数<br/>同时冻结至少五段共十秒"}
    stuck -->|是| report
    stuck -->|否| observe["保持观察"]
    confirmed -->|是| report["记录故障与消费计数"]
    report --> monitor
    ready --> hands["逐手核对新测量和预测目标<br/>配准手柄本体再注入"]
    hands --> profile["根据联想标定生成 grip 和 aim"]
    profile -->|aim 与灯环接触点| guardian["Guardian 原厂地面和边界流程"]
    track --> display["原厂预测和合成"]
    sde["VRX 内屏 SDE 事件"] --> timing{"显示时序可信"}
    timing -->|是| adaptive["允许原生自适应调度"]
    timing -->|否| basic["保留基础显示"]
    adaptive --> display
    basic --> display
```

## 权限与故障边界

- [进度状态机](../../src/system_ext/controller/gateway_native/vrx_tracking_progress.h)只比较同一服务观测。超过六秒的采样空档、计数回退或服务代次变化重建基线。静止坐标没有参与冻结判断。只剩旋转时旧位置不可用于手柄配准。已确认冻结后须在同一代有效 6DoF 样本中再次观察到源时间推进才恢复空间注入。
- [启动规则](../../src/system_ext/config/build_system_ext_config.py)在佩戴事件到来时请求启动追踪服务。[监测策略](../../src/system_ext/config/policy/vrx_tracking_monitor.cil)只提供观测所需的访问权限。监测线程无法通过属性请求重启。
- 追踪服务的两类消费计数用于确认下游收到数据，不能定位每一路传感器的故障。控制器进程停止时监测不可用。相机按 SDK 会话分别管理，启停互斥，不能用一个客户端的归还替代另一客户端的租约。
- 原厂显示和 Guardian 继续独立处理请求。恢复追踪不会强行开启透视、重设地面或清空房间数据。验收按[故障证据](07-review.md)分开进行。
