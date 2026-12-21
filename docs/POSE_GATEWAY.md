# VRX 手柄配对应用

`pose-gateway` 是配对应用的构建命令。为兼容已安装的设备，保留包名 `local.vrx.posegateway.v2` 和原有项目签名。安装位置为 `/system_ext/app/VrxControllerPairing/VrxControllerPairing.apk`。版本 34 的开机接收器是 `ControllerPairBootReceiver`。

[应用](../src/system_ext/pose_gateway/java/ControllerPairActivity.java)通过受限本机套接字读取无线状态并发送配对、取消及解绑请求。前台服务只管理通知。应用不读传感器，不请求联想手柄服务权限，不携带原生预测库。原生数据流见[手柄接口](architecture/03-controllers.md)。

```powershell
.\vrx.ps1 build -Target pose-gateway -RunName pair-a
```

[构建器](../src/system_ext/pose_gateway/build_pose_gateway.py)核对 Java、清单和工具锁，使用本地签名材料生成 APK。装配后必须检查 Android 实际登记的版本和接收器。系统分区的应用若复用旧路径与修改时间，包管理器可能继续加载旧清单。更新清单时同步更新配方中目录和 APK 的修改时间。
