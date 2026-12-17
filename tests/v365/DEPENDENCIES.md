# V365 编译依赖声明校验

第二道独立闸门，不替代原有的镜像字节校验。在工程根目录运行：

    python -B tests/v365/test_verify_build_metadata.py
    python -B tests/v365/verify_build_metadata.py --metadata out/build-metadata.json --images-dir out/images

生产闸门缺少经独立审核的依赖策略或任一产物时返回 1。不用历史版本补齐样本，不要从构建声明自动生成策略。

- 工程内 manifests/local-inputs.lock.json 使用现有 schema 1，target V365，items 记录原厂输入和离线工具的 path、kind、bytes、sha256。
- 由独立审核者维护的 manifests/dependencies-v365.json 使用 schema 1、target V365、source_files（path、bytes、sha256 列表）和 images。images 必须含五个分区；每个分区配置 originals、sources、tools 三个非空路径数组，精确列出该镜像需要的依赖。原厂输入和离线工具必须命中锁文件；源码必须命中 source_files。
- 构建输出的 build-metadata.json 使用 schema 1、target V365、images。每个镜像记录 inputs（path、bytes、sha256 列表）和 output（bytes、sha256）。
- 工具逐项比对声明、锁或源码固定值与真实文件。拒绝未声明齐全、未固定、跨目录、链接、错误类型、已知 V365 镜像哈希被用作输入。再核对声明所指的五个输出文件确实存在并与历史 V365 镜像字节一致。

这只证明「声明与独立策略、实际文件一致」，不证明构建过程诚实。伪造一份符合策略的声明加复制发布包，仍不能被这道闸门识破为伪造；报告不会标记源码重编成功。真正的重编验收须在只挂载被允许输入的隔离环境里，由独立方发起构建并确认产物，旧成品在生成环境外；另验 super 布局、安装和实机功能。
