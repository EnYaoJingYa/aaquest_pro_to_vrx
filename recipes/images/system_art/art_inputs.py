"""V149 Android 12L ART input closure from Quest Pro v74 and the rebuilt services.jar."""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import sys
from contextlib import ExitStack
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "toolchain/local/python-ext4"))
from ext4 import Volume

STOCK = ROOT / "inputs/quest_pro_v74/partitions"
SYSTEM = "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf"
EXT = "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b"
JAR = "ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5"
ORIGINAL_JAR = "f72c4562284018b4e78d9b9cddf7e5959ae96aabdcdd1a24ea05899e155ada64"
ART = "/apex/com.android.art"
RUNTIME = "/apex/com.android.runtime"
I18N = "/apex/com.android.i18n"
COMPILER = ART + "/bin/dex2oat64"
LINKER = RUNTIME + "/bin/linker64"
BOOT = ART + "/javalib/boot.art:/system/framework/boot-framework.art"
LOCATION = "/system/framework/com.android.location.provider.jar"
SERVICES = "/system/framework/services.jar"
ETHERNET = "/system/framework/ethernet-service.jar"
OCULUS = "/system_ext/framework/oculus-system-services.jar"
# Recorded in dex2oat-cmdline in all three successful V149 compilation products.
WORK = "/data/local/tmp/vrx_wm_size_87edbaf77a6e43429047c024c6d3f436"
PLAN = ((SERVICES, (LOCATION,), True), (ETHERNET, (LOCATION, SERVICES), False),
        (OCULUS, (LOCATION, SERVICES, ETHERNET), True))
