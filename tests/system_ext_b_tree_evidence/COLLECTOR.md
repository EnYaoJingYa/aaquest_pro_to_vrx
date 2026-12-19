# Synthetic inventory collector

Run from the project root:

    python -I -B -m unittest discover -s tests/system_ext_b_tree_evidence -v

The collector only opens an isolated temporary fixture it creates itself. It
does not accept a caller-provided root. A caller must explicitly declare
provenance for every minted path. The collector inventories the actual leaves,
rejects missing, extra, replaced, nonordinary or externally linked members
before reading data, and hashes a bounded synthetic file set. It emits the
comparator's synthetic schema, with relative paths only.

Windows creation and metadata-change times are obtained as separate native
timestamp fields. Modes and owner/group are the normal host stat projection,
not an Android permission/label verification. The fixture API does not read or
set extended attributes, and declares no synthetic user attributes. Unknown
links/reparse points and hosts without a separately available birth time are
rejected. The collector tests include a retained synthetic prebuilt APK, not
the real APK or its digest.

The synthetic round trip only tests schema and behavior. It does not collect
or prove completeness of real stock/B images, use backups, disclose protected
attributes, authorize rewriting, or link to production assembly.
