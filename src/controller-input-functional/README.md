# 手柄输入合成验收

把历史 V365 源码闭包的四个只含纯逻辑头文件原样恢复到此目录；另使用工程 `src/controller-pose-core/` 下既有的码流解码器。历史四个文件与 `src/system-ext/controller-source-lock.json` 登记哈希一致，不在构建时访问历史目录。试验不读取任何固件、回读、真实手柄、地址或校准。

在工程目录运行，第二次换新的 `--run-name`：

```powershell
python -I -B src/controller-input-functional/run_input_checks.py --sdk-root 'E:\Gao_Ji\Ni_Xiang\android-sdk' --run-name current-1
```

使用本机已登记的 Windows C++ 工具和工程内 NDK r27d；每次写入空的 `out/controller-input-functional/<run-name>` 并输出 `verification.json`。主机运行 46 项断言，Android 仅对同一测试代码交叉编译，不执行。

覆盖真实的原有实现：网关字节包解码与输入映射、原 Nordic `EncodeButtons`、`NordicCursor` 缓冲顺序。用两套合成状态验证左 X/Y、右 A/B、触摸和摇杆、扳机与握把、轴值边界、拒绝无效包后状态不变、迟到释放、丢线/重连、绕回、断开后的旧记录不重放。测试自行按手别路由；没有运行 V365 网关进程，不验证服务通信、实际 6DoF、按钮是否被 Quest 应用消费、触感或故障恢复。主机错误码别名只用于建测试。
