# services.jar 只读参考

已从运行 Quest 系统的联想 VRX（普通 shell UID 2000）只读取得文件。原位置是 `/system/framework/services.jar`，工程中的参考副本是：

- `out/reference-services-vrx-20261218-9bc8/services.jar`
- 16,897,337 字节
- SHA-256 `ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5`

这是当前设备参考，不是原始源码、构建输入、刷机产物或部署权限验证。新提取独立比较当次设备报告的大小和 SHA-256，不要求一定等于上面的历史记录。

## 在现有 USB 授权会话下复取

从 `E:\Gao_Ji\ThinkReality_VRX\VRX_Work\rom_v74_vrx\aaquest_pro_to_vrx` 运行。要求 Windows 上已有本机 ADB 服务，以及恰好一个已授权的 USB 设备。工具会核对普通 shell 身份、Quest Pro 上层及 Lenovo VRX 底层，只读取固定 JAR，不启动服务器、不发起授权、不改变设置或设备文件。命令只向新的工程 `out/reference-services-<名称>/` 目录写入。

```powershell
python -I -B tools/export_services_jar_reference.py --adb 'C:\path\to\platform-tools\adb.exe' --run-name vrx-reference-new
```

若工具拒绝，先核对已存在的连接、选中的 SDK 路径和工程目录；它不会切换权限、尝试其他设备或回退到旧产物。

## V149 → V152：哪些步骤有记录

2026-11-19 10:27（北京时间）的 Windows 项目记录把 V149 的原始 JAR、衍生 JAR 与当时生成的配套 ART 产物区分开；V149 的目标是恢复窗口管理器的只读显示尺寸查询。V152 于同日 11:19:46–11:20:43 用已有 V2 SYSTEM 底图装入衍生 JAR 与匹配的 ART 产物。V152 的历史组装回执所列 JAR 的 SHA-256 与当前回读一致，另一份组装前回执给出的长度也是 16,897,337 字节。后续两次只读查询分别返回物理 `4560×2280` 与逻辑 `136800×2280`，保留数据重启后结果一致。

这些记录证明历史输入与组装顺序及当时的查询结果，不证明同版 ART 工具链或整张
SYSTEM 构建。当前工程已从上述历史记录追回并由
[V152 services.jar 配方](../recipes/images/system_services_jar/build_services_jar.py)
固化两处 DEX 等长规则：从锁定 Quest 原厂 SYSTEM 内的 `services.jar` 提取
`classes2.dex`，修改 `0x3bd206` 与 `0x3bd786` 两处，重新计算 SHA-1/Adler-32，
再经固定版本 `dexdump`/`zipalign` 生成 16,897,337 字节、SHA-256
`ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5`
的 JAR。历史衍生 JAR 和 `out/reference-services-…` 仍不作为构建输入。

完整清单包括 8 个 ART、ODEX、VDEX 文件，其中 6 个有内容变化，2 个 VDEX 只有安装时间变化。现用原厂 Android 12L 编译器在 Windows 离线生成，详见 [V149 离线 ART 编译](SYSTEM_ART_USAGE.md)及[整图验收状态](B_SLOT_VERIFICATION_STATUS.md)。设置和重置路径的原厂授权保留情况没有独立实机否定用例。
