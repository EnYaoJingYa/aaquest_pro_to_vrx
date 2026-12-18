# 手柄姿态计数（离线恢复）

从工程根目录执行：

    python -B src/controller-channel-core/pose_tally/verify_pose_tally.py --jdk-bin <JDK17的bin目录>

仅编译原始 `ControllerPoseTally.java`，读取由合成测试构造的标量输入，检验新鲜度、重复、时间倒退、重置和失败处理。两次干净编译各运行 12 项，并比较产物与历史编译记录的 SHA-256。测试替身不是运行时桥接，不应打包。此步骤不读取旧 APK 或回读镜像，也不接触头显；不是整包验收。
