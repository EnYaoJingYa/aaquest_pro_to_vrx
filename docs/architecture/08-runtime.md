# ThinkReality VRX 专属 Quest 系统运行控制图

[系统分层](README.md) · [板级与启动](06-startup.md) · [追踪采集](02-tracking.md) · [手柄](03-controllers.md) · [显示](04-display.md) · [空间交互](05-guardian.md)

以下各图描述同一套 VRX 固件的目标行为。Quest Pro v74 提供系统和应用接口。VRX 机型定义决定实际能力，机型适配层实现 Quest 调用的接口，VRX BSP 控制硬件。箭头表示控制或数据依赖，图中的活动不要求各自建立进程。联想手柄保持现有固件，配对、激活与追踪流程都不包含手柄升级。实际开发状态见[离线构建](01-build.md)。

## 1. 上电、首次设置和日常启动

```mermaid
flowchart TD
    boot["VRX 引导链"] --> mode{"关机插电？"}
    mode -->|是| charge["VRX 充电保护与双眼电量显示"]
    charge -->|开机| normal
    mode -->|否| normal["VRX 内核、设备树与固件"]
    normal --> early["原生依赖就绪后启动 USB 调试"]
    normal --> libs["挂载系统与 VNDK 30，核对接口"]
    libs --> profile["加载机型能力、标定与调度策略"]
    profile --> panel["VRX 显示就绪后启动硬件合成与 SurfaceFlinger"]
    profile --> sensors["注册传感器接口和接收器，共享一次双手状态查询，逐手核实身份"]
    profile --> network["联网、时间和账号服务"]
    panel --> setup{"原厂首次设置已完成？"}
    setup -->|否| wizard["联想手柄首配与激活"]
    sensors -.->|首次设置期间提供绑定状态| wizard
    wizard --> lesson["取得有效位姿后完成教学"]
    lesson --> check{"原厂必要步骤完成？"}
    network -.->|提供授权状态| check
    check -->|否| waitstep["继续未完成的项目"]
    waitstep --> check
    check -->|是| done["原厂引导保存完成状态"]
    done --> home["Quest 大厅与应用"]
    setup -->|是| home
```

USB 调试不等待 XR、联网或手柄。显示启动使用 VRX 真实硬件事件，不等待 SyncBoss。配对从首次设置页面发起，已有绑定走激活。原厂引导决定账号和配对页面顺序，移除眼动、面部和磁吸底座条件。日常启动仍逐手查询，不因查询结果强制重走引导。启动所需库、接口与实际服务分别核实，见[跨版本装配](01-build.md)。

### 无界面时的 USB 调试

```mermaid
flowchart TD
    init["VRX 内核与 Android init"] --> ready{"必要挂载、adbd 与 USB 可用？"}
    ready -->|否| rescue["按故障阶段使用独立恢复入口"]
    ready -->|是| auth["USB 枚举，adbd 校验主机身份"]
    trust["固件内当前开发机公钥"] --> auth
    saved["已记住的用户授权，存在时读取"] --> auth
    auth --> known{"认证通过？"}
    known -->|是| shell["默认 Root Shell，可采集启动日志"]
    known -->|否| lock["保持未授权，不开放 Shell"]
    lock -->|界面可用且用户批准新主机| auth
```

当前开发机首次连接依靠固件中的公钥认证，无需佩戴或提前点过弹窗。未完成 USB 枚举时无法使用这条路径。具体依赖和恢复能力见[启动与调试](06-startup.md)。

## 2. 每只手柄独立处理配对、激活和可用性

佩戴、模式切换和唤醒时，重新核实 ODM 默认类型、当前模式和逐手标定。无线绑定和首次按键在光学定位前即可工作。

