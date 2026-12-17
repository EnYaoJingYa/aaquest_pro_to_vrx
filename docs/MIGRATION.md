# 管理和迁移顺序

1. 冻结现有 V365 发布包。V1 使用的 VRX 1154 提供硬件基础，Quest Pro v74 提供系统。
2. 从五张现有镜像反向追溯仍有效的源文件和配置；只找到二进制的标缺口。先以 product 文件级差异验证管理链，再验证自研桥接是否能在干净环境真实编译。
3. 现机 super 布局、原厂布局分别存档；保留校准、身份和用户数据，不复演历史擦除。
4. 独立记录离线构建、历史产物字节对比、同版实机功能与性能验收。

参考：AOSP https://source.android.com/docs/setup/start ；LineageOS https://github.com/LineageOS/android_tools_extract-utils
