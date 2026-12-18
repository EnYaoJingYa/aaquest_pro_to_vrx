# SYSTEM ext4 offline capability preflight

On any host with Python 3.10 or newer, from the project root:

    python -I -B recipes/images/system_ext4_preflight/preflight_system_ext4.py
    python -I -B recipes/images/system_ext4_preflight/preflight_system_ext4.py --self-test

The real probe only verifies known binaries and DLLs by SHA-256, tests
candidate name presence, checks host/volume facts, hashes the pinned original
Quest SYSTEM as an opaque byte stream, and decodes its fixed ext4 header.
The shared-blocks flag is documented in the primary e2fsprogs ext2_fs.h.
No inode/xattr payload is parsed; the readback, overlay and other images are
not opened. It does not start tools (including WSL), stage or transfer images,
create a filesystem, modify the original or relax integrity checks.

Key fields distinguish pinned tool identity from not_installed,
installed_unpinned, shared_blocks_present_read_only_source, and
capability_verification_required. Exit 1 is an intentional hold, not a ready
signal. Exit 2 is invalid input/unavailable preflight. The self-test alone
exits 0 on classifier checks and does not exercise an ext4 tool or build.

A future reviewed candidate must pin the exact host tool and dependencies and
independently demonstrate metadata preservation on an isolated allowed fixture
(regular-file metadata, hardlinks, symlinks, all opaque attribute values by
equality only, and fixed input and output identities). It also must show a
documented plan that leaves the shared-block source unchanged, any needed
label and filesystem assembly provenance, and separately verified device
integrity handling. This preflight only checks prerequisites. There is
deliberately no pass-to-deploy path or actual assembly command.
