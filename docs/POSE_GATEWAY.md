# VRX 手柄配对应用

`pose-gateway` 是配对应用的构建命令。为兼容已安装的设备，保留包名 `local.vrx.posegateway.v2` 和原有项目签名。安装位置为 `/system_ext/app/VrxControllerPairing/VrxControllerPairing.apk`。版本 35 的开机接收器是 `ControllerPairBootReceiver`。

[应用](../src/system_ext/pose_gateway/java/ControllerPairActivity.java)通过受限本机套接字读取无线状态并发送配对、取消及解绑请求。前台服务在 `BOOT_COMPLETED` 后保持监听；Quest CMS 在首次开机引导或进入系统后的“配对/扫描”请求到达时，直接打开 VRX 专用配对界面并保留通知入口。应用不读传感器、不请求联想手柄服务权限、不携带原生预测库。原生数据流见[手柄接口](architecture/03-controllers.md)。

## 配对与重连流程

- **首次进入系统**：Quest 首次设置进入手柄步骤时会调用 CMS 扫描。管理接口不伪造 Quest 广告，而是打开 VRX 配对界面；已经由 Nordic 绑定的手柄显示为“已配对 · 未连接”，按任意键或摇杆即可重连；未绑定手柄显示“开始配对”，按对应手的组合键直到振动。
- **进入系统之后**：从应用列表、常驻通知或系统配对入口打开同一界面，按左手/右手分别管理。已绑定手仍可选择“添加新手柄”，确认后按原厂语义替换同手旧手柄；支持单侧解除配对、取消正在进行的配对以及同时解绑两只手柄。
- **已配对重连**：双清后适配层从 `/mnt/vendor/persist/misc/vrx_controller_identities.bin` 恢复非秘密身份缓存，CMS 启动即可知道两只已绑定手柄的地址；休眠控制器按任意键/摇杆唤醒后直接重连，不会把同一地址当成新广告或 unknown controller。
- **界面提示**：使用 VRX 手柄图和按手别说明，不使用 Quest Touch 的手柄图或按键提示。新手柄固件提示按住左手 `X + 菜单` / 右手 `B + 方形`；旧固件补充“取下电池、按住按键、装入电池直到振动两次”。状态包括“未配对”“配对中”“配对失败/中断”“已配对 · 未连接”“无线已连接”“正在解绑”。

```powershell
.\vrx.ps1 build -Target pose-gateway -RunName pair-a
```

[构建器](../src/system_ext/pose_gateway/build_pose_gateway.py)核对 Java、清单和工具锁，使用本地签名材料生成 APK。装配后必须检查 Android 实际登记的版本和接收器。系统分区的应用若复用旧路径与修改时间，包管理器可能继续加载旧清单。更新清单时同步更新配方中目录和 APK 的修改时间。
