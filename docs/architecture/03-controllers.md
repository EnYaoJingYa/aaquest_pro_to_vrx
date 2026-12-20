# 03　联想手柄如何进入 Quest

[系统总图](README.md)　·　[上一页 · 追踪](02-tracking.md)　·　[下一页 · 显示](04-display.md)

**连接、按键和空间位姿分开传输。** 两手可以独立出现，一只手的连接状态不能证明另一只手已追踪。原生服务使用同一目标时刻的两套头姿，把联想世界中的手柄本体变换到 Quest 世界。

## Quest 3 式头显追踪 × VRX 实体手柄

这里有三种角色。Quest Pro v74 提供运行环境，Quest 3 提供头显追踪型手柄的兼容目标，VRX 提供实体手柄、传感器与解算后的位姿。Quest Pro 自追踪手柄的路径不参与这条链路。

```mermaid
flowchart LR
    mode["Quest 3 · 头显追踪型"]:::quest
    real["VRX · 左右实体手柄"]:::vrx
    flags["头显追踪 · 位 9"]:::bridge
    model["型号 Lenovo VRX"]:::bridge
    host["Quest v74 · CMS 槽位"]:::quest
    mode -.->|能力语义| flags
    real --> model
    flags --> host
    model --> host
%%styles
```

[配对记录](../../src/system_ext/controller/gateway_native/sources/vrx_controller_paired.cpp)设置 `1u << 9`，不置自追踪位 10。`model` 写入 `Lenovo VRX`。图中虚线表示行为参考，构建不需要装入 Quest 3 手柄固件。[控制器服务](../../src/system_ext/controller/quest_host/source/vrx_controller_unavailable.cpp)向 CMS 提供[联想工厂描述](../../src/system_ext/controller/gateway_native/sources/vrx_controller_factory.h)，向 trackingserver 提供[适合 v74 解析的标定结构](../../src/system_ext/controller/gateway_native/sources/vrx_controller_quest_calibration.h)。其中 LED 几何来自 VRX。兼容结构的 IMU 和镜头字段不参与本工程的手柄位姿解算。

## 数据与触觉方向

```mermaid
flowchart TB
    oem["VRX · HandShankService"]:::vrx
    qvr["VRX · QVR 头姿"]:::vrx
    helper["ODM 头姿辅助服务"]:::bridge
    gate["PoseGateway.apk"]:::bridge
    socket["vrx.controller.pose"]:::file
    qhead["Quest 头姿库"]:::quest
    subgraph scaffold["system_ext · 手柄服务"]
        state["按手维护地址、连接与输入"]:::bridge
        pose["PoseLoop · 时效和重新捕获"]:::bridge
        reg["双头姿配准与送达预测"]:::bridge
        provider["IControllerProvider"]:::bridge
    end
    cms["Quest 控制器管理服务"]:::quest
    inj["Quest 位姿注入接口"]:::quest
    oem <-->|取样与震动| gate
    gate <--> socket
    socket --> state
    socket --> pose
    state --> provider <-->|输入与震动| cms
    qvr --> helper --> reg
    qhead --> reg
    pose --> reg
    reg -->|逐字段提交| inj
    provider -.->|触觉命令| socket
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

图中的手柄服务为 `vrx-controller-scaffold`。虚线是它经套接字回发的触觉命令，双向箭头表示接口同时传输输入和反馈。网关同时回送触觉执行结果。连接与按键进入控制器管理路径，位姿通过独立 Binder 接口 `ITrackingDataInjectionService` 提交。图中的 `vrx.controller.pose` 是抽象命名空间内的本地套接字。

## 从两个世界得到同一个本体位姿

用 `A_from_B` 表示将 B 坐标变换到 A 坐标。三个输入都应对应同一单调时钟目标 `t`。

```text
QuestWorld_from_Body(t)
  = QuestWorld_from_Head(t)
  × inverse(LenovoWorld_from_Head(t))
  × LenovoWorld_from_Body(t)
