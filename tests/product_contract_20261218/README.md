# Selected PRODUCT offline contract

Run with the local pinned PRODUCT toolchain from the project root:

```powershell
$python = "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe"
& $python -I -B tests/product_contract_20261218/test_product_contract.py
& $python -I -B tests/product_contract_20261218/check_product_contract.py
```

The default candidate is the fresh PRODUCT-only `run-20261218-product-reset-v2`
build. `--candidate` accepts a relative regular candidate path under
`out/product/` or `out/independent_build/`. This checker uses no legacy image or
manual readback. It reads only the listed stock/candidate feature XML and APK
entries and their filesystem metadata. It does not open `build.prop` or
inspect authentication, security settings, keys, or personal data.

The contract covers:

- Eye/face feature declaration paths are present with the expected semantics
  in the untouched donor and absent from the candidate, even as links.
- Eight selected declarations preserve their expected feature names and
  optional version values. This covers the selected paths, not every possible
  alias in the whole image, and does not test the hardware advertised by them.
- Three retained stock assets have bounded coherent ZIP directories and
  readable CRC-checked manifests with Android binary XML framing. Only the
  manifest is read as an APK entry; ZIP entry metadata are compared to stock.
  This is not an Android manifest semantic, application, or signature test.

Exit 0 applies only to these offline contracts. It does not claim viewport
operation, hardware feature availability, verified boot, an exact match with the
manual readback, or a release. In particular, the separate direct comparison
still finds 49 differing bytes in the same candidate. See
`tests/product_recovery_20261218/fresh_stock_only_receipt.json` for that result.
