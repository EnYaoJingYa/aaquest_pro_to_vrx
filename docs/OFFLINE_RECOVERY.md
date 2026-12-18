# 当前 VRX 离线重建入口

```powershell
python -B -s tools/build_vrx_recovery.py --run-name recovery-new
```

每次使用新名称。结果汇总在 `out/recovery_runs/recovery-new/result.json`，各分支有独立的输出、日志和回执。此入口运行已接入的分支：原厂 A/B 保留输出、PRODUCT 候选及既有 ODM 组件、相机核心对象、手柄位姿编解码对象、空间桥接 ELF。

默认要求整套；即使各分支通过，在完整 ROM 未重建前也返回 **2**，没有刷机包。分支失败返回 **1**。只重跑已实现分支时可加 `--mode components --lanes camera controller space`；退出 0 只表示选中的分支通过，不代表可刷机。

手动回读和旧包只用于独立比较，不送入构建。此入口不接触实机，也不生成分区布局或修改设备数据。

## 整套镜像的单独校验

完成系统镜像构建后才运行 `python -B tests/v365/verify_full_offline_candidate.py --candidate <out 下的新输出目录名称>`。候选目录必须提供 `images/super.img` 和各直接分区镜像。比较只读取独立回读证据和候选，从不提供构建输入；`--physical-stage` 只核对原厂保留输出，不能通过整套验收。构建未完成或 A 槽没有独立字节依据时，验收保持失败。

额外接入的离线部件包括 VENDOR 原厂底板、三个 SYSTEM_EXT 界面 APK、手柄网关核心和相机局部链接。VENDOR 原厂底板不等于现机 VENDOR；相机返回逐项结果，不把部分链接成功报成完整后端。PRODUCT 的测试容器不采用可刷写格式，也不能代替 super。
