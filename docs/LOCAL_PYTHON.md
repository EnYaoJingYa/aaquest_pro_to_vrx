# 工程内的 Python 与 Unicorn

适用于 Windows x64。克隆仓库后运行 `.\vrx.ps1 import-assets -Archive <资源包>`，脚本会把 `toolchain/local/python310/` 及整套开发资源导入工程。移动后无需改路径、注册解释器、安装包或联网。

## 在工程根目录复核

在 PowerShell 中运行以下命令。Unicorn 自身会优先查看 `LIBUNICORN_PATH`，因此先清空当前进程中的这个变量。

```powershell
$python = '.\toolchain\local\python310\python.exe'
$env:LIBUNICORN_PATH = $null
& $python -I -B tools/stage_python_runtime.py --verify
& $python -I -B -c "import sys, unicorn; print(sys.version, unicorn.__version__, unicorn.__file__)"
& $python -I -B tools/build_sources.py --list
& $python -I -B tests/test_stage_python_runtime.py -v
```

测试从工程的 tests 目录启动子进程，清空 PATH，传入无效的 PYTHONHOME 和 PYTHONPATH。它核对文件清单、模块搜索路径、Windows 实际加载的 Unicorn DLL，并执行一条 ARM64 指令和构建列表查询。其他构建步骤所需的工具链和输入需另行准备。

## 内容与来源

- CPython 3.10.6 AMD64，含命令行解释器、Python DLL、VC 运行库、标准库运行模块、扩展和许可证。省略 GUI、安装工具、开发文件、测试和缓存。
- Unicorn 2.1.3，含 Python 3 绑定、原生 DLL、METADATA 和 WHEEL。复制前逐项核对安装目录中 RECORD 的 SHA-256。没有复制静态库、头文件或其他第三方包。
- `python310._pth` 只列出相对解释器目录的四个搜索位置，不启用 site。程序不依赖原机的 Python 注册表或安装目录。
- `runtime-files.json` 保存初次采集的安装位置、版本、Unicorn RECORD 摘要和各文件的相对路径、大小及 SHA-256。安装位置只用于追溯。除生成的搜索路径配置和清单本身外，文件沿用安装目录的相对路径和原始字节。
- `tools/stage_python_runtime.py` 固定解释器、核心 DLL、Unicorn DLL 和完整文件表的 SHA-256。Unicorn DLL 与 `recipes/images/system_art/build_system_art.py` 的锁定值一致。校验只访问工程内的副本和清单。

## 从相同安装重新准备

仅在目标目录尚不存在、且当前 PowerShell 的 python.exe 指向相同的 Python 与 Unicorn 安装时使用。普通迁移只需运行上面的复核命令。

```powershell
python.exe -I -B -S tools/stage_python_runtime.py
```

脚本从启动它的解释器目录选取文件，使用 -S 跳过原机 site 初始化。文件表不匹配或目标目录已存在时会停止，不覆盖已有副本。
