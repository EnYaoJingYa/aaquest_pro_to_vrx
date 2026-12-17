# V365 离线构建前置检查

仅检查前提、列缺项。不会运行任何配方、读取设备、编译、生成刷机指令或打包。以当前运行的 VRX 为目标，老 V365 包只用于识别不能加入构建输入的已知成品哈希。

    python -B tools/v365_preflight.py full
    python -B tools/v365_preflight.py components
    python -B tests/v365/test_v365_preflight.py

有独立真机采集的证据时，full 传 --device-label <本地脱敏标签> --slot _a 或 _b。缺项返回 1；若未来材料齐全，0 只表示 preflight_ready_only，不是编译、装机、发布或运行通过。

- out/reference/scope.json、out/reference/active-slot.json：按 ACTIVE_SLOT.md 的独立范围与现机只读测量契约。验证每项完整逻辑长度、SHA、身份、活动槽、super 逻辑布局。只测了某几个文件或只有 stock 元数据不通过。
- manifests/full-build-recipes.json：schema=1、target=V365、recipes。仅为 independently declared reconstruct 分区逐项登记 {path, bytes, sha256, output_kind:"raw_logical_partition_image"}。路径为 recipes/images/<分区>/ 的本地配方，不能登记 PRODUCT 有限候选配方。配方内容核对但不执行。
- manifests/dependencies-v365.json：按 DEPENDENCIES.md 扩展覆盖独立清单内每个 reconstruct 分区。每项 originals、sources、tools 齐全并固定，sources 包含同哈希的入口脚本；可选 support 用 pinned kind=offline_link_input 记录确知需要的离线链接输入。原厂和工具锁仍用 manifests/local-inputs.lock.json。在前置检查中只验证原厂输入和工具的声明、文件存在与大小，**不重读其内容**；独立编译前应再做完整的实际输入内容校验。
- components 只盘点已知有限候选、ELF、目标文件和附随凭据，保留其原始状态，不提升为完整镜像。不会复制成品、补造依赖或替代真机参考。

合成测试仅在 tests/v365 内临时创建小型文件，清理后不留假证据。
