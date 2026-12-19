# Synthetic ordinary tree evidence comparison
The pure Python comparator consumes reviewed, synthetic metadata in memory. It
does not enumerate disks or paths, open images, verify real Android permissions or
labels, or produce a plan to write an image. A positive result means only that
the supplied synthetic records agree. Production still needs separately approved
complete producers and review of all nonordinary metadata and integrity.

Each tree supplies its role (expected or projected), root metadata and all
ordinary member rows. Every member has a canonical relative path, type, review
flag, permissions, owner/group, required three timestamps, ordinary user
attribute digests and an explicit origin action and receipt identity. Files also
carry full size/hash; hardlinks compare member sets, not inode/group identifiers.
Symlinks carry exact text and must resolve to a reviewed internal file/directory;
nonordinary, externally resolved or unresolved metadata is rejected.

SOURCE and locked STOCK are separate from PREBUILT. A prebuilt row also needs a
separate exact path/size/digest/approval pin provided by the caller. Both trees
must retain every independently approved prebuilt, and one cannot be relabeled as
SOURCE. The synthetic APK case asserts retention, not omission, and its values
are made up.

From the project root:
    python -I -B -m unittest discover -s tests/system_ext_b_tree_evidence -v
