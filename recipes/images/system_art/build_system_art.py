"""Compile V149 with the stock Android ARM64 executable and boot images, offline."""

from __future__ import annotations

import argparse
import gc
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from art_inputs import ROOT, SYSTEM, EXT, JAR, WORK, TARGETS, Inputs, digest, oat_fields, require
from vdex_order import stabilize

# Three argv strings recorded by the historical compiler in the V149 OAT metadata.
COMMANDS = {
    "services": "279359c0eb4e266c6f60bd4bb82bc841176e179b435ffcfbe7966cea8f4440b3",
    "ethernet-service": "aeda876ee3d4f7f31790de9cd9587e7a1a8618a3ba9b21d53d5d36f0cc7509fb",
    "oculus-system-services": "3b3308e5bcdf6cf518112a808bb5a6ec2ff7d10d04365775077d49cede9cfcdd",
}
UNICORN_DLL = "292d4e25d1f552c692f0d70d27ee27ea86ffda463a1ec73332ea6938d52e72d0"


def verify_runtime() -> None:
    import unicorn

    require(unicorn.__version__ == "2.1.3", "Expected the locked Unicorn 2.1.3 build")
    dll, = Path(unicorn.__file__).parent.rglob("unicorn.dll")
    require(digest(dll.read_bytes()) == UNICORN_DLL, "ARM64 engine identity mismatch")


def validate(name: str, fields: dict, outputs: dict) -> dict:
    """Require the whole component, including boot-image checksums and stored PCL context."""
    expected = {p: pin for p, pin in TARGETS.items() if p.startswith(name + ".")}
    require(expected and outputs.keys() == expected.keys(), "Incomplete or extra ART files")
    odex = outputs[name + ".odex"]
    require(oat_fields(odex) == fields, "Compiled OAT context differs from V149")
    argv = odex.split(b"\0dex2oat-cmdline\0", 1)[1].split(b"\0", 1)[0]
    require(digest(argv) == COMMANDS[name], "Unexpected embedded argv")
    member = {p: {"bytes": len(data), "sha256": digest(data)} for p, data in outputs.items()}
    print(json.dumps(member), flush=True)
    require(all(member[p]["sha256"] == pin for p, pin in expected.items()), "ART member hash mismatch")
    return member


def compile_one(images: Inputs, name: str) -> tuple[dict, dict, dict]:
    from art_guest import Guest

    argv = images.commands[name]
    require(digest(" ".join(argv).encode()) == COMMANDS[name], "Compiler command drift")
    guest = Guest(images)
    print("Compiling", name, flush=True)
    try:
        status = guest.run(argv)
        require(status == 0, f"Guest exit {status}")
    except Exception:
        print("Guest thread", guest.tid, list(guest.trace), file=sys.stderr)
        if 2 in guest.fd:
            print(bytes(guest.fd[2].data)[-1000:].decode(errors="replace"), file=sys.stderr)
        raise
    outputs = {path.removeprefix(WORK + "/"): bytes(buf) for path, buf in guest.outputs.items()}
    vdex = name + ".vdex"
    raw = outputs[vdex]
    jar = next(arg.removeprefix("--dex-file=") for arg in argv if arg.startswith("--dex-file="))
    outputs[vdex], orders = stabilize(raw, images.read(jar), name)
    verifier = {
        "raw_sha256": digest(raw), "final_sha256": digest(outputs[vdex]),
        "new_to_original_indices": orders, "resolved_dependencies_equal": True,
    }
    print(json.dumps({vdex: verifier}), flush=True)
    result = validate(name, images.expected[name], outputs)
    return outputs, result, verifier


def recipe_hashes() -> dict:
    scripts = ("art_guest.py", "art_inputs.py", "build_system_art.py", "vdex_order.py")
    return {name: digest((HERE / name).read_bytes()) for name in scripts}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar", type=Path, required=True)
    parser.add_argument("--component", choices=list(COMMANDS))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    require(output.is_relative_to(ROOT / "out/system_art") and not output.exists(), "Choose fresh out/system_art path")
    verify_runtime()
    recipe = recipe_hashes()
    selected = [args.component] if args.component else list(COMMANDS)
    result = {"sources": recipe, "quest_system": SYSTEM, "quest_system_ext": EXT,
              "patched_jar": JAR, "unicorn_dll": UNICORN_DLL, "commands": {}, "members": {},
              "historical_binary_used_as_build_input": False, "readback_used_as_input": False,
              "device_operations": [], "complete_image": False, "vdex_order": {}}
    data = {}
    with Inputs(args.jar) as images:
        for name in selected:
            started = time.monotonic()
            files, members, verifier = compile_one(images, name)
            result["vdex_order"][name] = verifier
            result["commands"][name] = {"exit": 0, "argv_sha256": COMMANDS[name]}
            result["members"].update(members)
            data.update(files)
            gc.collect()
            print("Verified", name, "in", int(time.monotonic() - started), "s", flush=True)
    require(recipe == recipe_hashes(), "ART recipe changed during this build")
    output.mkdir(parents=True, exist_ok=False)
    for filename, blob in data.items():
        (output / filename).write_bytes(blob)
    (output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(data)} ART files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
