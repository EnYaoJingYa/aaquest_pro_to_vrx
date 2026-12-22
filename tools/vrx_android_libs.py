"""Original Android runtime libraries for isolated ARM64 tools."""
from __future__ import annotations

import io
import zipfile

from ext4 import Volume
from vrx_guest import RUNTIME
from vrx_sources import PRO, Sources


def apex_members(sources: Sources, name: str, mount: str, paths: tuple[str, ...]) -> dict[str, bytes]:
    data = sources.read(PRO, "system", "/system/apex/com.android." + name + ".apex")
    files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as apex:
        with io.BufferedReader(io.BytesIO(apex.read("apex_payload.img"))) as image:
            volume = Volume(image)
            for path in paths:
                with volume.inode_at(path).open() as stream:
                    files[mount + path] = stream.read()
    return files


def bionic(sources: Sources) -> dict[str, bytes]:
    paths = ("/bin/linker64", "/lib64/bionic/libc.so", "/lib64/bionic/libm.so",
             "/lib64/bionic/libdl.so", "/lib64/bionic/libdl_android.so")
    return apex_members(sources, "runtime", RUNTIME, paths)
