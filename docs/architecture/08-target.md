# 08　建议架构 · 把适配责任放到明确的接口上

[现有实现](README.md)　·　[审核依据与优先级](07-review.md)

**目标设计，尚未实施。** 保留 Quest Pro v74 的应用、空间交互和运行时，手柄采用 Quest 3 式头显追踪语义，设备数据来自联想 VRX。下图从上往下表示依赖。绿色是本工程应承担的能力，紫色是只能在原有接口边缘处理的兼容点。节点描述职责，允许复用现有进程。

```mermaid
flowchart TB
    subgraph questSide["01　Quest Pro v74 · 大厅、面板与应用"]
        room["Guardian 与 MR"]:::quest
        track["TrackingService"]:::quest
        input["Quest 3 式手柄接口"]:::quest
        xr["XR 合成器"]:::quest
    end
    subgraph edge["02　Quest 接口适配"]
        streams["相机与 IMU 接口"]:::bridge
        pose["位姿配准与输入"]:::bridge
        present["显示与交换接口"]:::patch
    end
    subgraph shared["03　共用规则"]
        progress["采样、发布与消费进度"]:::bridge
        space["时钟、空间与会话代次"]:::bridge
        pacing["呈现时间与刷新反馈"]:::bridge
    end
    subgraph vrxSide["04　VRX S1154"]
        cap["相机与惯性采集"]:::vrx
        pads["联想手柄与 QVR 头姿"]:::vrx
        screen["SDE 与显示驱动"]:::vrx
    end
    room --> streams
    track --> streams
    input --> pose
    xr --> present
    streams --> progress
    streams --> space
    pose --> space
    present --> pacing
    progress --> cap
    space --> pads
    pacing --> screen
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef patch fill:#F1E8FF,stroke:#8455BA,color:#492373
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

总图省略跨列反馈。配准需要两套头姿，显示需要预测所用的头姿时间，Guardian 需要空间状态和手柄输入。应用继续通过原有 Quest 接口消费结果。共用规则由小型本地库、已有服务内部状态和低频状态通知实现。正常图像、IMU 和位姿走现有数据通道，避免每帧新增跨进程往返或中心锁。

## 四条接口约定

| 交接边界 | 必须能回答的问题 | 建议放在哪里 |
| --- | --- | --- |
| 采样与时间 | 数据什么时候采到，何时到达，转换自哪个时钟，何时预测？ | 在采集边界保留原始采样时间、单调时钟换算、序号和到达时间。单独记录目标预测时间。挂起恢复后复核时钟偏移。 |
| 坐标与标定 | 位姿描述哪个点，在哪个世界，是否发生重定位？ | 为机身、双目、IMU、联想本体、握把、射线和 Quest 显示模型明确单位、轴向和变换方向。工厂外参与房间定位分开。 |
| 所有权与恢复 | 由谁持有这一帧，谁有权重开物理设备？ | 摄像头按物理会话管理，每个消费者独立记录租约。传感器源处理硬件问题，客户端处理自己的队列。 |
| 可用性与验收 | 数据仍在更新吗，是否已交付、消费、显示？ | 分别记录源、队列、消费者与显示进度。有效标志、进程状态和请求成功只作局部证据。 |

这些字段优先保存在适配层内部。原厂 ABI 固定时保留其原始结构，用内部序号或旁路统计关联，不能随意扩展原生报文。没有可靠源时间时标为未知。诊断默认只记录延迟、计数和原因，详细位姿按需短时打开。

## 一次停流应该怎样处理

```mermaid
flowchart TB
    demand["有活动订阅且需要追踪"]:::file
    check{"哪一段停止推进？"}:::bridge
    source["采集端 · 核查空读"]:::vrx
    queue["队列 · 核查积压与归还"]:::bridge
    client["消费端 · 核查头姿"]:::quest
    recover["由故障所在层执行有限恢复"]:::bridge
    proof{"新数据已被消费？"}:::bridge
    healthy["恢复依赖该数据的功能"]:::quest
    halt["保持降级并记录原因"]:::file
    demand --> check
    check -->|源时间不动| source
    check -->|队列停滞| queue
    check -->|头姿停更| client
    source --> recover
    queue --> recover
    client --> recover
    recover --> proof
    proof -->|是| healthy
    proof -->|否或无法确定| halt
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef patch fill:#F1E8FF,stroke:#8455BA,color:#492373
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

- **先判需求。** 未佩戴、无活动订阅、正常暂停或传感器被关闭时，不按硬件故障恢复。首次等待、稳定运行和唤醒后的等待分别计时。
- **只恢复出错的层。** 一路消费者占满缓冲区时保留它的所有权，继续服务健康客户端。多个客户端指向同一硬件故障时只执行一次物理重开，复用现有互斥和重试上限。
- **新旧样本不可混用。** 服务重建、流重开、时钟复位和空间重定位分别维护代次。丢弃跨代位姿，同时允许旧队列合法归还已借出的帧。单手丢失不清空另一手。
- **显示故障独立排查。** 头姿、图像、输入都在推进时才把连续旧帧定位到渲染或呈现链。面板时序暂不可读时优先恢复基础画面。没有可信定位时保留明确的失追状态，避免用旧位置完成边界确认。

## 目标验收样例

| 故障注入或回放 | 应观察到的行为 |
| --- | --- |
| 头显静止且时间继续更新 | 保持可用，不用坐标变化判断追踪健康。 |
| 头姿数值合理、时间冻结而服务仍运行 | 标记停止更新，停止使用依赖旧头姿的空间数据，保留真实连接和按键。 |
| 一只手柄断开、另一只正常 | 在线手继续工作，不合成点击，不沿用另一只手的姿态。 |
| 单个图像客户端不归还缓冲区 | 定位到该客户端，不强制回收合法租约，不反复重开整个硬件。 |
| 模拟相机返回成功但无首帧 | 保持等待或有界降级，不能仅依据启动返回值报告恢复。 |
| 设备休眠、唤醒并重定位 | 重建时间基线，重新确认空间映射，再开放与地面相关的交互。 |
| 头姿持续更新但显示重复旧帧 | 独立关联渲染、交换、栅栏和刷新，保留原有防撕裂路径。 |

具体超时和恢复次数要按各通道正常间隔、唤醒耗时和故障回放确定。目标架构不要求替换全部 Quest 原生库，也不要求新增独立后台进程。
