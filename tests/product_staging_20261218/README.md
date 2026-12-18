# PRODUCT host scatter fixture (not flashable)

This optional **host-only** gate does not belong to the release driver. It
packages only a newly generated PRODUCT candidate in a custom `.vrxstage`
file, then reopens it and compares the complete logical byte stream and the
existing eight-feature/three-asset ext4 contract through two artificial
extents separated by a zero gap. It cannot be flashed as raw or Android
sparse `super`; its layout is not an Android layout. The `.vrxstage` and all
images are under ignored `out/`; only scripts/tests/docs/receipt belong in Git.

From the root with the pinned local Python 3.10 executable:

```powershell
$python = "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe"
$run = "run-20261218-product-scatter-v1"
& $python -I -B tools/build_v365_offline.py --mode components --targets product --run-name $run
& $python -I -B tests/product_staging_20261218/test_stage_product_fixture.py
& $python -I -B tests/product_staging_20261218/stage_product_fixture.py stage --run $run
& $python -I -B tests/product_staging_20261218/stage_product_fixture.py verify --run $run
& $python -I -B tests/product_staging_20261218/stage_product_fixture.py stock-fit
```

Use a fresh run name when rebuilding or staging; existing data is not
replaced. `stage` and `verify` returning 0 means only that the non-flashable
fixture and its selected offline contracts passed. `stock-fit` uses only the
original VRX 1154 `super` **metadata**, not its partition payload bytes. It
returns 1 when the fixed candidate cannot grow in place. Exit 2 means a
rejected/invalid input or overwrite, not an acceptance result.

Confirmed actual stock no-go: the new candidate requires 339,931,136 bytes;
stock `product_b` is 261,746,688 bytes, so growth requires 78,184,448 bytes.
The stock dynamic group has nominal room, but the original B table leaves no
physically unallocated bytes after preserving all existing logical extents and
COW. The test never repacks those extents or assumes COW is disposable. No
modified-reference image contents, target timestamps, user data, or device
access are part of this fixture. `receipt.json` records the actual independent
verification and the expected stock-fit rejection for one fresh build.
