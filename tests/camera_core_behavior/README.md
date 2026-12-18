# 相机核心合成行为回归

在 Windows 上从工程根目录运行（使用当前电脑已有的本地 SDK，不安装依赖）：

    python -B tests/camera_core_behavior/run.py --sdk-root "E:\Gao_Ji\Ni_Xiang\android-sdk" --run-id camera-behavior-new

编译的是工程中经过哈希核对的原相机队列 C++ 和 YUV、时间戳、帧槽接口。独立的测试夹具模拟 FMQ 和 EventFlag，不调用 Android 服务、硬件或回读镜像。每次使用新名称，结果在 out/camera_core_behavior/<运行名>/verification.json。

11 个用例覆盖帧结构、持有/归还、停启保留、回压、错误/重复回执、通知失败时继续持有、失败回调、解锁回调、九种 YUV 输入输出组合、拒绝部分写入、时间与帧槽边界。YUV 算法测试串行和并行两种实现，也检查输入及输出填充区域不被意外修改。

此结果是 Windows x64 上运行的合成行为证据，不是 Android FMQ/Binder ABI、硬件同步、真实双目透视、镜像构建或刷机验收。测试只读恢复源码，未读取任何校准、设备身份或固件数据。
