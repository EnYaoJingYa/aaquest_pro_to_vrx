# PRODUCT 离线配方

此目录从锁定的 Quest Pro v74 原厂 `quest_product.img` 直接重建
2026-12-18 `PRODUCT_B` 基础层，不是完整五分区刷机包。

## 已实现的源码规则链

1. 从 SHA256 已锁定的 Quest Pro v74 原始 `quest_product.img` 建立全新副本。
2. 复现 `probe_usb_v2` 的历史规则：将 `/etc/build.prop` 的
   `persist.sys.usb.config=none` 改为 `adb`，写入时间固定在历史回执对应的
   `2026-11-16T14:10:20Z`。该阶段镜像 SHA256 精确等于
   `d496483c7dc33a2dfa10d49d21bb485176735fe1df31c98fe7b7527f9f05eb76`。
3. 复现 timewarp 规则：将 `/etc/build.prop` 的显示宽度
   `ro.ovr.timewarpViewportWidth=3600` 改为 `4560`。该阶段镜像 SHA256
   精确等于 `34d454887be1f89ec79d29c7afe899f0bfbf02904804962ab13a214ea75eff69`。
4. 复现 12 月 15 日清理规则：删除两项 VRX 不支持的硬件能力声明
   `/etc/permissions/oculus.hardware.vr.eyetracking.xml` 和
   `/etc/permissions/oculus.hardware.vr.facetracking.xml`，写入时间固定在
   历史清理回执对应的 `2026-12-14T17:00:13Z`。
5. 最终镜像精确等于 `PRODUCT_B` 基础层 SHA256
   `6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d`。
6. 不读取历史实验父镜像，不从 V365 成品复制文件，不修改安全策略、验证启动
   或设备；历史父镜像只用于核对上述阶段哈希和时间来源。

原厂输入 SHA256：`4752ae78d0cf103ad5a2849b26209879cefec362f22d663878832af079fc28da`。
2026-12-18 B 基础层 SHA256：`6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d`。
历史构建记录中的父镜像并非该原厂输入。本配方不借用那个历史父镜像，避免隐藏依赖。

## 运行

在工程根目录，用 Windows x64 Python 3.10 运行；源码、原厂输入和工具依赖必须预先复制到工程内并通过内置哈希锁；V365 目标比较镜像可选，生成过程不需要它。无网络下载、无隐式旧目录回退。

```powershell
python -I -B -u recipes/images/product/build_product.py `
  --source inputs/blobs/quest_pro_v74/quest_product.img `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --output out/product/build-001
```

需要额外独立核对历史 V365 时，在上述命令显式增加 `--reference inputs/blobs/v365_reference/product.img`。不传时不查找、不读取、不要求任何 V365 成品或历史镜像。

`--reference` 仅用于可选的只读对照，不是构建输入。路径可以由上层入口显式传入，但内容必须符合固定哈希。输出必须是本工程 `out/product/` 下**尚不存在**的子目录；任何覆盖、目录链接或越界路径均拒绝。

依赖：固定版本 Cygwin debugfs/e2fsck 1.44.5 及随附 DLL、Python ext4 1.3.1 与本地依赖、Python 3.10 x64。脚本锁定 Python 模块和 crcmod 二进制扩展。尚未声称支持其他 Python 版本或其他操作系统。

## 验证与返回值

- 输入及工具 SHA256 不符合，立即失败，不生成镜像。
- 原始镜像和生成镜像分别运行 `e2fsck -fn`，只读验证，非零失败。
- 遍历整个文件树，不静默跳过任何路径。比较路径、类型、内容哈希、大小、uid/gid、mode、链接计数及所有 xattr。
- 默认只容许上述两项删除及 `/etc/build.prop` 的 USB/显示宽度变化；否则失败。
- 保留镜像长度和文件系统外尾部，修改前后重新计算原厂输入的完整哈希；提供参考镜像时也核对它保持不变。
- 两个 debugfs 阶段使用历史回执中可追溯的固定 UTC 时间，确保容器簿记和
  inode 删除时间可重复。
- `result.json`、原厂与输出完整树快照、debugfs 与 fsck 日志在输出目录；提供比较镜像时才另写参考树和 `candidate_to_v365` 差异。
- 返回 0 仅表示**本局部配方及边界验证通过**，不表示 V365 完整重建或可刷写。`deployable=false` 和 `exact_v365_match_claimed=false` 明确保留。

## 已知未完成项

当前配方已经闭合 `PRODUCT_B` 整张 339,931,136 字节镜像，并核对为 0 字节差异。
仍未闭合的是其余四张 B 槽镜像和完整五分区交付包；文件系统检查通过不代表
验证启动、实机启动、性能或五分区整包验收通过。尾部不更新、不重签、不绕过
安全验证，生成品仅供离线检查。

## 测试

```powershell
python -I -B recipes/images/product/test_product.py
```

