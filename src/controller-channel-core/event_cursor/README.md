# 手柄事件游标：隔离测试

这个配方固定旧版 v32 的 `LenovoControllerInput.java` 源码摘要，只从该文件取纯内存的 Control、Event、Cursor。原文件中的 Android 共享内存和服务调用不复制、不编译。临时外壳是不可实例化的测试替身，不能放入交付产品。

在工程根目录执行：

    python -B src/controller-channel-core/event_cursor/verify_event_cursor.py --jdk-bin <JDK17的bin目录>

两次独立编译；每次运行 13 项合成检查。只比对保留下来的嵌套 class，不把外壳和历史运行时组件混同。输出是测试私有临时目录，没有 DEX、APK 或刷机文件，不访问头显。
