# SYSTEM_B 构建与核验

```powershell
.\vrx.ps1 plan -Target system-b
.\vrx.ps1 build -Target system-b -RunName system-first
.\vrx.ps1 verify -Target system-b -RunName system-first
```

输出为 `out/system_b/source-<运行名>/system_b.img`。每次使用新的运行名。只查某一步时，把 `-Target` 换为下列目标。

| 目标 | 脚本 | 生成内容 |
| --- | --- | --- |
| `system-base` | [build_system_base.py](../recipes/images/system_base/build_system_base.py) | `out/system_base/source-<运行名>/system.base.img` |
| `system-services-jar` | [build_services_jar.py](../recipes/images/system_services_jar/build_services_jar.py) | 修改后的 `services.jar` |
| `system-art` | [build_system_art.py](../recipes/images/system_art/build_system_art.py) | 框架和系统服务使用的八份 ART 文件 |
| `system-b` | [build_system_b.py](../recipes/images/system_b/build_system_b.py) | 写入 JAR、SYSTEM 使用的五个编译结果，移除 `/system/etc/init/watchdogd.rc`，配置 Quest 带环手柄追踪，并按 `-AdbMode` 写入最终 ADB 模式（默认 `open-dev`） |

## ADB 模式

`system-b` 默认使用 `open-dev` 模式：

- `/system/build.prop`：`ro.build.type=userdebug`、`ro.debuggable=1`、`ro.secure=1`、`ro.adb.secure=0`、`service.adb.root=1`、`persist.sys.usb.config=adb`
- 移除固定 `/adb_keys`，任意 USB 主机均可连接，无需先授权主机公钥
- 向 `/system/etc/selinux/plat_sepolicy.cil` 写入 [open-dev adbd 规则](../src/system/adbd_open_dev.cil)，允许标准 `adbd → su` 调试切换，其余策略仍保持 enforcing
- 核对原厂 `com.android.adbd.apex` 中唯一的 `adbd` 服务已经使用 `--root_seclabel=u:r:su:s0`

`-AdbMode secure` 保留 Quest 原厂的 `user` 构建属性、`ro.adb.secure=1` 和固定的 `/adb_keys`，作为可选的受信任主机模式。两种模式都保持 USB ADB 默认开启，不默认开启网络 ADB。`open-dev` 仅供开源开发和测试，任何能接触设备 USB 的主机都可取得 Root。

## 带环手柄的光学追踪

[系统装配器](../recipes/images/system_b/build_system_b.py)在 Quest Pro v74 的 `/system/etc/trackingservice.cfg` 第一个配置段之前加入顶层 `nice_constellation = "jedi"`，其余配置原样保留。Quest 2 的原厂镜像用于核对字段语义，构建不读取该镜像。Quest 3 对应值是 `ruby`。Quest Pro 的原配 Touch Pro 手柄使用自追踪，原厂文件中没有这个选择项。

服务启动时根据配置决定是否创建光学追踪引擎。检查镜像中的配置、运行中的引擎、相机取帧和单手有效位姿是四个独立步骤，见[手柄追踪](architecture/03-controllers.md)。

<a id="base"></a>
## 原厂底板

Quest Pro 的 `quest_system.img` 提供 ext4 底板。Quest Vendor 和 VRX SYSTEM_EXT 用于核对 APEX 与库库存。Google VNDK 30 APEX 使用单独批准的原件。底板应为 1,291,124,736 字节，SHA-256 为 `ad596d8e1056a292d38934cef95167c3d3f0b514b1261703db9fbe4710924fb4`。

1. 复制 Quest 原厂 ext4 文件系统主体到固定几何 `315,216 × 4096` 字节，
   使用 `resize2fs` 扩容。
2. 在 `compatibility_matrix.device.xml` 中把 Quest 私有 Composer 3.0 改为
   optional，并新增标准 `android.hardware.graphics.composer/IComposer@2.3`
   的 `default` 声明。输出 SHA-256 为
   `1b84502b151dbc33121db0cd03158e593deabdf342aa6c3ed00cd3cbf78bd4cd`。
3. 在 `system/build.prop` 追加 `ro.apex.updatable=true`，把 USB 默认
   `none` 改为 `adb`。输出 SHA-256 为
   `8b1145b02f0b7dd2b5036193c1acce6fc41189eb220aeaecd106528c562a603b`。
4. 写入锁定的公开 ADB RSA 公钥（714 字节，SHA-256
   `8fc84871e744be02c1c5e1e970ce8b1eac7649623c5425c98e06485cd6a08677`）到
   `/adb_keys`，属主 `0:0`、权限 `0644`。
