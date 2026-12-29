# B 槽构建与验收

## 当前判定规则

按[工程入口](../README.md)从锁定输入和源码构建。五张逻辑镜像和 `super.img` 分别核验。默认只导出相对 S1154 有变化的镜像，`-IncludeStock` 才包含 56 张配套分区。开发时可以只导出一张。

| 阶段 | 判定依据 |
| --- | --- |
| 成员和来源 | 当前源码、配方、编译器及原厂输入。相机与 IMU 链接依赖、手柄源码锁、网关签名独立核对。 |
| 分区 | 按当前配方确定容量。核验文件系统、树、共享块和产物回执。SYSTEM_EXT 直接核对原厂未修改路径、移除项、当前 60 个成员、GPIO 和 Guardian。 |
| 导出 | 使用相同的[开发验证器](../tools/verify_b_image_pair.py)。整包还验证元数据主副本、容量、对齐及嵌入内容。 |
| 重复构建 | 两次运行名须区分。`identical_images` 报告实测结果。重构前的镜像摘要不决定当前构建通过与否。 |
| 并发构建 | 统一入口按依赖图并发执行独立目标，默认最多 4 路，`-Jobs N` 可调整。每个镜像的输入锁、脚本摘要和收据不因并发而放宽。 |
| 功能 | [实机验收](FUNCTIONAL_ACCEPTANCE.md)由用户佩戴完成。离线检查不证明启动、AVB、OTA 或空间功能。 |

[历史回读](LOCAL_MANUAL_REFERENCE.md)只供指定的旧样本研究。仅显式传入 `--compare-readback` 时对照两份相应配方的构建与回读线性区间。回读不参与日常构建或开发验收。

## 当前运行控制

见[构建与分区](architecture/01-build.md)、[运行控制图](architecture/08-runtime.md)与[分项证据](architecture/07-review.md)。Windows 后端离线执行原厂 ARM64 编译器。头显后端单独显式选择，不能由普通离线验证触发。SYSTEM 默认写入 `open-dev` ADB 策略，收据记录 `adb_mode`、Open-dev 属性和 SELinux 增量；`secure` 是显式保留的固定公钥模式。
