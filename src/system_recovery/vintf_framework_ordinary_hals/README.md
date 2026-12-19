# SYSTEM_EXT 普通 VINTF 清单候选

这是显式启用的独立 XML 工具，不是 SYSTEM_EXT B 镜像或替代件。它不会改生产构建入口、装配清单、权限或校验流程，也不会打开回读、连接设备或生成镜像。

- 默认输入是本工程已锁定的 Quest Pro v74 原厂 SYSTEM_EXT 文件。只读其中 `/etc/vintf/manifest.xml` 的 179 字节成员，检查成员 SHA-256；整个原厂文件不重算哈希。底层总读取上限 8 MiB，这一步不会写出原厂成员。
- 先按已审规则生成 349 字节普通基线，并校验该基线的固定摘要。保留原厂其余根元素；只补两个普通声明：Powerstate 及 IAD。生成顺序用于本工具的确定性，不主张与旧版或 B 槽一致。
- 来源：历史 Powerstate XML 普通处理段（源摘要前缀 `6bc9bad182f40f9b`，122–128 行），普通 IAD helper（`7c7a71656f0313a5`，47–54 行）。本工具不导入、重放那些历史程序。

在工程根用 Windows PowerShell 和现有 Python 3.10 执行：

```powershell
.\toolchain\local\python310\python.exe -I -B src/system_recovery/vintf_framework_ordinary_hals/build_ordinary_framework_vintf.py --ordinary-only --run-name review-01
```

输出只允许写入新目录 `out/vintf-framework-ordinary/review-01/`，含 `manifest.xml` 和 `receipt.json`。同名目录已存在会报错，不覆盖。回执不代表已对齐 B 槽或通过完整 VINTF 兼容性验证。后续如果要判定功能兼容，必须另用受支持的标准检查器，对同一批完整分区的双方清单、兼容矩阵和必要发布属性做正常检查。

仅运行合成测试（不会打开原厂镜像或回读）：

```powershell
.\toolchain\local\python310\python.exe -I -B src/system_recovery/vintf_framework_ordinary_hals/test_build_ordinary_framework_vintf.py
```