PINS = {
    COMPILER: "fbd8cb42a6b6aeb1388c6655a978e4ce083ee11d36598af2fed18599d8580781",
    ART + "/lib64/libart.so": "ec192412d58cba4b5160c2bff33e2654fe651cc58f466fb1ba2ee89108bdcb88",
    ART + "/javalib/arm64/boot.art": "4e949236c3f74f8f3acca5a2bd8941ee43cdaf0e85b3e446ef22fa0f6ff0e249",
    "/system/framework/arm64/boot-framework.art": "c7a967490bfff2c402fe739e55fddc472e2bd99d6aae8b7671f2c07ddb1b3d74",
    SERVICES: ORIGINAL_JAR,
}
TARGETS = {
    "services.odex": "f1c82ffe5265ec6e3973facde2876a86fec2e2d0202ce152a9726a4083da7f84",
    "services.vdex": "9949f65763e4392906c833d59e3147f50c90293355cc691d7411fd909e39c41e",
    "services.art": "f9189cdec7bf0efe9a42b1658dd458e01bc974843735e033c056acaa2c63d6c2",
    "ethernet-service.odex": "0b7e56bd8cff1712fe1e0964fc2c57f94eb56bbd1986474cd8b8bbeaa36989aa",
    "ethernet-service.vdex": "2fc29b867773759ae4f4de8ada16d8476395d59885b9687351770b823eeec4a6",
    "oculus-system-services.odex": "1c5cee27b5c32c767d89021a15caa6a28ae5a13b9fd8dde582ce6a80fe4d4266",
    "oculus-system-services.vdex": "b20de8e8aa82add1aae60442877e9867c9a4700d4f8c5a4fc057afbc0b7566c2",
    "oculus-system-services.art": "a753d13d28a59dff9f0032f38675462a4cc984a6c50d5e2d580258448e8feac1"
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def oat_fields(data: bytes) -> dict[str, str]:
    """Read only OAT-199 header fields used by the historical compiler driver."""
    require(data.startswith(b"\x7fELF") and data.count(b"oat\n199\0") == 1, "Expected ELF OAT-199")
    result = {}
    for key in ("bootclasspath", "bootclasspath-checksums", "classpath", "compiler-filter"):
        marker = b"\0" + key.encode("ascii") + b"\0"
        require(data.count(marker) == 1, f"Missing or ambiguous {key}")
        result[key] = data.split(marker, 1)[1].split(b"\0", 1)[0].decode("utf-8")
    return result


def command(jar: str, deps: tuple[str, ...], image: bool, fields: dict[str, str]) -> list[str]:
    """Construct the original V149 arguments from the installed factory context."""
    context = "PCL[" + ":".join(deps) + "]"
    observed = re.sub(r"\*\d+", "", fields["classpath"]).replace(":" + SERVICES + "!classes2.dex", "")
    require(observed == context, "Class loader mismatch")
    require(fields["compiler-filter"] == "speed" and SERVICES not in fields["bootclasspath"],
            "Unexpected compiler settings")
    require(fields["bootclasspath-checksums"] == "i;5/f2e95fb1:i;10/01044e3b", "Unexpected boot image")
    output = WORK + "/" + Path(jar).stem
    local = WORK + "/services.jar"
    args = [
        COMPILER, "--dex-file=" + (local if jar == SERVICES else jar), "--dex-location=" + jar,
        "--oat-file=" + output + ".odex", "--boot-image=" + BOOT, "--instruction-set=arm64",
        "--instruction-set-features=-a53,crc,lse,fp16,dotprod,-sve",
        "--compiler-filter=speed", "--compilation-reason=prebuilt", "--copy-dex-files=false",
        "--class-loader-context=" + context.replace(SERVICES, local),
        "--stored-class-loader-context=" + context,
        "--runtime-arg", "-Xbootclasspath:" + fields["bootclasspath"],
        "--runtime-arg", "-Xms64m", "--runtime-arg", "-Xmx512m", "-j2",
    ]
    if image:
        args.append("--app-image-file=" + output + ".art")
    return args


class Inputs(ExitStack):
    """Read-only ext4 and APEX view. Guest names never resolve against the host filesystem."""

    def __init__(self, jar: Path):
        super().__init__()
        self.volumes = {}
        self.files = {}
        self.aliases = {"/system/bin/linker64": LINKER}
        self.commands = {}
        self.expected = {}
        self.jar = jar

    def __enter__(self):
        super().__enter__()
        try:
            self.prepare()
        except BaseException:
            self.close()
            raise
        return self

    def prepare(self) -> None:
        """Authenticate the original partitions and the source-built JAR before use."""
        for key, pin in (("system", SYSTEM), ("system_ext", EXT)):
            path = STOCK / f"quest_{key}.img"
            stream = self.enter_context(path.open("rb"))
            sha = hashlib.sha256()
            for chunk in iter(lambda: stream.read(4 << 20), b""):
                sha.update(chunk)
            require(sha.hexdigest() == pin, f"Wrong stock {key}")
            stream.seek(0)
            self.volumes["/" + key] = Volume(stream)
        for mount in (ART, RUNTIME, I18N, "/apex/com.android.os.statsd"):
            source = self.read("/system/apex/" + mount.rsplit("/", 1)[1] + ".apex")
            with ZipFile(io.BytesIO(source)) as archive:
                payload = self.enter_context(io.BufferedReader(io.BytesIO(archive.read("apex_payload.img"))))
            self.volumes[mount] = Volume(payload)
        for path, pin in PINS.items():
            require(digest(self.read(path)) == pin, "Wrong original: " + path)
        require(self.jar.resolve(strict=True).is_relative_to(ROOT / "out/system_services_jar"),
                "Use an independent services.jar recipe output")
        patched = self.jar.read_bytes()
        require(digest(patched) == JAR, "Wrong patched services.jar")
        with ZipFile(io.BytesIO(patched)) as archive:
            require(archive.getinfo("classes2.dex").CRC == 2976695736, "Wrong classes2.dex")
        self.files[WORK + "/services.jar"] = patched
        for jar, deps, image in PLAN:
            name = Path(jar).stem
            path = jar.rsplit("/", 1)[0] + "/oat/arm64/" + name + ".odex"
            fields = oat_fields(self.read(path))
            self.commands[name] = command(jar, deps, image, fields)
            fields["classpath"] = fields["classpath"].replace(
                SERVICES + "!classes2.dex*3361649790", SERVICES + "!classes2.dex*2976695736")
            self.expected[name] = fields
            for member in [jar, *deps, *fields["bootclasspath"].split(":")]:
                require(self.read(member)[:2] == b"PK", "Boot classpath member not found: " + member)

    def inode(self, path: str):
        if not path.startswith("/") or ".." in path.split("/") or "\\" in path:
            raise FileNotFoundError(path)
        for root, volume in self.volumes.items():
            if path == root or path.startswith(root + "/"):
                prefix = "" if root == "/system" else root
                try:
                    return volume.inode_at(path[len(prefix):] or "/")
                except (KeyError, FileNotFoundError) as exc:
                    raise FileNotFoundError(path) from exc
        raise FileNotFoundError(path)

    def read(self, path: str, depth: int = 0) -> bytes:
        require(depth < 16, "Factory link loop")
        if path in self.files:
            return self.files[path]
        node = self.inode(path)
        if node.i_mode.value >> 12 == 10:
            dest = node.readlink().decode()
            self.aliases[path] = dest
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), dest))
            return self.read(target, depth + 1)
        if node.i_mode.value >> 12 != 8:
            raise IsADirectoryError(path)
        return node.open().read()
