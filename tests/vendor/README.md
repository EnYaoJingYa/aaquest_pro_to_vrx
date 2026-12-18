# VRX 1154 vendor 硬件基线验收

本测试先读取原厂 `vendor_b.img` 的全部字节并校验大小和 SHA-256，再用只读 ext4 解析器校验固定清单中的 59 个普通硬件文件。文件覆盖 QVR、相机、传感器、显示、音频及蓝牙。不会挂载镜像、写入镜像、调用设备或刷机。

## 离线运行

使用 Python 3.10 或更新版本，以及本地可信的 ext4 1.3.1 Python 包和它的依赖（已有的 `tools/python-ext4` 目录可由参数指定）。脚本不会安装依赖或者访问网络。镜像须为已解包的 raw ext4 文件，不接受 sparse、super 或设备节点。

```powershell
python -B tests/vendor/check_vendor_baseline.py <原厂vendor_b.img> --ext4-root <本地python-ext4目录>
```

可选 `--candidate <候选vendor.img>`。这只核对候选镜像中的同一组 59 个文件；**不**证明整张候选镜像与 V365 相同，也不是构建、功能或实机验收。原厂整张校验始终执行，无法用这个选项跳过。

退出码：0 通过，1 校验不符，2 输入、清单或读取错误。stdout 输出 JSON。基线散列来自项目中现有的 VRX 1154 原厂提取件，不是制造商签名认证。

### 可选：两条原厂 QVR 客户端留用规则

在原厂镜像的既有 59 项核验通过后，添加 --check-original-qvr-clients，
同一次打开只额外核验 /lib/libqvrservice_client.qti.so 和
/lib64/libqvrservice_client.qti.so 的固定大小与 SHA-256。此选项不与
--candidate 合用，不扩大原有 59 项，不遍历其它库，不提取文件。
它证明这两项原厂构建输入的身份，不表示适配版 VENDOR 已重建，也不接触设备。
