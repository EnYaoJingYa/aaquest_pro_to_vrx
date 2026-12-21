# 04　从 Quest 面板到 VRX 屏幕

[系统总图](README.md)　·　[上一页 · 手柄](03-controllers.md)　·　[下一页 · Guardian](05-guardian.md)

系统在 VRX 上运行 Quest 原有的 XR 合成器。构建时读取面板几何，运行时读取真实刷新事件。两者决定的参数不同，单看应用 FPS 无法判断最终画面有没有重复。

[主屏方向配置](../../src/system_ext/config/display_rotation.py)在 SYSTEM_EXT 中将 Android 框架的 `config_supportAutoRotation` 设为关闭。侧倾头显时应由 XR 合成器依据头姿绘制，Android 主屏保持横向。该配置不修改应用自己的方向请求、IMU 坐标或用户设置。检查 `cmd overlay lookup android android:bool/config_supportAutoRotation` 的结果与 WindowManager 的 `mSupportAutoRotation`，单独记录用户方向锁，避免用手动锁屏代替配置验收。

```mermaid
flowchart TB
    subgraph build["构建 · 固定参数"]
        dt["S1154 · dtbo_a 与 dtbo_b"]:::vrx
        extract["提取并交叉核对面板配置"]:::bridge
        prod["product · 视口 4560 / 垂直切片 1"]:::file
        dt --> extract
    end
    subgraph frame["运行 · 每次提交"]
        scene["Quest 应用与大厅图层"]:::quest
        head["Quest 预测头姿"]:::quest
        comp["VrDriver · 时间扭曲与合成"]:::quest
        time["odm · 时序与自适应调度"]:::patch
        win["VRX 主表面 · EGL 背缓冲"]:::patch
        swap["交换缓冲与提交栅栏"]:::quest
        panel["SDE · 4560 × 2280 面板"]:::vrx
        scene --> comp
        head --> comp
        time -->|调度合成起点| comp
        comp --> win --> swap --> panel
        panel -->|vsync_event| time
    end
    prod -.-> comp
    extract -.-> time
    classDef quest fill:#E3EDFF,stroke:#3464AD,color:#122F61
    classDef bridge fill:#D6F5ED,stroke:#087C72,color:#064D48,stroke-width:2px
    classDef vrx fill:#FFF0D8,stroke:#B56921,color:#67360D
    classDef patch fill:#F1E8FF,stroke:#8455BA,color:#492373
    classDef file fill:#F0F4F8,stroke:#78899E,color:#24364E
```

## 运行库中的三个交接点

| 位置 | 当前工程行为 | 不能由此推断 |
| --- | --- | --- |
| 设备识别与时序 | [面板提取](../../src/odm/display/extract_panel_config.py)核对两份 DTBO。[调度代码](../../src/odm/xr_apex/vrx_compositor_timing.S)检查 `Lenovo / kona / VRX`、尺寸、刷新率和事件间隔。原接口提供有效时序时沿用原值。 | XML 和 DTBO 无法证明背光的实际点亮时刻。 |
| 自适应调度 | 用内屏 `/sys/class/drm/sde-crtc-0/vsync_event` 检查事件新鲜度。条件成立时启用原有调度路径。唤醒时频率未稳定或事件不可信时保留基础合成。 | `VRX timing ACK on` 只表示调度条件成立。 |
| 缓冲模式与交换 | [适配入口](../../src/odm/xr_apex/vrx_compositor_timing.py)对 VRX 主屏使用背缓冲，保留驱动默认交换间隔、原生交换和栅栏。 | 栅栏完成不能证明面板已经显示该帧。 |

[XR APEX 配方](../../recipes/images/odm_apex/build_xr_apex.py)处理 XR 运行时，[ODM 装配](../../recipes/images/odm_b/build_odm_b.py)写入 `/odm/apex/com.meta.xr.apex`。设备上的实际检查位置为 `/apex/com.meta.xr/priv-app/VrDriver/lib/arm64/libvrruntimeservice.so`。产品属性由[PRODUCT 配方](../../recipes/images/product_b/build_product_b.py)提供，显示接口标签由[VENDOR 配方](../../recipes/images/vendor_b/build_vendor_b.py)处理。

## 重影排查

1. 区分中央横线、局部撕裂与整幅运动重影。对照同一时间段的佩戴反馈和显示记录。
2. 同步检查头姿时间是否推进，再核对 `VrApi` 的 `FPS`、`Tear`、`Stale` 和最长连续旧帧。计数器的单位与物理面板扫描不同。
3. 对照取缓冲、GPU 完成、交换和显示节奏。同步日志正常仍可能存在旧帧。VRX 主表面通过 v74 的 0x4ad064 选取目标。若背缓冲等待结束时原目标已过且落后不足一周期，在图层选择与预测之前推进至下一次内屏刷新。原厂超时保护和 GPU 栅栏保留。缺少可用内屏时钟时沿用原调度。
4. BLAST 在 `eglSwapBuffers` 里可以先创建 GPU 栅栏再调用 `queueBuffer`。分析器按线程、上下文和序号匹配，合并嵌套调用。`signaled_before_queue` 计数代表提交前已完成的栅栏，对应有符号的负偏移。结合 `queue_spacing_ms` 识别长短帧交替。

[显示回归测试](../../recipes/images/odm_apex/test_compositor_timing.py)　·　[图形时序分析](../../tools/audit_timewarp.py)　·　[ODM 说明](../ODM_B_USAGE.md)

同次启动、同一采集窗口的 trace 可加入 `--epoch-log device.log --tracking tracking.jsonl`。仅将完整落在两个头姿时间推进观测点之间的帧纳入对照，并列出附近的 SDE 事件。缺少设备时钟或跨休眠、重启、倒退和采样缺口的区间不参与。取缓冲时间只能作为可观测的工作起点，精确预测时刻与物理扫描仍未知。
