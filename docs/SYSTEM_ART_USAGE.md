# V149 的离线 ART 编译

## 11 月 19 日的做法

根据 [Windows 记录和组装回执](SERVICES_JAR_REFERENCE.md)，V149 在 Windows 修改 `services.jar`，在头显上运行 ARM64 `dex2oat64`。V152 使用 V2 的底板，按分区安装 JAR 和对应的 8 个文件。V161 另行删除 `watchdogd.rc`。历史 OAT 头中的 `dex2oat-cmdline` 记录了三次编译的实际参数。原来临时目录的路径也写入了 OAT，路径变化会改变结果。

## 当前工程的做法

1. [JAR 配方](../recipes/images/system_services_jar/build_services_jar.py)从 Quest Pro v74 原厂 SYSTEM 生成修改版 JAR。锁定大小 16,897,337 字节，SHA-256 为 `ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5`。
2. [输入解析](../recipes/images/system_art/art_inputs.py)按整图摘要核验 Quest 的 SYSTEM 和 SYSTEM_EXT。在内存中展开 ART、runtime、i18n、statsd 原厂 APEX。单独验证 `dex2oat64`、`libart.so`、两份 boot image 和原始 JAR。由原厂 OAT 读取 boot classpath 与类加载顺序，按 V149 的三个命令生成参数。
3. [ARM64 运行环境](../recipes/images/system_art/art_guest.py)用 Windows 上的 Unicorn 2.1.3 运行原厂链接器和编译器，提供编译所需的内存、线程和文件操作。客体内的 `/data/local/tmp` 只在内存生效。编译过程不连接设备，不读取手动回读或历史改版 ART 文件。
4. [编译入口](../recipes/images/system_art/build_art.py)校验编译器退出结果、OAT 的命令行摘要、编译策略、启动镜像校验值和类加载上下文，核对所有文件的完整 SHA-256 后才输出文件和 `receipt.json`。两张镜像的写入器还会核对当次脚本、工具身份和成员清单。

| 编译项 | 文件后缀 | 安装分区 | 本轮两组独立输出目录名 |
| --- | --- | --- | --- |
| services | art、odex、vdex | SYSTEM_B | `services-a3`、`services-b2` |
| ethernet-service | odex、vdex | SYSTEM_B | `ethernet-a2`、`ethernet-b2` |
| oculus-system-services | art、odex、vdex | SYSTEM_EXT_B | `oculus-a2`、`oculus-b2` |

Ethernet 和 Oculus 的 VDEX 与原厂文件内容一致，安装时间发生变化。两者仍然由编译器实际生成。六份运行回执均通过来源和命令检查，8 个文件分别在两个独立目录逐字节对上。`services` 两次编译耗时 2,696 和 2,705 秒。各分区整图的独立检查见[验收记录](B_SLOT_VERIFICATION_STATUS.md)。

## 复跑

[统一入口](../README.md)选择 `system-b` 和 `system-ext-b` 时只编译一次这三组文件。若只需要 JAR 和全部 ART 文件，可在项目根目录使用一个新运行名。

```powershell
$sdk = (Resolve-Path .\toolchain\local\android-sdk).Path
python -I -B tools/build_sources.py --lanes system-art --run-name art-new-01 --sdk-root $sdk
```

JAR 位于 `out/system_services_jar/source-art-new-01/`，ART 回执位于 `out/system_art/source-art-new-01/receipt.json`。若需要单项诊断，可用下列直接入口，选取当次源码生成的 JAR 和全新的输出目录。省略 `--component` 会生成全部 8 个文件。

```powershell
python -I -B -u recipes/images/system_art/build_art.py --component services --jar out/system_services_jar/source-art-new-01/services.jar --output out/system_art/services-new-01
```

直接入口每分钟打印一次客体线程和输出大小。编译主体期间 VDEX 可能长时间为 0 字节。只以命令正常退出和完整回执判断成功。镜像安装和验收分别见 [SYSTEM_B](SYSTEM_B_USAGE.md) 及 [SYSTEM_EXT_B](SYSTEM_EXT_B_USAGE.md)。
