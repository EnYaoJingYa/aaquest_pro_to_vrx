# product 的已核验变化

原厂 Quest Pro v74 的 product 镜像含 /etc/permissions/oculus.hardware.vr.eyetracking.xml 和 /etc/permissions/oculus.hardware.vr.facetracking.xml；V365 发布产物内这两份声明均不存在。已直接读镜像核对，与历史构建记录一致。

这是首次准备验证的镜像规则。此记录不是构建脚本，不代表 product 已独立重建。后续应在独立输出中证明预期差异、其余文件无额外变化，并分开记录字节一致性与实机验收。
