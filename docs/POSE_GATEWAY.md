# 手柄位姿网关 PoseGateway

[构建脚本](../src/system_ext/pose_gateway/build_pose_gateway.py)从 Java 和 C++ 源码生成签名 APK。`system-ext-b` 会自动执行此步骤。下面的命令只验证网关组件。

```powershell
.\vrx.ps1 build -Target pose-gateway -RunName gateway-a
.\vrx.ps1 build -Target pose-gateway -RunName gateway-b
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B src/system_ext/pose_gateway/test_build_pose_gateway.py --pair gateway-a gateway-b
```

输出为 `out/source_build/<运行名>/pose-gateway/pose-gateway.apk`。镜像安装路径为 `/app/VrxPoseGatewayV7/PoseGateway.apk`。核对当次构建记录里的 APK 摘要、镜像成员及设备加载路径，源码改动后不沿用历史 APK 的长度或摘要。

## 联想手柄管理

从“VRX 手柄”入口选择左手或右手。也可以点击手柄服务的通知。Quest 管理服务发起扫描时，网关请求显示配对提示。联想 S1154 按左右槽位绑定，没有提供未配对手柄的地址列表。因此扫描本身不会启动绑定，也不会生成虚构地址。

- **新配对**　先在面板选择一只未配对手柄。左手按住 X 和三横菜单键，右手按住 B 和方形键，直到振动两次。按键组合见[联想配对说明](https://support.lenovo.com/us/en/solutions/HT515275)。服务每 500 毫秒核对绑定状态，最多等待 120 秒。可取消当前配对。
- **唤醒**　已配对时，长按左手三横键或右手方形键约 2 秒开机。若已连接且仍在等待定位，把灯环移到头显前方。面板的“位姿已提交”只代表最近 250 毫秒内有位姿提交，需在大厅另验跟随和定位精度。
- **解绑**　面板按手区分并要求再次确认。Quest 管理服务通过地址发出解绑命令时，只接受匹配已绑定且在线手柄的地址。命令受理后，仍以联想服务的绑定状态为准。

[配对服务](../src/system_ext/controller/gateway_native/sources/vrx_controller_pairing.cpp)与位姿通道分离。[面板](../src/system_ext/pose_gateway/java/ControllerPairActivity.java)不接受外部传入的操作参数。初始引导使用独立的资源覆盖包，未替换 Quest 程序内嵌视频或三维动画。系统是否在每个入口使用了新资源、通知能否调出面板、单手唤醒与解绑是否生效，都需要真机确认。

## 输入与检查

- [源码锁](../src/system_ext/pose_gateway/sources.lock.json)核对 10 个 Java 源、4 个 C++ 源、头文件与清单。通道与计数器复用 `src/controller_channel_core/`，空间桥和头部处理复用 `src/system/`，OpenXR 头取自 `src/odm/qvr_pose_probe/include/openxr/`。
- [工具链锁](../src/system_ext/pose_gateway/toolchain.lock.json)核对工具和传递头文件。编译使用 JDK 17、Java 8 目标、D8 min API 30、NDK API 32、ARM64 C++20。
- aapt2 链接清单，构建脚本固定 ZIP 顺序和时间，使用本机凭据签名并核对证书、DEX、两个 ARM64 库以及完整 APK。凭据不进入 Git。
- [整图核验](SYSTEM_EXT_B_USAGE.md#acceptance)要求两次独立源码构建，分别提供当次的网关输出。实机的配对、位姿、按键、震动和重连见[功能检查表](FUNCTIONAL_ACCEPTANCE.md)。
