# V365 历史校验工具

以下入口用于查证旧包、原厂分区与布局。当前五张 B 槽镜像按[项目首页](../../README.md)执行双次构建。V365、A 槽和 super 的检查不作为这五张镜像的替代基准。

| 范围 | 入口 |
| --- | --- |
| 旧产物及摘要 | [verify_images.py](verify_images.py) |
| 活动槽与独立范围清单 | [证据格式与示例](ACTIVE_SLOT.md) |
| 前置条件 | [v365_preflight.py](../../tools/v365_preflight.py) |
| 依赖声明 | [verify_build_metadata.py](verify_build_metadata.py) |
| 六个 LUN 的 GPT 头 | [check_vrx_gpt_ordinary_headers.py](check_vrx_gpt_ordinary_headers.py) |

## 旧产物核对

运行（在工程根目录，Python 3.10+，仅标准库）：

```powershell
python -B tests/v365/test_verify_images.py
python -B tests/v365/verify_images.py --images-dir out/images
```

默认读取工程 manifests/images-v365.json。五张镜像必须齐全：system、system_ext、product、vendor、odm。逐个流式计算 SHA-256 并核对长度；缺文件、读失败、长度/哈希不匹配或清单错误都返回非零。

返回 0 仅表示与历史 V365 参考字节相同，复制旧镜像也会得到这个结果，绝不证明从源码独立构建。报告始终区分：源码独立构建未证明、原厂底板未验证、原厂到 V365 安装未验证、super 布局未验证、当前设备未知、功能性能未验证、完整交付未证明。刷机成功或设备正常启动也不由本工具宣称。

单元测试的所有小型合成文件仅临时创建在 tests/v365 下，结束后清理。校验 CLI 不写任何镜像、不访问设备、不生成刷机命令。

真实产物缺失时必须失败，不能用合成测试通过代替真实构建完成。字节不一致也不能直接推断功能不等价，需后续文件级差异分析与实机验收。

## 构建前检查

仅检查前提、列缺项。不会运行任何配方、读取设备、编译、生成刷机指令或打包。以当前运行的 VRX 为目标，老 V365 包只用于识别不能加入构建输入的已知成品哈希。

    python -B tools/v365_preflight.py full
    python -B tools/v365_preflight.py components
    python -B tests/v365/test_v365_preflight.py

有独立真机采集的证据时，full 传 --device-label <本地脱敏标签> --slot _a 或 _b。缺项返回 1；若未来材料齐全，0 只表示 preflight_ready_only，不是编译、装机、发布或运行通过。

- out/reference/scope.json、out/reference/active-slot.json：按 ACTIVE_SLOT.md 的独立范围与现机只读测量契约。验证每项完整逻辑长度、SHA、身份、活动槽、super 逻辑布局。只测了某几个文件或只有 stock 元数据不通过。
- `offline_manual_readback` 另行汇总已经审核并固定哈希的手工备份收据：允许范围内的 GPT 与 super 元数据、独立测得的五张常规 B 基础层摘要、跨表 A 物理别名。这里不再打开原始备份。COW 只报告记录的分配，未观测覆盖/合并状态；这些证据不能转成真正完整的当前运行参考，也不能证明 A 槽载荷或全系统。
- manifests/full-build-recipes.json：schema=1、target=V365、recipes。仅为 independently declared reconstruct 分区逐项登记 {path, bytes, sha256, output_kind:"raw_logical_partition_image"}。路径为 recipes/images/<分区>/ 的本地配方，不能登记 PRODUCT 有限候选配方。配方内容核对但不执行。
- manifests/dependencies-v365.json：按下方的依赖声明扩展覆盖独立清单内每个 reconstruct 分区。每项 originals、sources、tools 齐全并固定，sources 包含同哈希的入口脚本；可选 support 用 pinned kind=offline_link_input 记录确知需要的离线链接输入。原厂和工具锁仍用 manifests/local-inputs.lock.json。在前置检查中只验证原厂输入和工具的声明、文件存在与大小，**不重读其内容**；独立编译前应再做完整的实际输入内容校验。
- components 只盘点已知有限候选、ELF、目标文件和附随凭据，保留其原始状态，不提升为完整镜像。ODM 的 head helper、clock provider 和 controller session 可分别列出；收据里的 byte_exact 是对应组件与历史目标摘要相同，不是 odm.img 已生成、也不是实机运行通过。不会复制成品、补造依赖或替代真机参考。

