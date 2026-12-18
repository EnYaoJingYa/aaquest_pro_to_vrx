# 显示视口离线回归

此检查从原厂文件与两次独立构建的 PRODUCT 候选中，只输出 `ro.ovr.timewarpViewportWidth` 这一项公开几何配置。读取前校验完整镜像哈希。原厂供体是 3600，两次候选均为 4560。历史 `build_vrx_viewport.py` 的输入几何描述为 4560×2280；此处不访问设备、回读镜像、标定、旧刷机包或运行时。

```powershell
python -B -m unittest discover -s tests/display_geometry_offline -p test_viewport_contract.py -v
python -B tests/display_geometry_offline/viewport_contract.py --existing-product-builds
```

不加 `--existing-product-builds` 时，只用 Python 标准库和独立的合成帧坐标。固定锚点同时覆盖两眼四边；另设 90° 的字面预期坐标，不通过调用待测坐标函数生成。覆盖左右眼交换、镜像、错误宽度、接缝单像素缺口／重叠、单眼缺失、错误眼标、混帧及重复属性。

14 项人工负例和正例通过。实际候选通过的是“镜像中存在预期配置”，运行时并未执行该几何模型。模型不证明实际物理刷新、面板方向、色差／畸变、RGB 对齐、双眼延迟、接缝画面或系统性能，亦不是 PRODUCT 字节级复建验收。实物画面还需有授权的独立同帧、双镜片无佩戴测量；这里用不到头显。