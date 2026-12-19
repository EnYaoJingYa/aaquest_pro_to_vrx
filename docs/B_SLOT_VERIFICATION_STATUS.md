# B 槽验收状态

**五张 B 槽镜像通过双份离线验收。** 两轮各自从原厂输入和源码执行全部 22 步，每轮共 3,947,589,632 字节。五组镜像互比及 10 张镜像分别对 2026 年 12 月 18 日手动回读的 B 基础层逐字节比较，差异均为 0。全树和共享块归属一致，10 次 `e2fsck -fn` 均退出 0。

每轮均离线生成 8 份 ART 文件。双线程编译器的 VDEX 原始编号可能不同，[配方](SYSTEM_B_USAGE.md#art)固定编号顺序并核对逐类依赖。两轮共 6 份 VDEX 反向映射后，摘要均与各自编译器原始输出一致。SYSTEM_EXT 每轮核对 60 个装配成员，包含本轮从源码编译并签名的 [PoseGateway](POSE_GATEWAY.md)，`prebuilt={}`。

验收范围限于五个线性基础层。未合并 COW，未生成整机刷写包，未连接或刷写头显。[实机功能](FUNCTIONAL_ACCEPTANCE.md)仍待验证。

| 分区 | 目标字节数 | 路径数 | 共享块组 | 已完成范围 |
| --- | ---: | ---: | ---: | --- |
| [SYSTEM_B](SYSTEM_B_USAGE.md) | 1,291,124,736 | 2,930 | 9,878 | 双份整图核对 |
| [SYSTEM_EXT_B](SYSTEM_EXT_B_USAGE.md) | 1,357,778,944 | 1,258 | 1,708 | 双份整图核对 |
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