- Android sparse 的 `DONT_CARE` 块只描述展开后的占用范围，不携带该范围的原始字节。逻辑大小相同或 sparse 自身 CRC 一致，不能替代完整 raw 容器的字节摘要对比。参见 [AOSP sparse 格式](https://android.googlesource.com/platform/system/core/+/refs/heads/main/libsparse/sparse_format.h)。

合成测试仅在 tests/v365 内临时创建小型文件，清理后不留假证据。

## 依赖声明

第二道独立闸门，不替代原有的镜像字节校验。在工程根目录运行：

    python -B tests/v365/test_verify_build_metadata.py
    python -B tests/v365/verify_build_metadata.py --metadata out/build-metadata.json --images-dir out/images

生产闸门缺少经独立审核的依赖策略或任一产物时返回 1。不用历史版本补齐样本，不要从构建声明自动生成策略。

- 工程内 manifests/local-inputs.lock.json 使用现有 schema 1，target V365，items 记录原厂输入和离线工具的 path、kind、bytes、sha256。
- 由独立审核者维护的 manifests/dependencies-v365.json 使用 schema 1、target V365、source_files（path、bytes、sha256 列表）和 images。images 必须含五个分区；每个分区配置 originals、sources、tools 三个非空路径数组，精确列出该镜像需要的依赖。原厂输入和离线工具必须命中锁文件；源码必须命中 source_files。
- 构建输出的 build-metadata.json 使用 schema 1、target V365、images。每个镜像记录 inputs（path、bytes、sha256 列表）和 output（bytes、sha256）。
- 工具逐项比对声明、锁或源码固定值与真实文件。拒绝未声明齐全、未固定、跨目录、链接、错误类型、已知 V365 镜像哈希被用作输入。再核对声明所指的五个输出文件确实存在并与历史 V365 镜像字节一致。

这只证明「声明与独立策略、实际文件一致」，不证明构建过程诚实。伪造一份符合策略的声明加复制发布包，仍不能被这道闸门识破为伪造；报告不会标记源码重编成功。真正的重编验收须在只挂载被允许输入的隔离环境里，由独立方发起构建并确认产物，旧成品在生成环境外；另验 super 布局、安装和实机功能。

## GPT 头

在当前工程根目录运行：

```powershell
python -I -B tests/v365/check_vrx_gpt_ordinary_headers.py
```

脚本只检查已审计的 VRX 1154 原厂备份与手动回读中的 `gpt_main0.bin` 至 `gpt_main5.bin`、`gpt_backup0.bin` 至 `gpt_backup5.bin`。目录和文件名固定，不接受镜像参数，不写文件，不连接设备。旧审计记录只用于核对读取范围和已知几何，不是构建输入。

每份文件仅读 GPT 头的 `[0,16)`、`[20,56)`、`[72,88)`；这 68 字节包含签名、版本、头长度、主备 LBA、可用区与表的起点、条数及单项宽度。避开 GUID 和 CRC，也不读表条目或分区内容。脚本按原厂与回读比较主、备头的常规字段，同时分别检查各自的主备指针互指及表占用范围。输出只包含 LUN 编号和通过/失败，不输出字段原值。

上一次同范围验证：LUN 0–5 均通过，一共读取 24 份文件的 1,632 个白名单字节。这不能证明 GPT 原始字节、整张表、分区内容或之后的设备状态一致，也不代表刷机包已重建。
