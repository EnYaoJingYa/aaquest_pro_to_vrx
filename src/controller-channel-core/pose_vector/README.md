# 姿态输入向量解码与本地变换（仅离线测试）

本配方按 v32 历史摘要校验工程旁的 `LenovoControllerPrediction.java`，仅截取 20-float 输入解码、值对象和局部向量/四元数运算。临时外壳只接收合成输入，既不读取本机校准值，也不包含原 Android、JNI 或设备连接代码，不得用于产品构建。

从工程根目录运行：

    python -B src/controller-channel-core/pose_vector/verify_pose_vector.py --jdk-bin <JDK17的bin目录>

入口运行两次干净 JVM 编译，每次有 14 项合成断言，并检查 4 个嵌套 class 均与固定历史 SHA-256 一致。历史产物只留下固定哈希，不参与构建。没有发布、APK、设备或镜像验收。
