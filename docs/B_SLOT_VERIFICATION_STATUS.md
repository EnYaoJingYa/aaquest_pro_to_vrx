# B 槽验收状态

**当前待验收的是 SYSTEM_EXT_B 的源码整图。** [PoseGateway](POSE_GATEWAY.md) 已从源码两次编译并核对，60 个装配成员已核对。采用源码 APK 的两次完整装配与整图复验尚未完成。此前以现成 APK 得到的整图结果不计入当前流程。

| 分区 | 目标字节数 | 路径数 | 共享块组 | 已完成范围 |
| --- | ---: | ---: | ---: | --- |
| [SYSTEM_B](SYSTEM_B_USAGE.md) | 1,291,124,736 | 2,930 | 9,878 | 双份整图核对 |
| [SYSTEM_EXT_B](SYSTEM_EXT_B_USAGE.md) | 1,357,778,944 | 1,258 | 1,708 | 成员核对，整图待验 |
| [PRODUCT_B](PRODUCT_B_USAGE.md) | 339,931,136 | 206 | 33 | 双份整图核对 |
| [VENDOR_B](VENDOR_B_USAGE.md) | 874,868,736 | 3,152 | 2,930 | 双份整图核对 |
| [ODM_B](ODM_B_USAGE.md) | 83,886,080 | 67 | 0 | 双份整图核对 |

## 判定规则

1. 按[工程首页](../README.md)从锁定输入和源码在两个新目录独立构建。改动配方或工具后，以新生成的结果验收。无法仅凭旧输出判断修改后的代码已通过。
2. [验证器](../tools/verify_b_image_pair.py)检查来源、运行名和产物。对比两次输出，再各自逐字节对比[手动回读](LOCAL_MANUAL_REFERENCE.md)的 B 槽线性范围，包含文件系统尾部和空闲区。不得使用回读作构建输入。
3. 核对全树、权限、扩展属性和共享块归属，要求 `e2fsck -fn` 退出 0。单项通过只覆盖该项。离线通过后的头显功能见[实机验收](FUNCTIONAL_ACCEPTANCE.md)。

## 目标整图摘要

| 分区 | 12 月 18 日 B 基础层 SHA-256 |
| --- | --- |
| SYSTEM_B | `375c8a9351ea6107a2d8fbbb6a0ebafd88853fd99ea6cdd191d994acc5b94884` |
| SYSTEM_EXT_B | `ab1fcbb19d96de4d52d656e2183a2771a9d9e29e47c61896bf0d7c41d96241f4` |
| PRODUCT_B | `6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d` |
| VENDOR_B | `03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb` |
| ODM_B | `eeebc0c84703662648f1e67e7ac2425f333fd6e42d08563193d597f798422fb5` |
