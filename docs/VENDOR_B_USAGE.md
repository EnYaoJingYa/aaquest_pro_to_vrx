# VENDOR_B 构建与核验

```powershell
.\vrx.ps1 plan -Target vendor-b
.\vrx.ps1 build -Target vendor-b -RunName vendor-first
.\vrx.ps1 build -Target vendor-b -RunName vendor-second
.\vrx.ps1 verify -Target vendor-b -RunName vendor-first -SecondRunName vendor-second
```

[构建脚本](../recipes/images/vendor_b/build_vendor_b.py)以 VRX 原厂 `vrx_vendor_b.img` 为底板，核对 Quest `quest_vendor.img` 提供的依赖。顺序处理 CVP 和 Nordic、DisplayConfig 标签、DisplayConfig 依赖与可选 poweropt 服务。每一步检查整图摘要。正式输出是 `out/vendor_b/source-<运行名>/vendor.candidate.img`。

## 整树允许的变化

从原厂 VRX 1154 到最终 VENDOR_B，只允许 11 条路径变化。

- 9 个二进制文件只改变 `security.selinux` 扩展属性，文件内容字节保持不变。
  四个 CVP 库、Nordic 服务、两架构 `libdisplayconfig.qti.so`、两架构
  `vendor.display.config@2.0.so`。
- `/etc/selinux/vendor_file_contexts` 和 `/etc/init/poweropt-service.rc`
  只改变内容与大小，UID/GID/mode/xattr 保持原厂值。
- 没有新增或删除路径，尾部字节不变，镜像长度不变。

## 排查

```powershell
.\vrx.ps1 list -Search vendor
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B -m unittest discover -s recipes/images/vendor_b
& $py -I -B -m unittest discover -s tests/vendor
```

`vendor-multimedia` 和 `vendor-volume-tables` 可单独核对原厂资源。另见 [59 项硬件文件对比](../tests/vendor/README.md)和[整图验收](B_SLOT_VERIFICATION_STATUS.md)。
