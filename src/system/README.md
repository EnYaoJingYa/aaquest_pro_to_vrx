# 空间桥主机检查

这里实现空间和控制器坐标变换、QVR 头部快照与数据发布。调用方提供校准。合成测试只使用主机侧测试数据。

```powershell
pwsh -NoProfile -File ./src/system/run_space_bridge_synthetic_test.ps1 -SdkRoot '<主机工具目录>'
```

主机目录需要 Clang 19.1.5、MSVC 14.44.35207 和 Windows SDK 10.0.22621.0。编译 Android 组件使用 `.\vrx.ps1 build -Target space-bridge-local -RunName bridge-check`。实机跟踪与手柄交互见[功能检查表](../../docs/FUNCTIONAL_ACCEPTANCE.md)。
