# ThinkReality VRX → Quest Pro v74

本仓库收拢 Quest Pro v74 到 ThinkReality VRX 的系统适配源码、镜像配方、
锁定清单和验收工具。Git 只管理源码、配方、测试和必要锁；原厂输入放在
`inputs/blobs/`，所有编译输出固定写入被忽略的 `out/`。

统一源码构建入口：

```powershell
python -B tools/build_sources.py --list
python -B tools/build_sources.py --all `
  --run-name build-20261219-a1 `
  --sdk-root 'E:\Gao_Ji\Ni_Xiang\android-sdk'
```

`--all` 覆盖所有非私有源码 lane，包括 PRODUCT、VENDOR_B、ODM_B、
SYSTEM/ODM 组件配方、
ODM 时钟/手柄/头显 helper、控制器脚手架、IMU 库与服务、相机目录、相机
核心对象、系统文本资产、`libmrengine.so` 源码补丁链和空间桥。

涉及本机授权相机校准文件的两个 lane 不进入默认 `--all`；需要时显式传入
`--include-private-camera --private-camera-root <owner-only-directory>`。
这些校准文件不会写入 Git，也不会被统一入口打印。

- `manifests/baselines.json`：VRX 1154 原厂硬件基线和 Quest Pro v74 供体。
- `manifests/images-v365.json`：历史包五张镜像的校验值与来源类别，仅作对照。
- `src/`：按 SYSTEM、SYSTEM_EXT、ODM、控制器、IMU、相机和空间桥收拢的源码。
- `recipes/`：从锁定原厂输入生成镜像或组件的规则。
- `tests/`：合成测试、源码锁和离线验收工具。
- `docs/`：当前构建边界与验收记录。

镜像字节一致、两次独立构建一致和实机功能一致是不同验收层级。当前
`PRODUCT_B`、`VENDOR_B`、`ODM_B` 已有整图源码闭环，`SYSTEM_B` 与
`SYSTEM_EXT_B` 仍需补完整装配/离线编译边界；因此还没有完整可刷 B 槽镜像，
也没有实机功能全通过的结论。

厂商二进制只按授权放在 `inputs/blobs/`；不把密钥、设备专属数据、厂商
镜像、编译对象、日志或 `out/` 产物提交到这个 Git。