```

- [联想侧取样](../../src/system_ext/pose_gateway/java/ControllerPoseGateway.java)按槽位管理服务绑定、手别和世代。保留本体、握持点、射线和测量时间，避免把射线当本体送入 Quest。
- [ODM 头姿辅助程序](../../src/odm/vrx_controller_qvr_helper.cpp)使用[工厂生成的头部参数](../../src/odm/build_controller_head_helper.py)。[双头姿读取器](../../src/system_ext/controller/gateway_state/source/vrx_controller_heads.cpp)通过 `IHeadProvider` 向辅助程序取联想头姿，通过 `libheadtracker.oculus.so` 查询 Quest 头姿。
- [位姿循环](../../src/system_ext/controller/gateway_state/source/vrx_controller_state_stream.cpp)调用[配准与预测](../../src/system_ext/controller/gateway_native/vrx_controller_head_alignment.h)。当前逻辑按本体配准，不用固定距离或角度覆盖工厂参数。速度预测只处理送达延迟，无法消除静止时的模型偏移。
- 头显仅有有效旋转时，暂停双手空间注入，保留配对和按键，持续向联想头姿服务请求新样本。恢复到新鲜且时间推进的 6DoF 后，丢弃旧测量和旧配准，左右手独立重新捕获。`controller reference` 记录空间状态切换，`resumed hand=` 表示新样本已提交。最终显示还需检查 Quest 侧有效位姿和佩戴效果。
- [Quest 注入实现](../../src/system_ext/controller/quest_host/source/vrx_quest_tracking_injection.cpp)在等待 Binder 后再检查时效，分别提交位置、朝向、加速度和速度。入队、接收部分字段和接收全部字段是不同结果。
- [控制器接口与触觉](../../src/system_ext/controller/quest_host/source/vrx_controller_unavailable.cpp)和[启动声明](../../src/system_ext/config/vrx_controller_unavailable.rc)共同确定设备接口。文件名含 `unavailable` 的历史源码仍有实际实现。

## 什么时候需要重新捕获

| 条件 | 处理范围 | 可观测信号 |
| --- | --- | --- |
| 单手缺少有效位姿达 250 ms | 只失效对应手的位姿，保留另一手的期限 | `pose_timeout hand=` |
| 头姿服务重启或读取期间发生切换 | 丢弃当前批次，两手都重新取样，保留配对 | `head session reset reason=` |
| Quest 头姿持续失败或无效达 250 ms | 可以重建一次句柄，直至成功或服务变更才再次允许 | `read_failed`、`invalid_pose` |
| 服务仍运行且返回数值有效的旧头姿 | 仅靠服务代次和读返回值无法证明数据新鲜 | 对照头姿时间、手柄目标时间、实际测量时间 |

静止偏位仍需核验最终 Quest 模型的原点。启用诊断时，按同一只手和相同 `target` 关联 `VrxCompat local` 与 `VrxCompat local_q`，分别查看头部坐标系内三种参考点的位置和四元数。不能把离线矩阵一致性当作透视对齐验收。

### 扳机输入

无线电完整状态与联想网关增量事件共用扳机零位过滤。原始值 9 和 10 之间的最低档跳变归零，握键、触摸和其余档位独立。网关延迟达到 250 毫秒的按下事件不再补发。连续 20 毫秒较新的无线电松开样本可纠正漏掉的松开，样本间隔超过 10 毫秒重新计时。光学失追本身不取消长按。用 `VrxCompat event`、`VrxCompat input` 和 `VrxCompat radio release` 区分事件源、实际发送值与松开纠正。

[网关编译](../POSE_GATEWAY.md)　·　[ARM64 配准回放](../../tests/test_controller_registration.py)　·　[诊断工具](../../tools/capture_vrx_compat.py)

## SCTRL 初始化和恢复

[联想服务绑定](../../src/system_ext/pose_gateway/java/LenovoControllerHost.java)分别连接输入插件和 S1154 手柄服务，向后者注册独立的客户端。原厂服务在首个客户端注册时恢复追踪，最后一个退出时暂停。息屏时释放本会话的注册。无线电已连接、能收按键并不能证明光学位姿有效。

[预测接口](../../src/system_ext/pose_gateway/native/vrx_controller_prediction.cpp)按服务实例和共享内存标识管理一组左右手共用的映射。第二只手接入时复用映射，避免重置两手的读取游标。服务或映射变化时重新初始化。

[单手健康检查](../../src/system_ext/pose_gateway/java/ControllerPoseHealth.java)在取样时间冻结 1.5 秒、持续未初始化 3 秒或跟踪有效但预测失败持续 3 秒时尝试刷新。覆盖首次连接和运行中重新进入未初始化状态。所有活动手都已重试且再过 2 秒仍然冻结或持续异常，才允许重连一次共享会话。连续健康 5 秒或进入空闲后恢复重试额度。时间戳继续推进且状态为 `Lost` 时保留输入，避免遮挡导致循环重连。

佩戴时有手柄请求却没有有效位姿，[头姿辅助进程](../../src/odm/vrx_controller_qvr_helper.cpp)检查 QVR 时间戳。持续 6 秒无进展时，进程生命周期内只重建一次自己的客户端，只停止自己启动的模式。此操作不重启全局 QVR 服务。

## 参考坐标系切换

[双头姿配准](../../src/system_ext/controller/gateway_native/vrx_controller_head_alignment.h)用上一次变换预测新 QVR 头姿在 Quest 空间中的位置和朝向。比较相邻 250 毫秒内的残差，超过 12 厘米或 15 度时丢弃该批并重新捕获。阈值只用于发现突变，需实测误判率。共同转头和四元数正负号变化不触发重置。

[注入端](../../src/system_ext/controller/quest_host/source/vrx_quest_tracking_injection.cpp)分别管理左右手的失效代次。每次 Binder 写入前检查代次、头姿冻结和目标时间。一次姿态拆成五次原厂调用，任何一项失败即停止本批，已接受的部分无法回滚。单手失效不清空另一手。头姿冻结、仅旋转有效或参考系切换时，停止双手后续空间写入，保留实际配对与输入。v74 的五个字段更新接口没有单手失效指令，已经写入的旧姿态仍可能出现在 Quest 转储中，判断时须比较时间戳。静态握持点、倾斜与射线偏差还需要实机对齐验证。
