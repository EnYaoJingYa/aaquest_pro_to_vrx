# 离线测试指南

在工程根目录使用 PowerShell 7。`.\vrx.ps1 test` 覆盖工程、原厂直用分区与驱动的默认测试。下方专项检查按改动选择，不会自动全部执行。最终结论分别看 [B 槽整图验收](../docs/B_SLOT_VERIFICATION_STATUS.md) 和 [实机检查表](../docs/FUNCTIONAL_ACCEPTANCE.md)。

```powershell
$py = '.\toolchain\local\python310\python.exe'
& $py -I -B -m unittest discover -s tests/system_ext_b_tree_evidence -v
& $py -I -B -m unittest discover -s tests/vendor -v
& $py -I -B tests/odm_optics_math/test_optics_math.py
```

## 相机、显示和手柄

| 问题 | 从哪里查 | 结果能说明什么 |
| --- | --- | --- |
| 帧生命周期 | [相机行为测试](camera_core_behavior/run_camera_behavior_test.py) 加 `--sdk-root <主机工具目录> --run-id camera-behavior-01` | 用合成帧检查原队列、YUV、时间戳和帧槽 |
| 缺失符号 | [相机链接检查](camera_core_link/check_camera_link.py) 加 `--run-id camera-link-01` | 重编 13 个对象，再分组严格链接。返回 2 时按 `verification.json` 查缺失符号及请求方，详见[相机局部诊断](../src/system_ext/README.md) |
| 双眼画面 | [视口与合成帧](display_geometry_offline/check_display_viewport.py) | 默认检查左右眼、旋转、镜像、接缝及混帧。加 `--existing-product-builds` 核对历史候选，供体宽度 3600，目标 4560 |
| 光学网格 | [数学测试](odm_optics_math/test_optics_math.py) | 只检查视场角换算和网格序列化。双眼清晰度由佩戴者判断 |
| 手柄 | [原始输入和位姿](../src/README.md) · [OpenXR 回调](xr_controller_callbacks/run_controller_callback_test.ps1) | 合成输入检查左右手路由、状态、回调失败后清空、有效震动参数转发和无效参数拒绝 |

回调测试在 Windows 主机编译空间桥和头部客户端，命令为 `pwsh -NoProfile -File tests/xr_controller_callbacks/run_controller_callback_test.ps1 -SdkRoot <主机工具目录>`。主机工具需包含 Clang 19.1.5、MSVC 14.44.35207 和 Windows SDK 10.0.22621.0。此测试不会运行 Android 程序。

## 分区专项检查

| 入口 | 范围 |
| --- | --- |
| [PRODUCT 声明与资源](product_contract/check_product_contract.py) | 检查候选的硬件声明及选定资源。可用 `--candidate` 指定工程输出 |
| [PRODUCT 布局](product_recovery/compare_product_layout.py) | 只读比较供体、候选和回读，需传入已审核的 B 槽分区表摘要 |
| [PRODUCT 测试容器](product_staging/stage_product_fixture.py) | `stage` 与 `verify` 对同一 `--run` 操作，`stock-fit` 检查空间。自定义 `.vrxstage` 文件仅供主机回归，不能刷写 |
| [SYSTEM_EXT 树比较](system_ext_b_tree_evidence/) | 收集器只读取自行生成的临时样本。比较器用内存中的合成元数据检查差异，无权证明真实 Android 标签或整图完整性 |
| [VENDOR](vendor/README.md) | 原厂 59 项硬件文件、改动范围及原厂 super 布局 |
| [直用分区](stock_partitions/verify_preservation_inputs.py) | 传入 `--stock-dir` 指向项目 `inputs/blobs/vrx_1154/factory` 的绝对路径，核对 A/B 各十张原件 |
| [布局重放](super_layout_recovery/replay_stock_super_metadata.py) | 对照锁定的原厂输入重放 1,168 字节的元数据。不能由此推断 A 槽内容，也不写 super.img |

```powershell
& $py -I -B tests/product_contract/test_check_product_contract.py
& $py -I -B tests/product_recovery/test_compare_product_layout.py
& $py -I -B tests/product_recovery/compare_product_layout.py --reviewed-b-table-sha256 b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb
& $py -I -B tests/product_staging/test_stage_product_fixture.py
```

## 专项工具

| 入口 | 范围 |
| --- | --- |
| [check_package_inputs.py](../tools/check_package_inputs.py) | `components` 只核对输入，`full` 扩展到整包所需证据 |
| [build_offline_components.py](../tools/build_offline_components.py) | `--mode components --run-name check-a` 在隔离目录检查组件 |
| [build_vrx_recovery.py](../tools/build_vrx_recovery.py) | `--mode components --lanes camera controller space --run-name check-b` 选择回归类别 |
| [活动槽核对](package_validation/ACTIVE_SLOT.md) | 使用独立采集的活动槽和布局证据 |
| [GPT 头](package_validation/check_vrx_gpt_ordinary_headers.py) | 检查六个 LUN 的标准 GPT 头 |
| [构建元数据](package_validation/verify_build_metadata.py) | 核对依赖声明 |
| [整包候选](package_validation/verify_full_offline_candidate.py) | 需要 super 和直用分区，`--physical-stage` 只检查直用输出 |

组件回归退出 0 只表示所选范围通过。以上工具不属于五张 B 槽镜像的交付步骤。整图统一由 [vrx.ps1 verify](../README.md) 核验。

```powershell
& $py -I -B -m unittest discover -s tests/package_validation
& $py -I -B -m unittest discover -s tests/offline_components
```
