# VENDOR 与原厂 super 的专项核验

当前整图构建入口见 [VENDOR_B 说明](../../docs/VENDOR_B_USAGE.md)。下面是三个不同范围的只读检查。历史差分反映当时的调查结果，最终状态以 [B 槽记录](../../docs/B_SLOT_VERIFICATION_STATUS.md)为准。

## 59 个硬件文件

本测试先读取原厂 `vendor_b.img` 的全部字节并校验大小和 SHA-256，再用只读 ext4 解析器校验固定清单中的 59 个普通硬件文件。文件覆盖 QVR、相机、传感器、显示、音频及蓝牙。不会挂载镜像、写入镜像、调用设备或刷机。

### 离线运行

使用 Python 3.10 或更新版本，以及本地可信的 ext4 1.3.1 Python 包和它的依赖（已有的 `tools/python-ext4` 目录可由参数指定）。脚本不会安装依赖或者访问网络。镜像须为已解包的 raw ext4 文件，不接受 sparse、super 或设备节点。

```powershell
.\toolchain\local\python310\python.exe -B tests/vendor/check_vendor_baseline.py <原厂vendor_b.img> --ext4-root <本地python-ext4目录>
```

可选 `--candidate <候选vendor.img>`。这只核对候选镜像中的同一组 59 个文件。整图、功能和实机核验单独进行。原厂整张校验始终执行，无法用这个选项跳过。

退出码：0 通过，1 校验不符，2 输入、清单或读取错误。stdout 输出 JSON。基线散列来自项目中现有的 VRX 1154 原厂提取件，不是制造商签名认证。

### 可选：两条原厂 QVR 客户端留用规则

在原厂镜像的既有 59 项核验通过后，添加 --check-original-qvr-clients，
同一次打开只额外核验 /lib/libqvrservice_client.qti.so 和
/lib64/libqvrservice_client.qti.so 的固定大小与 SHA-256。此选项不与
--candidate 合用，不扩大原有 59 项，不遍历其它库，不提取文件。
它证明这两项原厂构建输入的身份，不表示适配版 VENDOR 已重建，也不接触设备。

## 原厂分区布局

仅用于用户批准的 VRX 1154 原厂 raw `super.img`，参数传本地普通文件。脚本读两份 geometry 和每个 metadata index 的主备头及表；按 AOSP/liblp 格式核对散列、表界、分组容量、逻辑块对齐、同一份元数据内物理 extent 的边界和重叠。只读固定上限的元数据区域，不读任何分区载荷，不访问设备。仅支持和文件长度一致的单一 backing device，不处理 sparse 或压缩归档。

```powershell
.\toolchain\local\python310\python.exe -B tests/vendor/check_vendor_partition_scope.py <原厂raw-super.img>
.\toolchain\local\python310\python.exe -B -m unittest discover -s tests/vendor -p test_check_vendor_partition_scope.py
```

输出只代表原厂参考：`scope=stock_reference_super_metadata_only`。保留元数据中的原始索引、分组、名称和属性；不推定活动槽，不把 COW 视为正式配置，不生成目标布局。成功返回 0，格式、读取、容量或一致性不符返回 1。散列仅检查元数据完整性，不进行 OEM 签名或镜像验收。

格式参考：[AOSP liblp 格式](https://android.googlesource.com/platform/system/core/+/refs/heads/main/fs_mgr/liblp/include/liblp/metadata_format.h)、[读取逻辑](https://android.googlesource.com/platform/system/core/+/refs/heads/main/fs_mgr/liblp/reader.cpp)和[偏移计算](https://github.com/aosp-mirror/platform_system_core/blob/master/fs_mgr/liblp/utility.cpp)。

## 早期差分证据

运行 `python -B tests/vendor/audit_vendor_delta.py` 只读比较工程内 VRX 1154 原厂 vendor 与用户手动回读中已锁定的 `vendor_b` 基础层。不是读取当前设备，也不是构建镜像。脚本先验证两者完整 vendor 范围 SHA-256 和 super 布局表，再逐目录比较。

2026-12-18 实测：
- 两侧都是 3151 个目录项，零新增、零删除。
- 2636 个未排除的普通文件内容散列相同，没有发现该范围内的文件内容变化。
- UID、GID、mode、inode、类型、长度中的变化只有两项长度：`/etc/init/poweropt-service.rc` 为 500 → 662 字节，`/etc/selinux/vendor_file_contexts` 为 79485 → 79897 字节。
- 排除的校准/证书/身份/安全策略/电源和温控文件只列路径及基础元数据，不读取其内容。本次不证明这些文件未改，也不改它们。
- 未验证符号链接目标、扩展属性、时间戳、空闲块和完整镜像字节一致性。当前两个 vendor 整体散列本来就不同。

构建意义：不应把这 2636 个原厂普通文件误判为全部需要找回适配源码。它们可继续作为锁定原厂输入；镜像的差异和属性仍需要独立的构建规则。

历史源码线索仅作定位、未执行：
- `../build_vrx_meta_display.py` 的 `build_vendor` 保留两架构 DisplayConfig 库内容，调整对应标准 HAL 文件标签和声明；仍需审核全部继承链和实际扩展属性。
- `../build_vrx_poweropt_disabled.py` 描述的是缺少 `PowerFeatureConfig.xml` 时避免可选服务重试的候选变更。仅凭名称不能断言该服务等同温控保护；本轮没有重建或应用这个行为，不能宣称安全或功能已经验收。

回执：`vendor_recovery_delta_20261218.json`。完整同内容文件名可重新运行脚本获取；回执仅存数量以避免冗长清单。

合成测试：`python -B -m unittest discover -s tests/vendor -p test_audit_vendor_delta.py -v`，10 项通过。

未生成 vendor.img，不构成完整刷机包验收。