5. 把锁定 VNDK APEX 原样安装到
   `/system/apex/com.android.vndk.v30.apex`，元数据继承 Quest 原厂
   `com.android.vndk.current.apex`。

`resize2fs` 把五个备份超级块的 `s_wtime` 写为
`2026-11-16T14:09:54Z`，随后 `debugfs` 把主超级块和重写 inode 时间固定在
`14:09:54`/`14:09:55`。配方显式通过 `E2FSPROGS_FAKE_TIME=1794838194` 和
`set_current_time` 固定这些秒数，不依赖当前主机时间。

上述底板保持带固定公钥的锁定中间态，供下游 `system-b` 的确定性校验使用。默认 `system-b` 会在最后一步把它转换为 `open-dev` 并移除 `/adb_keys`；只有显式选择 `-AdbMode secure` 才保留该固定公钥路径。

单独核对 Composer 和 VNDK 可用 `system-overlay`。两文件 TAR 只用于组件比对，详见[镜像配方](../recipes/images/README.md)。

<a id="art"></a>
## ART 编译

默认选择 Windows 模拟执行。加 `-ArtBackend quest` 切换到 USB Quest Pro v74 的原生编译器，例如 `.\vrx.ps1 build -Image system.img -ArtBackend quest`。两条路径使用本轮生成的修改版 JAR 和同一套参数、依赖排序和文件摘要检查。头显模式要求设备上的编译器、ART 库、启动镜像与原厂锁匹配。临时目录已存在时停止，避免覆盖既有数据。实际后端记录在 ART 回执及构建结果中。

### Windows 离线流程

1. [JAR 配方](../recipes/images/system_services_jar/build_services_jar.py)从 Quest Pro v74 原厂 SYSTEM 生成修改版 JAR。锁定大小 16,897,337 字节，SHA-256 为 `ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5`。
2. [输入解析](../recipes/images/system_art/art_inputs.py)按整图摘要核验 Quest 的 SYSTEM 和 SYSTEM_EXT。在内存中展开 ART、runtime、i18n、statsd 原厂 APEX。单独验证 `dex2oat64`、`libart.so`、两份 boot image 和原始 JAR。由原厂 OAT 读取 boot classpath 与类加载顺序，按三个编译任务分别生成参数。
3. [ARM64 运行环境](../recipes/images/system_art/art_guest.py)用 Windows 上的 Unicorn 2.1.3 运行原厂链接器和编译器，提供编译所需的内存、线程和文件操作。客体内的 `/data/local/tmp` 只在内存生效。编译过程不连接设备，不读取手动回读或历史改版 ART 文件。
4. [VDEX 排序](../recipes/images/system_art/vdex_order.py)处理 `-j2` 双线程产生的额外类型名编号差异。仅使用本轮生成的 VDEX 和编译所用 JAR，按首次引用的 DEX 类编号排列额外类型名，重编码引用它们的依赖对。逐类解析前后依赖，要求类型名集合、依赖关系和区域长度保持一致。
5. [编译入口](../recipes/images/system_art/build_system_art.py)校验编译器退出结果、OAT 的命令行摘要、编译策略、启动镜像校验值和类加载上下文，核对所有文件的完整 SHA-256 后才输出文件和 `receipt.json`。两张镜像的写入器还会核对当次脚本、工具身份和成员清单。

`services.jar` 主 DEX 有两条布局规则。原厂表中未被引用的 `PlatformVpnProfile` 保留在从 0 数的第 17 项。原厂与 B 基础层的只读差分显示，首次引用类号为 1442 的 `ContextWrapper` 排在类号为 1435 的 `Format` 前。该顺序写入配方，类型名必须已由本轮编译器生成。构建时不读取回读文件。回执中的 `vdex_order` 分别记录编译器原始摘要、最终摘要、每个 DEX 从新编号到原编号的映射。

| 编译项 | 文件后缀 | 使用分区 |
| --- | --- | --- |
| services | art、odex、vdex | SYSTEM_B |
| ethernet-service | odex、vdex | SYSTEM_B |
| oculus-system-services | art、odex、vdex | [SYSTEM_EXT_B](SYSTEM_EXT_B_USAGE.md) |

两张系统镜像同轮构建时只编译一次 ART。即使 VDEX 与原件相同，也由编译器生成。编译耗时较长，可从终端查看进度。单独排查底板可运行以下测试。

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B -m unittest discover -s recipes/images/system_base
& $py -I -B -m unittest discover -s recipes/images/system_art
& $py -I -B -m unittest discover -s recipes/images/system_b
```

`tools/export_services_jar_reference.py` 是授权设备采样工具，离线构建不需要设备导出的 JAR。整图对比见[验收状态](B_SLOT_VERIFICATION_STATUS.md)。
