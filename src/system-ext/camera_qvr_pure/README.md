# QVR 相机纯函数恢复

只恢复原始相机源码中三个函数，逐段来源和原始字节 SHA-256 见 source-lock.json：DecodeQvrCameraTiming、QvrCaptureMonotonic、SplitQvrCameraY8。时间由调用者传入，不读时钟设备。拆帧只看格式、尺寸和输入缓冲区；不读取光学校准、设备身份或持久配置。没有加入 QvrCamera 类方法或历史动态加载器。

先运行 tests/camera_core_link/run.py 取得部分链接核对结果，再在工程根目录执行：

    python -B src/system-ext/camera_qvr_pure/build_and_relink.py --base-run camera-link-r1 --run-id pure-qvr-new

该入口重编这三个函数，并与上一轮新编译的核心对象合并；复用的对象和链接库都按回执复核哈希。退出 2 代表严格链接仍存在预期缺口，由 out/camera_qvr_pure/<运行名>/verification.json 明确列出前后三个已补齐与剩余符号。它不是运行时验收，不生成完整相机服务或刷机包。
