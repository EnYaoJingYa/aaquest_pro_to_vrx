# SYSTEM_EXT_B 构建与核验

```powershell
.\vrx.ps1 plan -Target system-ext-b
.\vrx.ps1 build -Target system-ext-b -RunName ext-first
.\vrx.ps1 verify -Target system-ext-b -RunName ext-first
```

[统一入口](../tools/build_sources.py)自动安排源码、ART、相机和配对面板依赖。每轮产出 `out/system_ext_b/source-<运行名>/system_ext_b.img`。本流程使用锁定的 Quest Pro SYSTEM_EXT、VRX SYSTEM_EXT、原厂依赖和本机 persist。无需手工指定以前的输出。

服务和配对面板允许随源码变化。装配时按当次构建记录核对可执行文件、依赖、镜像内的内容和权限，取消对旧服务大小及摘要的要求。原厂输入、补丁指令位置和来源记录仍需核验。

### 关机充电

关机插电时由 `vr_bootanim.rc` 声明 `/system_ext/bin/vrx-charger`。[原生组件配方](../src/system_ext/native_services/build_system_ext_native.py)沿用 S1154 的左右分屏和零旋转，保留左右眼顺序。每眼按 2280 × 2280 像素和本机 `xr_device_config.json` 里的 `meshOffsetLeft`、`meshOffsetRight` 计算偏移。只影响充电程序。关机插电后应看到正常可读的百分比、端子朝右且指示点在下的电池。需分别核对左右眼，再确认双眼是否重合。开机后的服务配置无法证明关机模式实际启动了哪个程序。

<a id="members"></a>
## 装配成员

[装配器](../recipes/images/system_ext_b/build_system_ext_b.py)先用 `collect` 核对 60 个成员，再独立装配和检查 [VRX 机身键位表](../src/system_ext/config/gpio-keys.kl)、[手柄模型](../src/system_ext/config/controller_models.py)、[手柄提示](../src/system_ext/config/controller_prompts.py)和[主屏方向](../src/system_ext/config/display_rotation.py)。以下统计仅涵盖前 60 项，其中 59 个文件新增或内容改变。`oculus-system-services.vdex` 由编译器重建，内容与原厂一致，安装时间改变。

| 入口 | 文件数 | 来源 |
| --- | ---: | --- |
| [system-ext-native](../src/system_ext/native_services/build_system_ext_native.py) | 16 | 5 个 C++ 可执行文件、3 个 RC、从本机锁定的 persist 与 vendor 生成的 IMU profile、原厂充电程序适配、VRX 原厂的 3 个 CVP 库、2 个 QXR 依赖及 XRCB 应用 |
| [system-ext-tracking](../src/system_ext/tracking/build_system_ext_tracking.py) | 10 | Quest 原厂成员和汇编源码，覆盖追踪、内存服务、传感器变换、控制器发现、待机及开机显示 |
| [system-ext-config](../src/system_ext/config/build_system_ext_config.py) | 19 | 启动脚本、属性、硬件声明、SELinux 上下文与策略、映射摘要。配对面板声明使用已锁定本地证书的公钥信息 |
| [system-ext-xrcb](../src/system_ext/xrcb_overlay/build_xrcb_overlay.py) | 1 | 从 Quest 原厂 framework-res 读取可见包清单，增加 XRCB 后用 aapt2 编译并用原本机 Android 调试身份签名，签名后校验完整 APK 哈希 |
| [相机和 IMU](SYSTEM_EXT_B_CAMERA_USAGE.md) | 8 | 相机后端、服务、profile、启动声明、IMU 库、服务、启动声明和框架 VINTF |
| [手柄及 MR](../src/system_ext/README.md) | 2 | `controller-registered` 和 `mrengine` |
| [ART](SYSTEM_B_USAGE.md#art) | 3 | Oculus 系统服务的 ART、ODEX、VDEX |
| [pose-gateway](POSE_GATEWAY.md) | 1 | 从源码构建并签名的手柄配对面板 APK |

使用 `.\vrx.ps1 list -Search 相机` 或 `.\vrx.ps1 scripts -Search tracking` 查具体组件。`tools/verify_system_ext_members.py` 可单独比较两次成员构建，`tools/validate_system_ext_b_staging.py --run-name <构建名>` 调用同一装配清单和来源校验，不写入镜像。两者都不能替代整图核验。

## 文件系统写入

1. [装配入口](../recipes/images/system_ext_b/build_system_ext_b.py)复制和校验原厂 Quest Pro SYSTEM_EXT，在副本上等长改写 `mrsystemservice` 和 `libcmsservice-headset.so`。移除 OSUpdater 前只解除其对四个共享页的引用。
2. [最终清单](../recipes/images/system_ext_b/layout.lock.json)规定原厂移除项、当前目录、权限和标签。先删除原厂替换项，再按父目录优先写入。控制器、IMU 库及服务、相机后端与配对面板按当前源码回执核对。IMU 服务链接库还要和独立编出的库吻合。增量装配可分别指定 `--controller-run`、`--imu-run`、`--config-run`。日常统一入口使用同一轮标识。
3. 单独检查 GPIO 映射、Guardian 原件与共享块。对照源码核验成员、剩余空间和 `e2fsck -fn`，导出前再校验整图及标签。旧成品和设备回读不参与装配。

<a id="acceptance"></a>
## 机身透视键与原厂边界

`gpio-keys.kl` 将 VRX 机身扫描码 249 映射到 `TV_INPUT`。Guardian 直接加载 Quest Pro 的原厂 APK 和内部原生库。原厂机型判断可能拒绝实体键，请分开检查机身键和面板透视入口。地面、房间边界和画线由原厂管理，见[边界与透视](architecture/05-guardian.md)。

## 手柄服务与运行核对

[控制器服务](../src/system_ext/controller/gateway_state/source/vrx_controller_state_stream.cpp)将 VRX 无线状态、按键、手柄惯性和灯珠标定交给 Quest。[配对 APK](POSE_GATEWAY.md)管理首次开机和系统内的配对、替换、解绑及重连界面；它也由 CMS 扫描请求自动打开。手柄绑定与在线状态按原厂 S1154 流程分开：绑定/解绑每 500 ms 轮询、最长 120 秒，已绑定但休眠的手柄按任意键重连。非秘密身份缓存保存在 `/mnt/vendor/persist/misc/vrx_controller_identities.bin`，用于双清后首次启动仍能枚举 Nordic 已绑定的手柄；旧 `/data/misc/vrx_controller/identities.bin` 仅用于一次迁移。

手柄光学请求与头显定位使用不同的曝光槽，详见[手柄数据流](architecture/03-controllers.md)。

装配器保留 JEDI 手柄外形和 VRX 灯环几何。检查位置时，分别确认原生追踪服务注册、惯性采样、短曝光帧和新鲜位姿。手柄在桌上不动时，相机遮挡与头显平移需要分开测量。

```powershell
.\vrx.ps1 build -Target controller-registered -RunName radio-a
.\vrx.ps1 build -Target pose-gateway -RunName pair-a
.\vrx.ps1 test
.\vrx.ps1 verify -Target system-ext-b -RunName ext-first
```

单项构建只验证该组件。整图通过后仍须在设备端检查系统实际登记的应用版本、接收器、原生服务和双手位姿。
