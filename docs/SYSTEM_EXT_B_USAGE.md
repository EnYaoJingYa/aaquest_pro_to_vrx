# SYSTEM_EXT_B 构建与核验

```powershell
.\vrx.ps1 plan -Target system-ext-b
.\vrx.ps1 build -Target system-ext-b -RunName ext-first
.\vrx.ps1 build -Target system-ext-b -RunName ext-second
.\vrx.ps1 verify -Target system-ext-b -RunName ext-first -SecondRunName ext-second
```

[统一入口](../tools/build_sources.py)自动安排源码、ART、相机和网关依赖。每轮产出 `out/system_ext_b/source-<运行名>/system_ext_b.img`。本流程使用锁定的 Quest Pro SYSTEM_EXT、VRX SYSTEM_EXT、原厂依赖和本机 persist。无需手工指定以前的输出。

<a id="members"></a>
## 装配成员

[装配器](../recipes/images/system_ext_b/build_system_ext_b.py)先用 `collect` 核对 60 个最终文件的路径、来源与摘要。59 个文件新增或内容改变。`oculus-system-services.vdex` 由编译器重建，内容与原厂一致，安装时间改变。

| 入口 | 文件数 | 来源 |
| --- | ---: | --- |
| [system-ext-native](../src/system_ext/native_services/build_system_ext_native.py) | 16 | 5 个 C++ 可执行文件、3 个 RC、从本机锁定的 persist 与 vendor 生成的 IMU profile、原厂充电程序适配、VRX 原厂的 3 个 CVP 库、2 个 QXR 依赖及 XRCB 应用 |
| [system-ext-tracking](../src/system_ext/tracking/build_system_ext_tracking.py) | 10 | Quest 原厂成员和汇编源码，覆盖追踪、内存服务、传感器变换、控制器发现、待机及开机显示 |
| [system-ext-config](../src/system_ext/config/build_system_ext_config.py) | 19 | 启动脚本、属性、硬件声明、SELinux 上下文与策略、映射摘要。网关声明使用已锁定本地证书的公钥信息 |
| [system-ext-xrcb](../src/system_ext/xrcb_overlay/build_xrcb_overlay.py) | 1 | 从 Quest 原厂 framework-res 读取可见包清单，增加 XRCB 后用 aapt2 编译并用原本机 Android 调试身份签名，签名后校验完整 APK 哈希 |
| [相机和 IMU](SYSTEM_EXT_B_CAMERA_USAGE.md) | 8 | 相机后端、服务、profile、启动声明、IMU 库、服务、启动声明和框架 VINTF |
| [手柄及 MR](../src/system_ext/README.md) | 2 | `controller-scaffold` 和 `mrengine` |
| [ART](SYSTEM_B_USAGE.md#art) | 3 | Oculus 系统服务的 ART、ODEX、VDEX |
| [pose-gateway](POSE_GATEWAY.md) | 1 | 从源码构建并签名的手柄网关 APK |

使用 `.\vrx.ps1 list -Search 相机` 或 `.\vrx.ps1 scripts -Search tracking` 查具体组件。`tools/verify_system_ext_members.py` 可单独比较两次成员构建，`tools/validate_system_ext_b_staging.py` 只检查暂存清单。两者都不能替代整图核验。

## 文件系统写入

1. [底板脚本](../recipes/images/system_ext_b/replay_system_ext_base.py)从原厂重建配置和 VNDK 声明，逐步核对文件系统。对 `mrsystemservice` 和 `libcmsservice-headset.so` 使用等长改写。移除 OSUpdater 时只去掉该文件对四个共享页的引用。
2. [布局锁](../recipes/images/system_ext_b/layout.lock.json)规定操作顺序及分配范围。使用锁定的 debugfs 先保留空闲块，再按计划释放给分配器。空闲页上仍有内容的十个成员也从源码和原厂输入重建。数据会被彻底覆盖的临时写入只复现分配顺序。
3. 装配结束前移除临时项并解除保留。超级块关闭时间和累计写入量由配方固定。核对所有成员、整图摘要和文件系统后保留输出。

<a id="acceptance"></a>
## 通过条件

- 两次构建各有 `source_file_count=60`、`prebuilt={}`，`pose_sha256` 与[网关目标](POSE_GATEWAY.md)一致，`pose_run` 对应不同的源码构建。每次重新核对源码锁及签名。
- 由 [verify_b_image_pair.py](../tools/verify_b_image_pair.py) 比对两份镜像与手动回读。目标范围从 `super.img` 的 1,846,542,336 字节处开始，长度为 1,357,778,944 字节。
- 全树、权限、链接、扩展属性、时间、共享块逻辑归属和分区尾部均需一致。两份 `e2fsck -fn` 均需退出 0。进度见[验收状态](B_SLOT_VERIFICATION_STATUS.md)。
