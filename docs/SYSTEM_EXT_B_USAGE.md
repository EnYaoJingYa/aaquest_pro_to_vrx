# SYSTEM_EXT_B 的离线装配

[装配配方](../recipes/images/system_ext_b/build_system_ext_b.py)使用 [V2 至 V4 的配方](../recipes/images/system_ext_b/replay_base.py)从原厂 Quest Pro v74 的 `quest_system_ext.img` 起步。VRX 1154 的 `vrx_system_ext_b.img` 提供原厂 VNDK 30 声明和工程成员。校准来自已锁定的本机 persist。历史目录只用于独立追溯。写入器不打开任何历史镜像或手动回读。

## 构建方式

新运行可以在工程根目录使用 [README 中的本地输入和 SDK 设置](../README.md)。单独选择本分区时执行下列命令。

```powershell
python -I -B tools/build_sources.py --lanes system-ext-b --run-name ext-fresh-01 --sdk-root $sdk --pose-apk $pose
```

统一入口会重新编译当次依赖。本轮复用了[两组已有回执的组件](SYSTEM_EXT_B_MEMBERS.md)并分别装配。以下为对应的直接入口，使用时需要新的输出目录。`$pose` 可以指向已核实的同一份本地授权输入。原始运行使用原获准文件，后续已将它逐字节归入 Git 忽略的本地输入区。

```powershell
python -I -B -u recipes/images/system_ext_b/build_system_ext_b.py --run ext-b-a2 --earlier verify-all-a3 --camera cam-b-1 --art out/system_art/oculus-a2 --pose-apk $pose --sdk-root $sdk --output out/system_ext_b/source-a1
python -I -B -u recipes/images/system_ext_b/build_system_ext_b.py --run ext-b-a3 --earlier verify-src-a2 --camera cam-b-2 --art out/system_art/oculus-b2 --pose-apk $pose --sdk-root $sdk --output out/system_ext_b/source-a2
```

## 写入规则

1. 校验 60 个最终文件。原厂树之外新增或内容变化的 59 个文件中，58 个来自源码生成或按配方提取的原厂成员，唯一获准的现成改版输入是 `PoseGateway.apk`。另一个重新生成的 `oculus-system-services.vdex` 与原厂内容一致，但安装时间字段改变。
2. 新建权限受限的临时目录，从锁定输入复现 V2、V3、V4，逐步核对整图及 `e2fsck -fn`。对 `mrsystemservice` 和 `libcmsservice-headset.so` 按等长规则写入。删除 OSUpdater 前只摘除其对 5497、246496、246497、246498 四个共享页的引用。
3. [布局锁](../recipes/images/system_ext_b/layout.lock.json)记录 146 份历史构建回执的命令身份、文件操作次序和分配范围。历史 V289、V363、V365 的生成回执和当时文件系统元数据用于确定布局。现机判定单独取自 12 月 18 日手动回读。第 2、3 步是从第 1 步另起的分支，写入器只保留这些条目的临时占位操作，不继承两个分支的 SELinux 文件。第 4 步同样从第 1 步取底板。父版本判定和检查点的复核详见[历史对证](SYSTEM_EXT_HISTORY.md)。
4. 使用锁定的 `debugfs` 根据计划临时保留空闲块，再按顺序释放给真正的文件系统分配器。空闲页上仍可见的[十个旧成员](SYSTEM_EXT_EARLIER_SOURCES.md)都在当次构建从源码和原厂输入重建。只有目录项会留下影响且数据完全被覆盖的写入，才使用空文件过渡。装配结束前移除所有过渡项并解除临时保留。
5. 写入器将原来的多次工具调用合并执行。为保留历史超级块记录，按原装配记录设置关闭时间 1797529021，并将合并写入后的累计写入量恢复到原来记录的 234265 KiB。该字段是文件系统记账值。检查所有成员、整图哈希和文件系统后才保留正式输出与回执，临时工作目录随即删除。

## 独立验收

```powershell
python -I -B tools/audit_system_trees.py system_ext_b --check-baseline
python -I -B tools/verify_b_image_pair.py system_ext_b out/system_ext_b/source-a1 out/system_ext_b/source-a2
```

手动回读锚点为 `super.img` 内从 1,846,542,336 字节处开始的 1,357,778,944 字节线性范围。只读检查包含全树的权限、扩展属性、链接、时间、共享块逻辑所有者及分区尾部。完整结果记录在[分区状态](B_SLOT_VERIFICATION_STATUS.md)。本轮不执行刷写、启动或实机验证。
