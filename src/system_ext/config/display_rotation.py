"""VRX panel orientation for Android windows. XR head tracking remains independent."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import controller_models as overlay

APK = "/overlay/VrxDisplayRotation.apk"
MANIFEST = """<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="local.vrx.displayrotation">
    <uses-sdk android:minSdkVersion="32" android:targetSdkVersion="32"/>
    <overlay android:targetPackage="android" android:isStatic="true"
        android:priority="3" android:resourcesMap="@xml/mapping"/>
    <application android:hasCode="false"/>
</manifest>
"""


def compile_rotation(work):
    if sha256(overlay.FRAMEWORK.read_bytes()).hexdigest() != overlay.FRAMEWORK_PIN:
        raise ValueError("Unexpected framework resources")
    values = work / "res/values"
    values.mkdir(parents=True)
    (values / "rotation.xml").write_text(
        '<resources><bool name="vrx_auto_rotate">false</bool></resources>\n', encoding="ascii")
    # Do not force orientation for 2D apps or modify the physical panel transform.
    mapping = ['    <item target="bool/config_supportAutoRotation" value="@bool/vrx_auto_rotate"/>']
    return overlay.package_overlay(work, MANIFEST, mapping, "rotation.apk")


def stage(work):
    compile_rotation(work / "display-rotation")
    (work / "rotation.label").write_bytes(b"u:object_r:vendor_overlay_file:s0\0")
    return ["cd /overlay", f"write display-rotation/rotation.apk {Path(APK).name}", "cd /",
            f"set_inode_field {APK} uid 0", f"set_inode_field {APK} gid 0",
            f"set_inode_field {APK} mode 0100644", f"ea_set -f rotation.label {APK} security.selinux"]


def verify(volume, staged=None):
    data = volume.inode_at(APK).open().read()
    if staged is None:
        with TemporaryDirectory(dir=overlay.ROOT / "out") as folder:
            expected = compile_rotation(Path(folder))
    else:
        expected = (staged / "display-rotation/rotation.apk").read_bytes()
    if data != expected:
        raise ValueError("Display rotation overlay differs from source")
    return {"sha256": sha256(data).hexdigest(), "support_auto_rotation": False, "runtime_validated": False}
