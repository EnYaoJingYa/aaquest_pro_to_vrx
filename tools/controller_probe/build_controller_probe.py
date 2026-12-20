"""Build a temporary self-instrumenting read-only controller sampler."""
import json
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src/system_ext/pose_gateway"))
import build_pose_gateway as pg


def build():
    sdk = ROOT / "toolchain/local/android-sdk"
    pg.OUT.mkdir(exist_ok=True)
    pg.source_hashes()
    recipe = json.loads((pg.HERE / "sources.lock.json").read_text())
    tools = json.loads((pg.HERE / "toolchain.lock.json").read_text())
    for name, pin in tools["sdk"].items():
        pg._verify(sdk / name, pin)
    pg._verify(pg.KEYS / "container.x509.pem", pg.CERT_SHA)
    with tempfile.TemporaryDirectory(dir=pg.OUT) as folder:
        work = Path(folder)
        # Do not replace the stock runtime callback, even briefly.
        host = (pg.HERE / "java/LenovoControllerHost.java").read_text()
        for call in ("call(1, request -> request.writeStrongBinder(callback), response -> null);",
                     "call(2, request -> {}, response -> null);"):
            pg.require(host.count(call) == 1, "Host callback contract changed")
            host = host.replace(call, "")
        host = host.replace("if (!remote.transact(code, request, response, 0))",
                            "if (!(code == 3 || code == 6 || code == 8 || code == 10 || code == 11"
                            " || code == 12 || code == 13) || !remote.transact(code, request, response, 0))")
        pg.require("code == 13" in host, "Host read filter not applied")
        variant = work / "readonly/LenovoControllerHost.java"
        variant.parent.mkdir()
        variant.write_text(host)
        recipe["java"] = ["ControllerChannels1154.java", "LenovoControllerHost.java",
                          "LenovoControllerPrediction.java", "LenovoControllerPoseBridge.java",
                          "ControllerProbe.java"]
        recipe["sources"] = {k:v for k,v in recipe["sources"].items()
                             if Path(k).name not in ("LenovoControllerHost.java", "AndroidManifest.xml")}
        for path in (variant, HERE / "ControllerProbe.java", HERE / "AndroidManifest.xml"):
            recipe["sources"][str(path)] = pg.digest(path)
        pg._compile(sdk, work, recipe, tools)
        app = work / "probe.apk"
        pg._package(sdk, work, app)
        dest = pg.OUT / ("controller-probe-" + pg.digest(app)[:12] + ".apk")
        app.replace(dest)
        print(dest)


if __name__ == "__main__":
    build()
