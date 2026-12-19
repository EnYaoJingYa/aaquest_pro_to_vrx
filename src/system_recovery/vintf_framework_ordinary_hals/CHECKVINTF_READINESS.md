# 标准 VINTF 校验：先核材料，不代替校验

这个入口是普通候选专用的**材料检查**。它只读指定目录内的 `bundle.json`、经单独批准的 Linux 来源 JSON 和登记文件的 stat 元数据，不打开清单、内核配置、APEX 元数据、检查器二进制或回读正文，不执行、模拟或跳过 `checkvintf`。退出码 0 只表示登记材料存在，**不是兼容**；退出码 2 表示缺项、错版、越界路径或声明大小不符。所有状态都写 `vintf_compatible: null`。登记摘要除了明确获准的 Linux 来源 JSON 之外都是 PIN 声明，须在真正校验前由获准来源核对。

## 麻烦集中到同一套候选

手动准备独立目录 `out/vintf-framework-ordinary/<bundle-id>/checkvintf-inputs/`，不改生产目录，不用回读或旧镜像补项。根里放 `bundle.json`；同批五个分区树放在指定目录下，不需要生成镜像。单个分区在其他 Android 工作流里未必都有主清单；这里为本次交付明确要求五份有记录的主清单，缺的不能塞空文件。

`bundle.json` 根字段：

- `schema: "ordinary-checkvintf-bundle-v1"`、`scope: "same_candidate_ordinary_framework_and_device"`、`candidate_id: "<bundle-id>"`。
- `partitions` 只含 `system`、`system_ext`、`product`、`vendor`、`odm`。每项写 `manifest` 文件描述（如 `system/etc/vintf/manifest.xml`）和 `fragments` 描述数组，片段位于对应 `etc/vintf/manifest/`。确认此分区实际无片段才能写空数组。SYSTEM_EXT 主清单目前只接受已审的 530 字节普通候选声明摘要。
- `matrices.framework`、`matrices.device` 各至少一个文件描述，来自同批 framework（system / system_ext / product）及 device（vendor / odm）目录。不要把任一部分的来源清单或组件回执当成完整矩阵。
- `properties` 的三个键是 `ro.product.first_api_level`、`ro.boot.product.hardware.sku`、`ro.boot.product.vendor.sku`。每个值是含 `value`、`source_receipt_sha256`、`candidate_id` 的对象。实际有来源证明为空的 SKU 可以用空字符串，不得猜；首发 API 等级用整数。
- `kernel` 含 `version`、`config`（`metadata/kernel.config` 的文件描述）、`source_receipt_sha256` 与 `candidate_id`。
- `apex` 含 `active_selection`（`apex/apex-info-list.xml` 的文件描述）、`fragments`（明确登记该激活集合的 VINTF XML 片段，位于 `apex/<包>/etc/vintf/`）、`source_receipt_sha256` 与 `candidate_id`。这里的空数组不替代真实激活清单。
- `checker.host` 必须区分 `windows-x86_64` 和 `linux-x86_64`。Windows 模式登记 `build_id` 和 `binary`，二进制固定在工程 `toolchain/vintf/checkvintf.exe`，只查看文件状态，不能据此证明能运行。Linux 模式登记 `build_id` 和 `provenance`，后者是本 bundle 的 `metadata/checkvintf-linux-provenance.json` 文件描述。只有另获准查看这份本机普通来源记录时才能加 `--allow-linux-provenance`；不查 Linux 主机、不打开二进制，不安装工具。其余文件路径一律相对本 bundle。

所有文件描述都是 `{"path": "相对路径", "bytes": 实际整数字节数, "sha256": "真实的64位小写十六进制摘要", "candidate_id": "同一个 bundle-id"}`。只接受普通文件。不接受路径别名、重解析点、同一路径两次登记或别的候选版本；不要放占位内容。

```powershell
.\toolchain\local\python310\python.exe -I -B src/system_recovery/vintf_framework_ordinary_hals/checkvintf_input_readiness.py --bundle-id review-01
.\toolchain\local\python310\python.exe -I -B src/system_recovery/vintf_framework_ordinary_hals/test_checkvintf_input_readiness.py
```

## Linux 来源记录（不能代替宿主可用性）

[AOSP 12L 的构建规则](https://android.googlesource.com/platform/system/libvintf/+/refs/tags/android-12.1.0_r8/Android.bp) 定义的是宿主工具；[OTA 工具包规则](https://android.googlesource.com/platform/build/+/refs/tags/android-12.1.0_r8/core/Makefile#4302) 将它纳入 `otatools.zip`。普通 Linux 发布产物不要改名伪装成 Windows `.exe`。

来源 JSON 根字段只有 `schema: "aosp-checkvintf-linux-provenance-v1"`、`host: "linux-x86_64"`、`release_tag`（已确认的 AOSP Android 12/12L tag）、与 bundle 相同的 `build_id`、`source`、`binary`。binary 子对象包含 `member`、`bytes`、`sha256` 三项，仅声明二进制身份。两条支持的记录格式：

- 从 [Android CI](https://source.android.com/docs/setup/contribute/dashboard) 可取得官方历史发布包时，`source.kind` 为 `aosp_ci_otatools`，并记录 `branch`、`ci_build_id`（等于 checker 的 build_id）、`target`、`archive_sha256`；`binary.member` 是 `bin/checkvintf`。只是找到了官网文档，不代表对应该版本的历史 ZIP 仍能取得。
- 由完整已锁定的 AOSP tag 正常宿主构建时，`source.kind` 为 `aosp_tagged_host_build`，并记录 `repo_manifest_sha256`、`host_toolchain_sha256`、`build_receipt_sha256`；`binary.member` 是常规默认输出路径 `out/host/linux-x86/bin/checkvintf`。不要把公开 AOSP tag 当成已证实与厂商发布完全相同。

Linux 来源记录的摘要匹配而其他材料齐全时，退出码 **3**（`blocked_linux_host_availability_unverified`）；状态仍是无法执行实际验证，不能用此回执宣布已安装、可本机运行或兼容。退出码 0 则仍是 Windows 模式的存在性检查，不是兼容。两种模式都不检查二进制的真正身份或运行结果。

材料齐后，另外核实所选宿主和所有输入的真实身份、文件摘要及完整清单。依锁定工具版本的帮助把同批五个目录、APEX 集合、已核属性和内核数据提供给标准完整兼容性检查；不可省略必需的片段、属性或内核检查。工具明确返回兼容且成功退出才能计为这套输入通过，仍不能代替真机运行验证。
