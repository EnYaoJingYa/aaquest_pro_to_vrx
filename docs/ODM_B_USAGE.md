# ODM_B 构建与核验

```powershell
.\vrx.ps1 plan -Target odm-b
.\vrx.ps1 build -Target odm-b -RunName odm-first
.\vrx.ps1 build -Target odm-b -RunName odm-second
.\vrx.ps1 verify -Target odm-b -RunName odm-first -SecondRunName odm-second
```

[装配器](../recipes/images/odm_b/build_odm_b.py)在 `out/odm_b/source-<运行名>/odm.img` 生成整图。单独检查目标可用 `.\vrx.ps1 list -Search odm`。

## 成员来源

| 镜像成员 | 来源 | SHA-256 |
| --- | --- | --- |
| `/bin/hw/vrx-clocks-hal` | `src/odm/clocks` | `49094ba2…7f710` |
| `/bin/vrx-qvr-pose-probe` | `src/odm/qvr-pose-probe` + 工厂 `persist` | `0d8099f3…18c70` |
| `/bin/vrx-ssc-imu-temperature` | `src/odm/ssc-imu-temperature` | `0c8fc80d…14592` |
| `/bin/vrx-controller-session` | `src/odm/controller-session` | `426104b6…14cab` |
| `/bin/vrx-controller-head-helper` | `src/odm/build_controller_head_helper.py` | `576efbfc…a745` |
| `/apex/com.meta.xr.apex` | `recipes/images/odm_apex` + `src/odm/xr_apex` | `afb5d246…53fb9` |
| `odm_sepolicy.cil` / 三个 contexts | `src/odm/policy` 与配方内逐阶段规则 | 最终 `6ff81fec…0e70b` 等 |
| Composer / DSP 用户态库 | 锁定 Quest 原厂 ODM/VENDOR 成员 | 配方逐项锁哈希 |

校准头由 `vrx_persist.img` 的 `/slam/xr_device_config.json` 和 `/slam/device_calibration.xml` 生成。编译还会核对 Google VNDK 30 APEX、公共头文件与本机运行时签名身份。私有资料不进入 Git。

<a id="xr-apex"></a>
## XR APEX 与 ext4 布局

- [APEX 脚本](../recipes/images/odm_apex/build_xr_apex.py)使用 Quest 原厂 ODM、Vendor、SYSTEM 和[工程源码](../src/odm/xr_apex/)。`odm-xr-apex` 可独立执行。装配需要五种稀疏布局和最终 optics APEX。
- 从 VRX ODM 重建 64 MiB 底板，按配方扩展至 80 MiB。固定 UUID、哈希种子和时间。按顺序写入 HAL、QVR、Composer、DSP、传感器、手柄辅助服务、策略和配置。
- 对最终被覆盖的文件，仅重现长度与零块分布，完成分配后替换或清除。最终 APEX 的 SELinux 类型为 `vendor_apex_file`，SSC 启动声明为 `vendor_file`。最终树、空闲区、超级块记账和文件系统均须符合[整图目标](B_SLOT_VERIFICATION_STATUS.md)。

## 排查

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B -m unittest discover -s recipes/images/odm_apex
& $py -I -B -m unittest discover -s recipes/images/odm_b
& $py -I -B tools/verify_odm_b_readback.py --candidate out/odm_b/source-odm-first/odm.img
```

最后一条命令只检查单张镜像的 B 基础层。双份核对使用本页的 `verify`。
