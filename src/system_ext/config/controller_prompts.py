"""Static Quest v74 resource overlays for Lenovo S1154 controller prompts."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from struct import pack
import tempfile
from xml.sax.saxutils import escape
from zipfile import ZipFile
import zlib

import controller_models as models

# Lenovo HT515275 and ThinkReality VRX Quick Start Guide, page 1.
# Power, loss of tracking and pairing are three distinct operations.
WAKE = ("左手长按三横菜单键，右手长按方形键，约 2 秒开机。可单独使用一只手柄。",
        "Hold the left Menu or right square button for 2 seconds to power on either controller.")
PAIR = ("左手同时按住 X 和三横菜单键，右手同时按住 B 和方形键，直到振动两次。",
        "Hold X + Menu on the left or B + the square button on the right until it vibrates twice.")
FOLLOW = ("将手柄灯环移到头显前方，保持灯环无遮挡。",
          "Move the controller in front of the headset and keep the tracking ring visible.")
NOTIFICATIONS = {
    "controller_connecting_title": ("正在连接 VRX 手柄", "Connecting VRX controller"),
    "controller_connecting_text": FOLLOW,
    "controller_disconnected_title": ("VRX 手柄未连接", "VRX controller disconnected"),
    "controller_disconnected_text": WAKE,
    "dual_controller_disconnected_text_single": WAKE,
    "dual_controller_disconnected_text_both": WAKE,
    "third_party_controller_disconnected_text": WAKE,
}
for side, zh, en in (("left", "左手柄", "Left controller"),
                     ("right", "右手柄", "Right controller"),
                     ("both", "双手柄", "Controllers")):
    key = f"dual_controller_{side}_controller_"
    NOTIFICATIONS[key + "disconnected_title"] = (zh + "未连接", en + " disconnected")
    NOTIFICATIONS[key + "connecting_title"] = (zh + "等待定位", en + " awaiting tracking")
    NOTIFICATIONS[key + "connecting_text"] = FOLLOW
    NOTIFICATIONS[key + "not_tracking_text"] = FOLLOW

SETTINGS = {
    "settings_controllers_controller_pairing_title": ("配对联想 VRX 手柄", "Pair Lenovo VRX controllers"),
    "settings_controllers_controller_pairing_subtitle": PAIR,
    "quick_settings_controller_not_connected_tooltip": WAKE,
}
GUARDIAN = {
    "guardian_surface_creation_controllers_req_title": ("请拿起 VRX 手柄", "Pick up your VRX controllers"),
    "guardian_surface_creation_controllers_req_body": (
        "将灯环朝向头显，待手柄显示后用食指扣动扳机，选择“继续”。",
        "Face the tracking rings toward the headset. Once visible, use the trigger to select Continue."),
}

# The v74 setup panel reads a raw FBT dictionary. Preserve every unrelated
# entry and the nested translation table shape of the three duration messages.
NUX = "FirstTimeNuxSeacliff"
LOCALES = {"zh-rCN": "bir", "zh-rHK": "biu", "zh-rTW": "bix", "en-rGB": "bg9"}
GUIDE = {
    "1TlO4u": WAKE,
    "1meMf0": ("选择左手配对，同时按住 X 和三横菜单键，直到振动两次。",
               "Select the left hand. Hold X + Menu until the controller vibrates twice."),
    "3z3Cnj": ("选择右手配对，同时按住 B 和方形键，直到振动两次。",
               "Select the right hand. Hold B + the square button until the controller vibrates twice."),
    "3YLlmU": ("配对 VRX 左手柄", "Pair left VRX controller"),
    "4mTbvX": ("配对 VRX 右手柄", "Pair right VRX controller"),
    "43DzsR": ("配对联想 VRX 手柄", "Pair Lenovo VRX controllers"),
    "2UZWsl": ("短按右手柄的方形键打开菜单或退出应用。请按一下继续。","Press the right square button to open the menu or exit an app. Try it now."),
    "3XD5YE": ("按右手柄方形键完成", "Press the right square button to finish"),
    "4kKOls": ("按右手柄的方形键完成设置并进入大厅。再次按下可显示或隐藏菜单。",
               "Press the right square button to finish setup and enter Home. Press it again to toggle the menu."),
}


def setup_dictionary(data, locale):
    dictionary = json.loads(data)
    for key, choices in GUIDE.items():
        # British English only overrides messages that differ from US English.
        # Supply the other five labels from GUIDE, without replacing the rest
        # of the dictionary or accepting a missing button instruction.
        if locale == "en-rGB" and key in ("3YLlmU", "4mTbvX", "43DzsR", "2UZWsl", "3XD5YE"):
            item = json.loads(dictionary.get(key, '""'))
        else:
            item = json.loads(dictionary[key])
        text = choices[0 if locale.startswith("zh") else 1]
        if key in ("1TlO4u", "1meMf0", "3z3Cnj"):
            if item.get("__lvl") != 1 or "{duration}" not in item["*"]:
                raise ValueError("Unexpected v74 controller message " + key)
            item["*"] = text
        else:
            if not isinstance(item, str):
                raise ValueError("Unexpected v74 translation type " + key)
            item = text
        dictionary[key] = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(dictionary, ensure_ascii=False, separators=(",", ":")).encode("utf8")


def target_apk(name):
    return f"/{'app' if name == NUX else 'priv-app'}/{name}/{name}.apk"

TARGETS = {
    NUX: ("com.oculus.firsttimenux", GUIDE,
          "4f38bfc7307c06e9d1fa199ce1e0beddfc7f3e386b58baeead35a99d6aa9d3ae"),
    "NotificationProxy": ("com.oculus.notification_proxy", NOTIFICATIONS,
                          "a349cf83c5128efa923563434ee911eabbf815146b88a5de22c71db53b09dcf7"),
    "SettingsPanelApp": ("com.oculus.panelapp.settings", SETTINGS,
                         "b68362e6bff8d7daa7f2cbedbf37cf1c696a79d16d24e35d822036eeaa874a84"),
    "Guardian": ("com.oculus.guardian", GUARDIAN,
                 "9cacbbc53e44566419661a4ef8b4b699f2fecedd70a836f665b53b2ef9a2cb65"),
}
PATHS = {name: f"/overlay/Vrx{name}Prompts.apk" for name in TARGETS}


def glyph(left):
    """White notification alpha mask. A VRX ring, stick and side-specific power key."""
    def ink(x, y):
        if not left:
            x = 72 - x
        # Tilted tracking ring behind the button face.
        radius = ((x - 34 + (y - 17) * .25) / 27) ** 2 + ((y - 17) / 14) ** 2
        face = (x - 35)**2 + (y - 35)**2
        if face < 20**2:
            if face >= 17**2 or (x - 35)**2 + (y - 26)**2 < 5**2:
                return True
            if (abs(x - 35) - 9)**2 + (y - 35)**2 < 3.3**2:
                return True
            if left:
                return abs(x-35) < 5 and any(abs(y-h) < 1 for h in (40, 44, 48))
            return 3 <= max(abs(x - 35), abs(y - 44)) < 5.6
        handle = (x - 26 + (y - 60) * .35)**2 + max(0, y - 60)**2
        return .60 < radius < 1 or (y >= 48 and handle < 9**2 and x < 36)

    def chunk(name, data):
        return pack(">I", len(data)) + name + data + pack(">I", zlib.crc32(name + data))

    raw = bytearray()
    for y in range(72):
        raw.append(0)
        for x in range(72):
            n = sum(ink(x + (i + .5)/4, y + (j + .5)/4) for i in range(4) for j in range(4))
            raw.extend((255, 255, 255, round(n * 255 / 16)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", 72, 72, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def compile_prompt(work, name):
    target, messages, pin = TARGETS[name]
    source = models.ROOT / "inputs/quest_pro_v74/filesystem/system_ext" / target_apk(name).lstrip("/")
    if sha256(source.read_bytes()).hexdigest() != pin:
        raise ValueError("Unexpected Quest prompt target " + name)
    manifest = models.MANIFEST.replace("local.vrx.controllermodels", "local.vrx.prompts." + name.lower())
    manifest = manifest.replace('targetPackage="android"', f'targetPackage="{target}"')
    if name == NUX:
        with ZipFile(source) as z:
            for locale, filename in LOCALES.items():
                data = z.read("r/" + filename + ".json")
                folder = work / "res" / ("raw-" + locale)
                folder.mkdir(parents=True)
                (folder / "localizable.json").write_bytes(setup_dictionary(data, locale))
        mapping = ['<item target="raw/localizable" value="@raw/localizable"/>']
        return models.package_overlay(work, manifest, mapping, "prompts.apk")
    mapping = [f'<item target="string/{key}" value="@string/{key}"/>' for key in messages]
    for qualifier, index in (("values", 1), ("values-zh", 0), ("values-zh-rCN", 0)):
        folder = work / "res" / qualifier
        folder.mkdir(parents=True)
        rows = [f'<string name="{key}">{escape(text[index])}</string>' for key, text in messages.items()]
        (folder / "strings.xml").write_text("\n".join(["<resources>", *rows, "</resources>"]), "utf8")
    if name == "NotificationProxy":
        folder = work / "res/drawable"
        folder.mkdir()
        for side in ("left", "right"):
            key = side + "_controller_not_connected"
            (folder / (key + ".png")).write_bytes(glyph(side == "left"))
            mapping.append(f'<item target="drawable/{key}" value="@drawable/{key}"/>')
    return models.package_overlay(work, manifest, mapping, "prompts.apk")


def stage(work):
    (work / "prompts.label").write_bytes(b"u:object_r:vendor_overlay_file:s0\0")
    lines = []
    for name, path in PATHS.items():
        compile_prompt(work / name, name)
        lines.extend(["cd /overlay", f"write {name}/prompts.apk {Path(path).name}", "cd /",
                      f"set_inode_field {path} uid 0",
                      f"set_inode_field {path} gid 0", f"set_inode_field {path} mode 0100644",
                      f"ea_set -f prompts.label {path} security.selinux"])
    return lines


def verify(volume, staged=None):
    result = {}
    for name, path in PATHS.items():
        data = volume.inode_at(path).open().read()
        if staged is None:
            with tempfile.TemporaryDirectory(dir=models.ROOT / "out") as folder:
                expected = compile_prompt(Path(folder), name)
        else:
            expected = (staged / name / "prompts.apk").read_bytes()
        if expected != data:
            raise ValueError("Prompt overlay differs from source " + name)
        target, messages, pin = TARGETS[name]
        original = volume.inode_at(target_apk(name)).open().read()
        if sha256(original).hexdigest() != pin:
            raise ValueError("Changed target APK " + name)
        with ZipFile(BytesIO(data)) as z:
            if z.testzip() or "classes.dex" in z.namelist():
                raise ValueError("Invalid resource-only overlay " + name)
            if name == NUX:
                with ZipFile(BytesIO(original)) as stock:
                    for locale, filename in LOCALES.items():
                        src = stock.read("r/" + filename + ".json")
                        if z.read(f"res/raw-{locale}/localizable.json") != setup_dictionary(src, locale):
                            raise ValueError("Setup dictionary mismatch " + locale)
        result[path] = {"sha256": sha256(data).hexdigest(), "target": target,
                        "strings": len(messages), "runtime_validated": False}
    return result
