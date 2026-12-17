# 原厂 Super 布局验收

仅用于用户批准的 VRX 1154 原厂 raw `super.img`，参数传本地普通文件。脚本读两份 geometry 和每个 metadata index 的主备头及表；按 AOSP/liblp 格式核对散列、表界、分组容量、逻辑块对齐、同一份元数据内物理 extent 的边界和重叠。只读固定上限的元数据区域，不读任何分区载荷，不访问设备。仅支持和文件长度一致的单一 backing device，不处理 sparse 或压缩归档。

```powershell
python -B tests/vendor/partition_scope.py <原厂raw-super.img>
python -B -m unittest discover -s tests/vendor -p test_partition_scope.py
```

输出只代表原厂参考：`scope=stock_reference_super_metadata_only`。保留元数据中的原始索引、分组、名称和属性；不推定活动槽，不把 COW 视为正式配置，不生成 V365 布局。成功返回 0，格式、读取、容量或一致性不符返回 1。散列仅检查元数据完整性，不进行 OEM 签名或镜像验收。

格式参考：[AOSP liblp 格式](https://android.googlesource.com/platform/system/core/+/refs/heads/main/fs_mgr/liblp/include/liblp/metadata_format.h)、[读取逻辑](https://android.googlesource.com/platform/system/core/+/refs/heads/main/fs_mgr/liblp/reader.cpp)和[偏移计算](https://github.com/aosp-mirror/platform_system_core/blob/master/fs_mgr/liblp/utility.cpp)。
