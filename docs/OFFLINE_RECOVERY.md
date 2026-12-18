# 当前 VRX 离线重建入口

```powershell
python -B -s tools/build_vrx_recovery.py --run-name recovery-new
```

每次使用新名称。结果汇总在 `out/recovery_runs/recovery-new/result.json`，各分支有独立的输出、日志和回执。此入口运行已接入的分支：原厂 A/B 保留输出、PRODUCT 候选及既有 ODM 组件、相机核心对象、手柄位姿编解码对象、空间桥接 ELF。

默认要求整套；即使各分支通过，在完整 ROM 未重建前也返回 **2**，没有刷机包。分支失败返回 **1**。只重跑已实现分支时可加 `--mode components --lanes camera controller space`；退出 0 只表示选中的分支通过，不代表可刷机。

手动回读和旧包只用于独立比较，不送入构建。此入口不接触实机，也不生成分区布局或修改设备数据。