```mermaid
flowchart TD
    bootRadio["hal 阶段启动 vrx-controller"] --> wiring{"接线、锁和共享内存通过？"}
    wiring -->|是| inventory{"双手清单读取完整？"}
    wiring -->|否| stopRadio["停止启动，保留绑定，不自动重启"]
    inventory -->|超时或错误| stopRadio
    inventory -->|有效，允许未绑定| provide{"IControllerProvider/default 注册成功？"}
    provide -->|否| stopRadio
    provide -->|是| publish{"IPairing/default 注册成功？"}
    publish -->|否| stopRadio
    publish -->|是| lookup
    publish -->|是| trackingClient["追踪服务查询同一份手柄清单"]
    publish -->|是| bound{"至少绑定一手？"}
    bound -->|否| awaitPair["等待前台配对请求"]
    bound -->|是| watch["启动接收，核对最新绑定掩码"]
    watch -->|不符或查询失败| stopRadio
    watch -->|相符| observe["逐手读新包，更新连接和电量"]
    observe -->|检测到休眠时间差前移| refresh["停止旧会话，复读双手清单"]
    refresh -->|成功| bound
    refresh -->|失败| stopRadio
    observe -->|时钟倒退或读取失败| stopRadio
    ui["Quest 首次设置或系统设置"] --> cms["Quest 控制器管理服务"]
    cms --> scan{"原厂前台检查通过并取得 VRX 扫描入口？"}
    scan -->|否| reject["原厂报错，不发无线命令"]
    scan -->|是| lookup{"VRX 配对服务可用且调用方身份通过？"}
    lookup -->|否| unavailable["显示服务不可用，保留绑定，不发无线命令"]
    lookup -->|是| read["按手别读已确认的状态"]
    read -->|查询中| wait["等待接收器，本次不显示配对组合键"]
    read -->|有结果| result
    wait -->|身份核对结束| read
    query["接收器串行查询双手绑定状态"] --> result{"指定手别的状态"}
    result -->|已有绑定| identity{"核对本侧地址和序列号"}
    identity -->|失败、重复或手别不符| err
    identity -->|身份变化| change["取消旧操作，丢弃该手旧队列"]
    change --> ready
    identity -->|身份确认| ready{"该手状态"}
    result -->|查询失败| err["显示读取异常，保留绑定"]
    err --> slot{"应答槽已确认空闲？"}
    slot -->|是，可重新查询| query
    slot -->|超时未清| late["隔离并丢弃匹配的迟到应答，不更新身份"]
    late -->|核实已清空| slot
    result -->|确认未绑定| pair["Quest 首配或设置展示 VRX 组合键"]
    pair -->|提交前台请求| awaitPair
    awaitPair -->|独占命令端口并确认绑定| query
    awaitPair -->|成功后按新清单开流| bound
    ready -->|休眠| wake["提示按一下任意键激活"]
    wake -->|该手首个新输入| serial
    ready -->|在线| serial{"本侧序列号读回有效？"}
    serial -->|否| err
    serial -->|是| paired["JEDI 绑定记录，标明左右手和头显光学追踪"]
    paired --> link{"该侧连接位有效且本次会话收到新包？"}
    link -->|否| idle["保留绑定，等待本侧连接或新包"]
    idle -->|状态变化| ready
    link -->|是| online["按地址更新在线状态和电量"]
    online --> stream{"原厂服务已为该身份开流？"}
    stream -->|否| waitStream["记录开流错误，保留绑定"]
    waitStream -->|状态变化| ready
    stream -->|是| live["上报按键和 IMU，接收震动请求"]
    live --> pose{"Quest 报告的位置有效且新鲜？"}
    pose -->|是| active["该手参与教学、指向和交互"]
    pose -->|否| partial["保留连接，按原厂标志报告追踪状态"]
    partial -->|新观测| pose
    active -->|光学质量变化| pose
    active -->|断连或休眠| query
    partial -->|断连或休眠| query
```

接收器保存无线绑定，Quest 决定提示和输入焦点。首次配对页由系统打开对应手别的配对窗口，无需用待绑定的手柄点击。唤醒按键不触发界面点击。一侧等待、失追或休眠时，另一侧继续工作。用户从原厂设置明确发起换绑才进入解绑流程。

## 3. 采集请求、手柄解算和双眼呈现

### 从请求到可用观测

