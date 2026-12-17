# V365 只读产物校验

运行（在工程根目录，Python 3.10+，仅标准库）：

```powershell
python -B tests/v365/test_verify_images.py
python -B tests/v365/verify_images.py --images-dir out/images
```

默认读取工程 manifests/images-v365.json。五张镜像必须齐全：system、system_ext、product、vendor、odm。逐个流式计算 SHA-256 并核对长度；缺文件、读失败、长度/哈希不匹配或清单错误都返回非零。

返回 0 仅表示与历史 V365 参考字节相同，复制旧镜像也会得到这个结果，绝不证明从源码独立构建。报告始终区分：源码独立构建未证明、原厂底板未验证、原厂到 V365 安装未验证、super 布局未验证、当前设备未知、功能性能未验证、完整交付未证明。刷机成功或设备正常启动也不由本工具宣称。

单元测试的所有小型合成文件仅临时创建在 tests/v365 下，结束后清理。校验 CLI 不写任何镜像、不访问设备、不生成刷机命令。

真实产物缺失时必须失败，不能用合成测试通过代替真实构建完成。字节不一致也不能直接推断功能不等价，需后续文件级差异分析与实机验收。
