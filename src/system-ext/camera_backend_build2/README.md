# Offline V365 Build2 camera backend

The complete [factory pair recipe](../../../docs/SYSTEM_EXT_B_MEMBERS.md) invokes both source
builders and generates private headers from the pinned VRX persist image.
Run `python -I -B tools/build_sources.py --lanes camera-from-persist --run-name camera-new`
from the project root with a fresh tag. The following commands describe individual steps.

This recipe builds the backend library, not the distinct camera service or a
SYSTEM_EXT_B image. The pinned camera catalog is a companion service input only.
The backend link never reads it as C++ source.

Compile the remaining independent source units without device inputs:

    python -I -B src/system-ext/camera_backend_build2/build_backend.py --run-id fresh-ordinary --compile-independent

For the full backend, use an explicitly approved generated header and a plain
lowercase SHA-256 pin file under a verified owner-only Windows directory outside Git. PowerShell 7 (pwsh.exe) must be available so the recipe can verify that owner-only ACL itself.

    python -I -B src/system-ext/camera_backend_build2/build_backend.py --run-id fresh-build2 --private-output-root $private --factory-header (Join-Path $private 'vrx_qvr_camera_factory_calibration.h') --factory-header-pin-file (Join-Path $private 'calibration-header.sha256')

The recipe compiles 19 C++ units and one assembly member in historical Build2
order, with a locked NDK and stock libraries. It verifies both Android API 32 shared-library CRT objects from the same original NDK 27.3 release. The historical \`-landroid\` resolves to the locked NDK API 32 import stub, not the Quest donor runtime library. Independent objects go to out/camera_backend_build2. Full build output and temporary objects stay in the private root; the generated header is used in place.
The receipt separates compilation from matching the 601824-byte B reference.
Neither this recipe nor its output is a deployment approval. It does not flash,
run the target, patch policy, or accept an older backend as input.
Keep the generated per-device header and build output local on this Windows machine.

## 已验收：完整相机后端

- 实际干净构建：19 个 C++ 单元与 1 个汇编单元，严格链接退出码 0，无未解析符号。
- 验收基准：12 月 18 日手动回读 SYSTEM_EXT_B 的 libvrx_meta_camera_backend.so，不用旧库作构建输入。
- 新产物大小 601,824 字节，SHA-256 a86b3c89b19dd921c1e8321cece0a8fcd5c3bffad54038f84d472d272029161e，与 B 槽同一文件一致。
- 必须使用同版 Android NDK 27.3.13750724 的 API 32 CRT 和 libandroid 链接存根。不要把 Quest 导出的运行时 libandroid.so 放进链接暂存目录，否则会引入原版本没有的 LIBANDROID 符号版本依赖。
- 生成头及其本地 SHA pin、完整成品和回执均留在仅本人访问的 Windows 私有输出根。此处不保存或公布这些路径、校准参数或生成头摘要。

本节只验收后端库，不代表独立相机服务、SYSTEM_EXT_B 整张镜像或实机功能已验收。没有刷机。