```mermaid
flowchart TD
    request["Quest 追踪、手势与 MR 请求"] --> mode["按 VRX 能力仲裁采集模式"]
    mode --> camera["相机控制端配置曝光与帧时隙"]
    mode --> radio["接收器控制端执行逐手灯光请求"]
    camera --> frames["灰度与 RGB 的实际帧和曝光起止"]
    radio --> samples["手柄 IMU、无线状态和亮灯依据"]
    frames --> align["关联时钟、标定、会话和帧号"]
    samples --> timebase["保留原始启动时钟，按会话换算至单调时钟"]
    timebase -->|偏移区间相交且包在本会话内| align
    timebase -->|休眠导致偏移跳变| stopHand["取消旧输入，结束旧会话，新会话重新采时"]
    imu["S1154 SSC 加速度、角速度与温度"] --> pair["按陀螺仪时刻配对，检查采样缺口"]
    pair --> fmq["IImu/default，追踪与校准独立队列"]
    fmq --> align
    align --> quality{"各流观测是否有效？"}
    quality -->|按流有效| publish["交给对应消费者"]
    quality -->|缺失或过期| invalid["该流报告异常，保留其他有效流"]
    publish --> release["所有使用者完成后归还缓冲"]
    invalid -->|已取得缓冲| release
```

相机和无线各有一个配置写入端。接收器状态不能证明灯点可见，需对照短曝光像素。新模式以实际生效帧为界。按订阅者和手别报告质量，单手观察异常不会让头部或另一只手跟着失效。

### 从观测到显示

```mermaid
flowchart TD
    headData["环境曝光与头显 IMU"] --> head["Quest 2 头部融合与地图"]
    ring["短曝光、手柄 IMU 和 14 灯标定"] --> pose["Quest 2 JEDI 带环解算"]
    head -->|同一地图与观测时刻| pose
    head --> room["房间与地面有效性"]
    room --> guardian["原厂 Guardian"]
    pose -->|有效位置和射线| guardian
    pose --> ui["大厅与应用"]
    rgb["同步双 RGB 与灰度"] --> mr["Pro MR 服务，双彩摄能力待测"]
    head --> mr
    head --> xr["Quest 预测与合成"]
    ui --> xr
    guardian --> xr
    mr --> xr
    xr -->|图层与栅栏| display["VRX 显示接口与左右面板"]
    display -->|实际呈现时间| xr
```

追踪只启动 Quest 2 v74 的服务。其手柄提供者必须在原厂构造函数查询时可用。未绑定时仍需能查询每只手的真实状态。Pro MR 共享同一地图与采集端。见[手柄输入](03-controllers.md)和[透视接口](05-guardian.md)。显示接口不叠加头姿。逐个确认合成、追踪和 MR 线程实际执行的调度策略。

## 4. 大厅、应用和空间交互

```mermaid
flowchart TD
    model["VRX 机型定义"] --> caps["Android 设备特性与 XR 扩展"]
    model --> resources["联想手柄教学、按键图示和设置入口"]
    caps --> shell["Quest 大厅与系统面板"]
    resources --> shell
    shell -->|用户启动| app["已授权游戏或应用查询能力"]
    caps --> app
    app -->|满足运行要求| run["原厂接口提供画面、输入与音频"]
    app -->|缺少必需能力| unavailable["按实际情况报告不支持"]
    run -->|面板或透视请求| focus["Quest 管理焦点和会话"]
    focus -->|继续| run
    run -->|退出并释放资源| shell
```

同一应用在不同机型上的功能取决于实际硬件和接口支持。将安装资格、启动、会话建立和功能可用性分别记录。应用通过原厂接口使用 VRX 的手柄和显示能力，不需要单独接入联想协议。

- **透视**。机身短按和面板请求交给同一个 Quest 切换入口。允许后 MR 订阅所需帧，逐眼结果交给 XR 合成。拒绝时记录原厂原因。退出或启动失败均释放该次订阅。配对组合键与单按互斥。
### 何时允许使用已存边界

```mermaid
flowchart TD
    event["首次定位、摘戴或地图变化"] --> valid{"当前头部位置有效？"}
    valid -->|否| pause["显示边界不可用，暂停旧范围和写入"]
    valid -->|是| room{"房间和坐标关系"}
    room -->|尚未确定| pause
    room -->|同一房间且变换有效| restore["同步转换锚点、地面和轮廓"]
    room -->|确认新房间或没有记录| setup["原厂确认地面和范围"]
    restore --> active["按当前地图启用边界"]
    setup -->|原厂确认并保存| active
    active -->|头部失追或地图变化| pause
    pause -->|获得新定位结果| valid
```

