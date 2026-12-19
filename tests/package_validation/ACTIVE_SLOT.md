# 以现机活动槽为准的离线核对

此工具只读此前独立采集的证据和本地候选文件；不连设备、不采集数据、不改构建输出。

    python -B tests/package_validation/test_verify_active_slot.py
    python -B tests/package_validation/verify_active_slot.py --reference out/reference/active-slot.json --inventory out/reference/scope.json --candidate-layout out/build/super-layout.json --artifacts-dir out/images --preserved-dir out/known-preserved --device-label vrx-local-1 --slot _b

标签与槽必须另行确认，示例不代表真机状态。任何应核对项的证据缺失、标签或槽不一致、字节和布局不匹配都返回 1。

## 独立范围清单 inventory

由验收方独立确定，不从构建输出或待比对的证据反推。顶层 schema=1、scope=full_system_partitions、partitions、excluded。partitions 以不带槽后缀的已确认非敏感分区名为键。每项必须有：

- role：reconstruct 从 --artifacts-dir 取结果；byte_preserve 从 --preserved-dir 取另行固定的保留输入，始终作完整逻辑字节比对。相等不代表刷机脚本不会写它。
- slot_mode：active 加 _a 或 _b；shared 使用原名。
- storage：super_logical 或 direct。五个核心动态分区是最低覆盖要求，不是上限。其他已确认系统分区须登记其真实角色和存储方式。

excluded 至少列 persist、userdata、metadata，并列齐本机其他身份、校准或用户数据分区，不采集也不比较它们。工具只防已知名称，非敏感范围必须在采集前独立确认。super 通过逻辑布局描述比较，不作为身份之外的绕行采集对象。

## 证据 schema 1

- 顶层 schema=1、evidence_type=independent_read_only_active_slot_measurements、identity_before、identity_after、partitions、super_layout。
- 两个 identity 记录都是 {device_label, slot}：同一个稳定本地脱敏标签，不写序列号、账户、网络地址或密钥；slot 是 _a 或 _b。
- partitions 的键必须与独立清单完全一致。每条有 label（如 system_b、或共享分区名）、logical_size_bytes；可选 backing_allocated_bytes 仅供说明，不参与字节判定。
- 每个分区都必须有对应 scope 的测量：
  - raw_logical：{bytes, sha256}，bytes 等于完整逻辑分区长度。对比 <分区>.img，不加、不去尾部填充；物理 extents 的总长度不是逻辑长度。
  - raw_payload_prefix：{bytes, sha256}，从逻辑偏移零测量恰好 bytes 字节。用 --scope raw_payload_prefix，传同一长度的 <分区>.img。未测尾部不参与且不假定全零；不代替整分区验收。
  - filesystem：{format: canonical_fs_tree_v1, bytes, sha256} 是双方用同一规范导出的 <分区>.fs.json 字节摘要。用 --scope filesystem。两边导出工具、格式/版本、排序和编码必须一致；清单应覆盖路径、文件类型、内容、权限/属主、链接、xattrs/SELinux 等。工具只核对清单，不提取镜像，也不证明采集覆盖或原始字节相同。

## super 逻辑布局

现机证据内 super_layout 与候选单独 JSON 必须采用同一规范：scope=active_slot_logical_geometry、slot、block_bytes、metadata_slots、backing_devices_bytes（设备名→大小）、groups_max_bytes（组名→容量，0 表示未设组上限）、logical_partitions（活动逻辑标签→{group, bytes}）。大小须按逻辑块对齐；实测逻辑分区长度须与布局一致。两边整个规范描述逐值相同才过。此描述没有物理 extent 偏移、slot 快照状态或真实安装条件，不证明完整 super 元数据重建成功。

摘要证据必须独立可信，不接受用旧 ROM 成品或候选冒充。文件本身不能证明新鲜度或采集来源。还须另外验证可独立重编、刷机包的写入/保留边界、实机启动和功能性能。旧历史核对工具的结果不是现机验收。
