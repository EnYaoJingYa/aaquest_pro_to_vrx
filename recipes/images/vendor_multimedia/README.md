# VENDOR multimedia 原厂文件复用验证

本配方只从锁定的联想 VRX 1154 原厂 VENDOR 提取九项影音与显示文件。在两个独立临时目录构建归档，再由另一个脚本核对手动回读的 VENDOR_B 基础层。比较包括内容 SHA-256、inode 时间戳、UID/GID、权限、链接数和块范围。不修改策略、扩展属性或设备校准；不读取头显，也不生成刷机镜像。九项匹配不等于整张 VENDOR 匹配。

从工程根目录在 PowerShell 执行：

    $one = python -B recipes/images/vendor_multimedia/build_vendor_multimedia.py | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw 'First build failed' }
    $two = python -B recipes/images/vendor_multimedia/build_vendor_multimedia.py | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw 'Repeat build failed' }
    python -B recipes/images/vendor_multimedia/verify_vendor_multimedia.py --candidate $one.archive --repeat $two.archive

原厂输入与回读参考分别固定。构建脚本不接触回读；只有独立验收脚本会在核对归档后只读访问回读。归档不是 ROM 产物。