绘制手失追时，仅暂停该手的有效采样，由原厂 Guardian 处理恢复或重画。不改变已确认的地面，不连接失追前后的端点。新地图有 6DoF 不代表可以使用旧房间轮廓。

## 5. 摘戴、休眠与唤醒

```mermaid
flowchart LR
    prox["VRX 唤醒型接近传感器"] -->|有效样本| wear["IPowerstate 佩戴通知"]
    wear --> policy["Quest 电源与佩戴策略"]
    idle["待机"] --> policy
    policy -->|确认唤醒或开始佩戴| begin["读取设备状态，建立新会话"]
    begin --> view["恢复基础画面"]
    begin --> sample["同步传感器，重新定位"]
    view -->|刷新事件有效| predict["按实测时序合成"]
    sample -->|新鲜有效头姿| spatial["发布当前地图内的位姿"]
    spatial -->|预测所需的头姿| predict
    spatial -->|单独确认房间关系| room["按房间状态恢复或重建边界"]
    spatial -->|停流| drain["停止新请求，等待在途资源释放"]
    predict -->|停流| drain
    begin -->|启动取消| drain
    drain -->|本次会话结束| idle
```

唤醒先恢复画面。实际刷新参数尚未就绪时使用已确认的 VRX 基础显示模式，收到新会话的真实刷新事件后再调度预测。重新读取每手连接状态和传感器时钟。摘下后的停流时机由电源和佩戴策略决定。任何启动阶段都能取消，未完成的订阅也要释放。停流不清除绑定、地图或已保存的边界。

## 6. 每帧由谁持有

1. 采集端按会话编号和原生帧号取得缓冲。记录获取结果、曝光信息、流和实际缓冲标识。原生缓冲和发给 Quest 的队列槽分别计数。
2. 复制交付时，复制完成即归还原生缓冲。零拷贝交付时，等全部使用者和同步栅栏完成再归还。每次成功获取只对应一次成功归还。失败保留返回码和持有方，禁止覆盖仍在读取的槽。
3. 各订阅者单独限流。慢速 MR 客户端不能占尽头部追踪缓冲。客户端退出、启动失败、取消、模式切换、休眠和重新佩戴都要清理未发布的帧。已借出的槽直到安全释放才可复用。
4. 开启新会话后，旧回调只能完成旧租约。旧图像、IMU、握持点和预测状态不能混入新会话。地图发生重定位时另记地图编号和原点变换。

## 7. 故障出现时看哪个信号

发生异常时保留首次失败的请求、时间与资源归属，向原厂服务报告真实状态。适配层不设置追踪服务重启守护进程，不通过重放过期数据维持有效标志。

| 首个异常 | 下一步定位 | 不允许的处理 |
| --- | --- | --- |
| 首帧为空或 `-22` | 区分申请、配置、取帧、配对、发布、归还，保留原生返回值与会话状态。先定位哪一层产生错误 | 把所有错误归为相机硬件坏，反复重启 |
| 灰度队列 8/8、RGB 绿幕 | 追踪最老未归还槽、关联客户端、栅栏和最后一次正常图像，分开看颜色格式与释放失败 | 强行回收、重复发最后一帧 |
| 6DoF 标志仍在，头姿时间不动 | 核对相机、IMU、队列、融合、预测、应用消费六级序号。姿态数值不变可正常，时间冻结不能标为新样本 | 重写时间戳、伪造平移 |
| 某手光学中断 | 保留另一手的实时输出。按原厂有效标志区分短时惯性预测、仅有朝向及失追。恢复后重新获取有效观测 | 假装解绑、强制两手重连、延长旧位置有效期 |
| 熄屏或唤醒崩溃 | 按时间对照最后的图层、纹理、帧引用、栅栏和释放线程，核实崩溃栈 | 用进程重启替代资源生命周期修复 |

## 8. 一次复现需要的最少记录

调试开启时，在内存保留有限长度的前后文。按启动、采集会话、地图、手别、物理传感器、帧号和请求号关联。记录原始与换算时刻、实际曝光、队列占用、融合状态、测量时刻、预测目标、提交和实际呈现。默认关闭详细日志与屏幕标记，故障摘要去掉地址、序列号和私有校准。原始图像与房间数据只在需要的本地测量中使用。
