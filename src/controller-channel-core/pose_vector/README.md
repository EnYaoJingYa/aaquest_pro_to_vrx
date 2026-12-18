# 姿态输入向量解码与本地变换（仅离线测试）

本目录自包含已核对的 v32 Java 纯值类型原文，不需要工程外的历史源码或产物。随项目保留的 LenovoControllerPrediction.pure.java.inc 只包含 20-float 输入解码、值对象和局部向量/四元数运算。测试外壳只接收合成输入，既不读取本机校准值，也不包含原 Android、IPC、JNI 或设备连接代码，不得用于产品构建。

来源是历史 LenovoControllerPrediction.java 第 89–173 行（从 1 开始）。完整原件历史 SHA-256：ecc4e34ac9de8b37646b86db823400670218a329ae9663b11abfed6f8bba912a。随工程片段 SHA-256：21832029275565028b5bc04febacd4e2eb518109ff7c3f12859ac65df0e9f2d4。入口校验片段，并保持原源行号，以比对 class 的行号表；不打开历史原件。

从本目录或在工程根目录指定脚本路径运行：

    python -B verify_pose_vector.py --jdk-bin <JDK17的bin目录>

入口运行两次干净 JVM 编译，每次有 14 项合成断言，并检查 4 个嵌套 class 均与固定历史 SHA-256 一致。历史产物只留下固定哈希，不参与构建。没有发布、APK、设备或镜像验收。
