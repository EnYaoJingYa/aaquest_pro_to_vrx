# `libmrengine.so` source patch chain

This directory contains the complete VRX patch source history applied to the
Quest Pro v74 stock `/lib64/libmrengine.so`:

1. V269 stereo detector and forward camera IDs;
2. V282 four-lens online-label normalization;
3. V292 stereo depth allocation and writer validation;
4. V346 two-color MR consumer count;
5. V349 six-lens FromFile selector;
6. V360 six-label normalization;
7. V362 `(4,4)/(4,6)/(6,6)` label bridge;
8. V363 geometry extension preserving factory colors 4 and 5.

The proprietary untouched base library is not tracked. It is read only from
the locked original Quest Pro v74 `quest_system_ext.img`; every modification is
assembled from the checked-in `.S` files.

```powershell
python -I -B src/system-ext/mrengine/build_mrengine.py `
  --sdk-root 'E:\Gao_Ji\Ni_Xiang\android-sdk' `
  --output-dir out/source_build/mrengine
python -B -m unittest discover -s src/system-ext/mrengine
```

The builder verifies every intermediate stage and the final size/hash
(`7,724,274` bytes, SHA-256
`41121b3fa8d2f2d174a986e1e2240802810abc649178fae5f1ab1848f832c112`).
