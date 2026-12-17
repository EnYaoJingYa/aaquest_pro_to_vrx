# V365 ODM 时钟查询服务

这个 HIDL 服务读取驱动提供的频率表，核对支持的模式后返回原版 Quest 的对应值，不修改时钟或温控。以下命令只离线编译 ELF，不启动目标程序、不安装服务、不改镜像。

Windows 下在工程根目录运行（Python 3.10+）：

    py -3 -I -B src/odm/clocks/build_clocks.py

输出在 out/odm/clocks-local/。重跑可指定 --run-name clocks-local-2，不覆盖原产物。验收通过须与 V365 ODM 内的原 ELF 逐字节一致。

构建用工程内固定输入：
- inputs/blobs/quest_pro_v74：从 quest_vendor.img 读取原版时钟表，从 quest_odm.img 和 quest_system.img 提取原版 HIDL ABI 库与 liblog.so，均只读。
- toolchain/local/controller-vndk30-link：固定的 Android 12L GSI VNDK30 链接库，原始 APEX SHA-256 cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a。
- toolchain/local/controller-r27d 和 controller-aosp-headers-2df3781.tar.gz：Windows NDK r27d 与固定 AOSP 头文件，目标 AArch64 Android API 32。
- toolchain/local/ext4：使用 debugfs 只读提取原厂文件。

脚本校验参与构建的源码、工具和库。无需旧版产物、旧工作目录或网络。此模块通过不代表整个 ODM 或真机验证通过。