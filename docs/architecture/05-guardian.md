# 05　实体透视键、地面与空间边界

[系统总图](README.md)　·　[追踪供给](02-tracking.md)　·　[手柄输入](03-controllers.md)　·　[显示交付](04-display.md)

[系统装配器](../../recipes/images/system_ext_b/build_system_ext_b.py)保留 Quest Pro v74 的 Guardian.apk、内置库和原厂资源。系统不额外提供同名原生库或边界资源覆盖包。PRODUCT 保留原厂边界设置。软硬件接口各自承担以下职责。

```mermaid
flowchart TB
    gpio["VRX 扫描码 249"] --> layout["gpio-keys.kl · TV_INPUT"]
    layout --> decision{"原厂机型和当前状态允许切换？"}
    decision -->|允许| mr["MR 相机与合成器"]
    decision -->|拒绝| denied["记录按键拒绝原因"]
    panel["Quest 快捷面板"] -->|请求透视| mr
    head["Quest 头部位置和地图"] --> guardian["Quest Pro 原厂 Guardian"]
    pad["Quest 手柄位姿、射线和扳机"] --> guardian
    guardian --> floor["原厂测地和地面确认"]
    guardian --> stationary["原地边界 · 圆形预览"]
    guardian --> draw["房间尺度 · 手绘范围"]
```

## 验收依据

- [机身键位表](../../src/system_ext/config/gpio-keys.kl)只映射硬件事件。v74 的实体键路径有机型判断。将按键送达、系统许可、图像持续提交和透视实际显示分开记录。
- 确认手动地面、默认高度和旧地图复用的具体来源。原地模式的圆形预览与手绘房间轮廓分别验收。房间定位成功不代表地面高度正确。
- 用[会话分析](../../tools/audit_tracking_sessions.py)核对设置步骤、扳机、有效手柄位姿、失追和空间锚点。保留原厂关于续画、闭合、重置和取消的行为。实机空间对齐通过前，不依靠虚拟边界走动。