单元测试不打开镜像或设备；检查越界、目录根输出、路径穿越、缺少输入、内容和权限差异识别等。真实镜像重跑必须使用新的 `out/product/` 子目录，不覆盖前一次结果。

## 可选：用独立文件收据比较（不需要成品镜像）

下面只读取两份 JSON，不读取原始镜像、成品镜像、属性内容或设备，不改变生成结果：

```powershell
python -I -B recipes/images/product/verify_product_receipt.py `
  --candidate-tree out/product/build-001/candidate-tree.json `
  --receipt recipes/images/product/receipt-root-slot-b-partial.json
```

收据 v1 必填 `schema_version: 1`、`partition: "product"`、`coverage: "partial"` 或 `"complete"`、`entries`；`origin` 可选，只能是脱敏短标签。`entries` 以分区内绝对路径作键，例如 `/etc/build.prop`，而非 Android 完整挂载路径 `/product/etc/build.prop`。每项使用 64 位十六进制 `sha256` 与可选的非负整数字节数 `size`。如果只拿到 8–63 位哈希，请放在 `sha256_prefix` 字段，不能当作完整匹配。`complete` 表示收据列出所有普通文件，缺项会报不匹配；目录、符号链接、属性和分区布局均不在这个收据的覆盖范围内。

| 退出码 | 含义 |
| --- | --- |
| `0` | 收据声明全覆盖，所有普通文件路径、完整哈希和给定大小匹配。 |
| `1` | 路径缺失、完整哈希或前缀不匹配、文件大小不同，或声明全覆盖却少列了文件。 |
| `2` | 已列的证据无冲突，但只提供了部分文件或哈希前缀，不能确认全覆盖。 |
| `3` | JSON 或证据格式无效，或证据文件不存在。 |

所附 slot `_b` 收据是上游独立只读采集的一条实际文件哈希。当前构建的
`/etc/build.prop` 与该条哈希匹配，但收据仍是 `partial`，因此返回 2；这表示
已列证据无冲突但不能确认全覆盖。它不证明同一设备上的其他文件、元数据、
启动或实际运行一致；工具也不认证收据来源。

```powershell
python -I -B recipes/images/product/test_product_receipt.py
```


## 复现：隔离目录中不放任何 V365 成品

从工程根目录在 PowerShell 执行。把配方、原厂 PRODUCT 和锁定工具复制到全新目录；构建前确认唯一镜像为原厂输入。不会移动或删除原件。

```powershell
@'
from pathlib import Path
from uuid import uuid4
import importlib.util
import json
import shutil
import subprocess
import sys

repo = Path.cwd().resolve()
out = repo / "out/product"
for folder in (repo / "out", out):
    if folder.exists() and (folder.is_symlink() or getattr(folder.lstat(), "st_file_attributes", 0) & 0x400):
        raise SystemExit(f"Reject output link: {folder}")
harness = out / ("clean-repro-" + uuid4().hex[:12]) / "project"
recipe_path = Path("recipes/images/product/build_product.py")
source_path = Path("inputs/blobs/quest_pro_v74/quest_product.img")
tools_path = Path("toolchain/local/ext4")
reader_path = Path("toolchain/local/python-ext4")
spec = importlib.util.spec_from_file_location("product_recipe", repo / recipe_path)
recipe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recipe)
files = [recipe_path, source_path] + [tools_path / name for name in recipe.TOOLS]
files += [p.relative_to(repo) for p in (repo / reader_path).rglob("*")
          if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"]
harness.mkdir(parents=True, exist_ok=False)
for relative in files:
    source = repo / relative
    if source.is_symlink() or getattr(source.lstat(), "st_file_attributes", 0) & 0x400:
        raise SystemExit(f"Reject input link: {relative}")
    destination = harness / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
images = sorted(p.relative_to(harness).as_posix() for p in harness.rglob("*.img"))
if images != [source_path.as_posix()] or (harness / "inputs/blobs/v365_reference").exists():
    raise SystemExit(f"Unexpected clean-harness inputs: {images}")
result_path = Path("out/product/build001")
subprocess.run(
    [sys.executable, "-I", "-B", "-u", str(recipe_path),
     "--source", str(source_path), "--toolchain", str(tools_path),
     "--ext4-module", str(reader_path), "--output", str(result_path)],
    cwd=harness, check=True,
)
report_path = harness / result_path / "result.json"
report = json.loads(report_path.read_text(encoding="utf-8"))
if (report["reference_compared"] or report["e2fsck_exit"] != 0
        or report["candidate_sha256"] != "6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d"):
    raise SystemExit("Clean-harness result differs from the verified bounded recipe")
print("Verified offline candidate; not a V365 release:", report_path)
'@ | py -3.10 -I -B -u -X utf8 -
```

执行过的同类隔离验证输出位于 `out/product/no_reference_harness/project/out/product/build001/result.json`。上面核对的是 2026-12-18 `PRODUCT_B` 基础层哈希；它仍不是完整五分区交付包。

