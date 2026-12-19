# ODM Quest XR APEX 源码重建说明

[构建器](../recipes/images/odm_apex/build_xr_apex.py)从锁定 Quest Pro v74 原厂
`quest_odm.img` 内的原始 `com.meta.xr.apex` 出发，使用收进
`src/odm/xr_apex/` 的 Python/AArch64 汇编源码规则重建 ODM 中的最终 XR APEX。

## 已闭环结果

- 文件：`out/odm_apex/<run>/com.meta.xr.apex`
- 大小：**72,380,744 字节**
- SHA-256：`afb5d246c900e68ac9ff12e24f78b0b0e982d31921c251d24f9b408e9e053fb9`
- 内部 ext4 payload 主体：71,303,168 字节，SHA-256
  `b55e38b5ca42cbac2a7df99f88b63fea72a108ab35b8c879ca1b2dfd314f4774`
- AVB 哈希树与 v3 APEX 签名验证通过
- `result.json` 记录全部阶段 body SHA、最终 APEX SHA 和输入未变更标志

这不是整张 `odm_b.img`，也不是刷机包。

## 输入

镜像输入保持在被忽略的 `inputs/blobs/`，不进入 Git：

| 输入 | SHA-256 | 用途 |
| --- | --- | --- |
| `inputs/blobs/quest_pro_v74/quest_odm.img` | `cdd0593c60aa8a204a27ef3d9a7cdd1baf3e68942230cd8b95d924e638661a7e` | 原始 APEX、VrDriver APK 与改装前两份 XR 库 |
| `inputs/blobs/vrx_1154/vrx_persist.img` | `163d60cc37470d5d2a8969fd17f8e7a06a0fb9c74b48863a9e3f42d87ee49c5b` | 联想工厂镜片/显示校准 |
| `inputs/blobs/rom_runtime_dev_keys/avb.pem` | `292ce2fd…be15` | APEX 内部 AVB 开发签名 |
| `inputs/blobs/rom_runtime_dev_keys/container.pk8` | `c0b22de4…ede0` | APEX 容器 v3 签名 |
| `inputs/blobs/rom_runtime_dev_keys/container.x509.pem` | `221ee7de…9e68` | APEX 容器签名证书 |

这些输入都是锁定原厂或 ROM 开发配置，不来自头显实时数据或历史成品 APEX。

## 源码阶梯

`result.json` 依次验证以下确定性阶段：

1. `v10`：从原厂 VrDriver APK 中原始 `libvrruntimeservice.so` 应用 V8/V9/V10
   运行时 profile 规则，重建 64 MiB payload 文件系统。
2. `perf`、`shader`：编译并注入 `vrx_performance_profile.S`，应用子采样着色器
   适配。
3. `scene`：filesystem 扩容到 68 MiB，修复私有 compositor 依赖并加入外置
   `libvrapiimpl.so`。
4. `ctrl`、`faceeye`、`mesh`：控制器模型回退、无 FaceEye 路径和 V016 前向镜片
   网格。
5. `frame`、`aperture`、`stage`：从同一 lens 基线分别重建三条历史诊断分支；
   最终主线走 `stage_preview`。
6. `sampled`、`native`：RGB 预览和 native stage capability 注入。
7. `projection`、`factory`：校准投影默认值、1520×1520 factory 显示 profile。
8. `optics`：V287 反查镜片网格 `4ed74d2f…80ac`。

`frame`/`aperture` 与 `stage` 是独立分叉，历史构建并非串行累加；构建器按真实
亲缘关系复制基线，所以每个中间 payload 主体 SHA 都能逐段命中历史值。最后仅签
一次，ZIP 条目时间固定为历史
`apex_payload=2026-12-13 21:28:54`、其余条目 `21:28:56`（本地记录格式），
对应 payload 时间为 `2026-12-13T13:28:51Z`。

## 运行

```powershell
python -I -B recipes/images/odm_apex/build_xr_apex.py `
  --quest-odm inputs/blobs/quest_pro_v74/quest_odm.img `
  --vrx-persist inputs/blobs/vrx_1154/vrx_persist.img `
  --runtime-keys inputs/blobs/rom_runtime_dev_keys `
  --toolchain toolchain/local/ext4 `
  --ext4-module toolchain/local/python-ext4 `
  --sdk-root 'E:\Gao_Ji\Ni_Xiang\android-sdk' `
  --output out/odm_apex/check-a1
```

也可通过统一入口：

```powershell
python -I -B tools/build_sources.py --lanes odm-xr-apex `
  --sdk-root 'E:\Gao_Ji\Ni_Xiang\android-sdk' --run-name odm-apex-check
```

## 与整张 ODM_B 的关系

此配方负责 `ODM_B` 内的 `com.meta.xr.apex` 组件。构建整张 80 MiB
`odm_b.img` 时，ODM 配方会以 `--layout-apexes` 调用本配方，额外保留
`v10`、`perf`、`scene`、`mesh`、`frame` 五个零块布局阶段，用于复现 ext4
块分配顺序；这些中间阶段只写入被忽略的 `out/`，最终仍只保留一次签名的
`optics` APEX。整张装配、两次独立构建、整图和 `e2fsck` 验收见
[`ODM_B_USAGE.md`](ODM_B_USAGE.md)。
