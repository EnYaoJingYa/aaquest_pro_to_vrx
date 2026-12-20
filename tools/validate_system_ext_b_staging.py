"""Validate the current SYSTEM_EXT source set without assembling an image."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REL_PART = re.compile(r"[A-Za-z0-9._+@-]+\Z")
RESERVED = { "CON","PRN","AUX","NUL",
    *(f"COM{i}" for i in range(1,10)), *(f"LPT{i}" for i in range(1,10))}


class InvalidInput(ValueError):
    pass


def relative_parts(value):
    """Partition and repository paths use one portable, unambiguous relative form."""
    if not isinstance(value, str) or not 0 < len(value) <= 240:
        raise InvalidInput()
    parts = value.split("/")
    if any(not REL_PART.fullmatch(p) or p in (".","..") or p.endswith(".")
           or p.split(".",1)[0].upper() in RESERVED for p in parts):
        raise InvalidInput()
    return tuple(parts)


class PrivateDenied(InvalidInput):
    pass


def _private_normal_path(path, directory):
    if not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:",path.drive) or ".." in path.parts:
        raise InvalidInput()
    for part in (*reversed(path.parents), path):
        s=part.lstat()
        if stat.S_ISLNK(s.st_mode) or getattr(s,"st_file_attributes",0) & 0x400:
            raise InvalidInput()
    if directory:
        if not stat.S_ISDIR(s.st_mode):
            raise InvalidInput()
    elif not stat.S_ISREG(s.st_mode) or s.st_nlink!=1:
        raise InvalidInput()
    return path.resolve(strict=True)


def _owner_acl(root, members):
    """Require the enabled no-inheritance owner-only boundary, plus owner-only leaf ACLs."""
    pwsh=shutil.which("pwsh.exe")
    if pwsh is None or not Path(pwsh).is_absolute():
        raise InvalidInput()
    script=r"""
$ErrorActionPreference='Stop'
try {
  $paths=@(ConvertFrom-Json -InputObject $env:VRX_LOCAL_CAMERA_ACL_PATHS)
  $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
  if([IO.DriveInfo]::new([IO.Path]::GetPathRoot([string]$paths[0])).DriveType -ne "Fixed"){exit 3}
  for($i=0;$i -lt $paths.Count;$i++){
    $a=Microsoft.PowerShell.Security\Get-Acl -LiteralPath ([string]$paths[$i])
    $allowed=@($a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])|Where-Object{
      $_.AccessControlType -eq 'Allow'
    })
    if($a.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid -or !$allowed.Count -or
       @($allowed|Where-Object{$_.IdentityReference.Value -ne $sid}).Count -or
       ($i -eq 0 -and !$a.AreAccessRulesProtected)){exit 3}
  }
} catch {
  if($_.Exception -is [System.UnauthorizedAccessException] -or $_.CategoryInfo.Category -eq 'PermissionDenied'){exit 11}
  exit 2
}
exit 0
"""
    env=os.environ | {"VRX_LOCAL_CAMERA_ACL_PATHS":json.dumps([str(p) for p in [root,*members]])}
    check=subprocess.run([pwsh,"-NoProfile","-NonInteractive","-Command",script],env=env,
                         capture_output=True,timeout=20)
    if check.returncode==11:
        raise PrivateDenied()
    if check.returncode:
        raise InvalidInput()


def validate_run(tag):
    """Use the writer's inventory and provenance gates, without a second target list."""
    sys.path.insert(0, str(ROOT / "tools"))
    from build_sources import validate_tag

    validate_tag(tag)
    sys.path.insert(0, str(ROOT / "recipes/images/system_ext_b"))
    import build_system_ext_b as writer

    info = writer.plan()
    targets = set()
    for path in (*info["members"], *info["inplace"]):
        key = "/".join(relative_parts(path.removeprefix("/"))).casefold()
        if key in targets:
            raise InvalidInput("Duplicate destination")
        targets.add(key)
    args = argparse.Namespace(run=tag, controller_run=None, imu_run=None, config_run=None,
                              earlier=tag, camera=tag, pose_run=tag,
                              art=ROOT / "out/system_art" / ("source-" + tag))
    files = writer.collect(args, info)
    return {"run": tag, "layout": writer.LAYOUT, "source_file_count": len(files),
            "prebuilt": {}, "device_access": False, "complete_image_verified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", required=True)
    try:
        print(json.dumps(validate_run(parser.parse_args().run_name)))
    except (ValueError, RuntimeError, OSError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit("SYSTEM_EXT staging validation failed: " + type(exc).__name__)
