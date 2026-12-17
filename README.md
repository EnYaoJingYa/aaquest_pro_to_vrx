# ThinkReality VRX → Quest Pro v74

当前提交是管理骨架，尚未闭合 ROM 构建链。V365 是功能和性能交付目标，不能用历史镜像代替编译。

- manifests/baselines.json：VRX 1154 原厂硬件基线和 Quest Pro v74 供体。
- manifests/images-v365.json：历史包五张镜像的校验值与来源类别，仅作对照。
- docs/MIGRATION.md：接下来如何追源码与验收。
- src、recipes、history、tests：按模块收自研源码、镜像规则、历史和验收。

厂商二进制只按授权放在 inputs/blobs；不把密钥、设备专属数据、厂商镜像或 out 产物提交到这个 Git。
