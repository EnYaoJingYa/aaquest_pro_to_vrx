# VENDOR_B 离线重建配方

此目录从锁定的联想 ThinkReality VRX 1154 原厂 `vrx_vendor_b.img` 重建
2026-12-18 手动回读中的 `VENDOR_B` 基础层。Quest Pro v74 原厂
`quest_vendor.img` 只用于校验来源标签和上下文规则，不是镜像底板，也不会被
复制进候选镜像。

## 已实现的源码规则链

1. 从 SHA-256 已锁定的 VRX 1154 原厂 `vrx_vendor_b.img` 建立全新候选副本。
2. 复现 `probe_usb_vrx_cvp_nordic_labels` 规则：只调整四个 CVP 库和
   KineticsXR Nordic 服务的 SELinux 标签，重写
   `/etc/selinux/vendor_file_contexts`。历史构建秒数为
   `2026-11-17T21:15:17Z`，阶段镜像 SHA-256 必须等于
   `97a8ef83f24327f68046e5c20cdf1da55b2682a8c94b43507e72e77732ad959a`。
3. 复现 `probe_usb_vrx_displayconfig_labels` 规则：只调整两个架构的
   `libdisplayconfig.qti.so` 标签并追加一条上下文。历史构建秒数为
   `2026-11-18T02:46:35Z`，阶段镜像 SHA-256 必须等于
   `5e2f759f71b0c190ff7ff264bad5f15ab0d2833eeb6e5643244ce74eac439f45`。
4. 复现 `probe_usb_vrx_displayconfig_closure` 规则：只调整两个架构的
   `vendor.display.config@2.0.so` 标签并追加依赖闭包规则。历史构建秒数为
   `2026-11-18T02:55:01Z`，阶段镜像 SHA-256 必须等于
   `06f096517288d408e2e6c46f2e978710727c1a9c4247e5707616d09c418405a6`。
5. 复现 `offline_vrx_poweropt_disabled_v208` 规则：只给原厂
   `/etc/init/poweropt-service.rc` 增加注释和 `disabled`，写入时间来自历史
   最终阶段的 `2026-11-19T17:15:25Z`。最终镜像 SHA-256 必须等于
   `03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb`。
6. 所有阶段均由锁定原厂镜像顺序生成；不读取历史父镜像，不拷贝 V365 成品，
   不把现机回读作为构建输入。

## 输出与验收层次

- 默认输出：`out/vendor_b/<run>/vendor.candidate.img`
- 候选大小：`874,868,736` 字节
- 候选 SHA-256：`03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb`
- 全树元数据/内容差分只允许 11 条已登记路径变化：9 个二进制仅改变
  `security.selinux` 扩展属性，2 个文本文件改变内容；二进制字节保持不变。
- 每个阶段与最终镜像都运行 `e2fsck -fn`。
- 这只证明 `VENDOR_B` 基础镜像字节一致，不代表 COW 合并态、A/B/super、
  五分区整包、启动或实机功能通过。

## 运行

在工程根目录执行：

```powershell
python -I -B recipes/images/vendor_b/build_vendor_b.py `
  --source inputs/blobs/vrx_1154/vrx_vendor_b.img `
  --donor inputs/blobs/quest_pro_v74/quest_vendor.img `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --output out/vendor_b/exact-b-a1
```

可选 `--reference <已提取的 2026-12-18 VENDOR_B 基础层>` 只会在生成完成后做
整字节比较，不参与任何写入或内容读取。历史父镜像与旧成品不作为构建输入。

单元测试：

```powershell
python -I -B -m unittest discover -s recipes/images/vendor_b -p "test_*.py" -v
```
