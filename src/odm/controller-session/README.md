# V365 ODM 控制器诊断会话

这个 ELF 是原有 Lenovo QVR 跟踪会话诊断程序，不是对控制器驱动或整个 ODM 的验收。工程里的构建入口只编译和核验 ELF，不执行它，不安装服务，也不接触设备。原样保留源码与原来的 QVR 运行时调用。

在 Windows 工程根目录用 Python 3.10+ 运行：

    py -3 -I -B src/odm/controller-session/build_controller_session.py

结果在 out/odm/controller-session-local/。重复验证请使用 --run-name controller-session-local-2，现存输出不会被覆盖。通过标准是与 V365 ODM 内 /bin/vrx-controller-session 逐字节一致（593,008 B，SHA-256 426104b6f468468ed39c135400e58085a0506c7700309117a92abee47cf14cab）。

离线工具链位于两个工程本地目录：toolchain/local/controller-r27d 为已经登记的基础 Windows Android NDK r27d（27.3.13750724）；toolchain/local/odm-controller-session-r27d 只补该组件实际引用的标准 libc++ 头文件、libc++ 静态链接输入和 API32 liblog.so 系统链接桩，附原 NDK NOTICE。所用补充文件哈希固定在 ndk-overlay.lock.json。该目录仅供本地编译，不装入设备或发布包；没有用旧 ROM、旧 ELF 或原工作区源码当构建输入。

若仅获取源码而没有本地工具链，需准备官方 Windows Android NDK r27d，API 32/AArch64；厂商 QVR 动态库属目标设备运行时，不参与链接。源自安卓 NDK 的 NOTICE 随工具链保留，构建不改变其许可或授予再分发权限。