# VENDOR 原厂与当前回读的恢复范围

运行 `python -B tests/vendor/vendor_recovery_delta.py` 只读比较工程内 VRX 1154 原厂 vendor 与用户手动回读中已锁定的 `vendor_b` 基础层。不是读取当前设备，也不是构建镜像。脚本先验证两者完整 vendor 范围 SHA-256 和 super 布局表，再逐目录比较。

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

合成测试：`python -B -m unittest discover -s tests/vendor -p test_vendor_recovery_delta.py -v`，10 项通过。

未生成 vendor.img，不构成完整刷机包验收。