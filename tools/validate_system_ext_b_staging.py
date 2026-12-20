"""Read-only, fail-closed SYSTEM_EXT_B source staging evidence audit."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import shutil
import subprocess
import sys
from collections import Counter
from contextlib import contextmanager
from ctypes import wintypes
from typing import BinaryIO, Iterator

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "manifests/system-ext-b-staging.json"
STOCK_LOCK = "manifests/local-inputs.lock.json"
BASELINE = "inputs/quest_pro_v74/partitions/quest_system_ext.img"
IMU_RUNNER = "src/system_recovery/imu_library/build_imu_library.py"
IMU_PRODUCT = "libvrx_meta_imu.so"
REL_PART = re.compile(r"[A-Za-z0-9._+@-]+\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
RESERVED = { "CON","PRN","AUX","NUL",
    *(f"COM{i}" for i in range(1,10)), *(f"LPT{i}" for i in range(1,10))}
META_MAX = 1024*1024
ARTIFACT_MAX = 128*1024*1024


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


def _pairs(items):
    result = {}
    for name, value in items:
        if name in result:
            raise InvalidInput()
        result[name] = value
    return result


def _opaque_read(root, rel, cap, body=False, exact_size=None):
    """Read only the selected regular project artifact, never an image or a symlink."""
    parts = relative_parts(rel)
    root = root.resolve(strict=True)
    p = root
    for i, part in enumerate(parts):
        p = p / part
        st = p.lstat()
        if (stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes",0) & 0x400
            or (i<len(parts)-1 and not stat.S_ISDIR(st.st_mode))):
            raise InvalidInput()
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > cap
        or exact_size is not None and st.st_size != exact_size
        or p.resolve(strict=True) != root.joinpath(*parts)):
        raise InvalidInput()
    with p.open("rb") as stream:
        first = os.fstat(stream.fileno())
        if not os.path.samestat(st, first):
            raise InvalidInput()
        d = hashlib.sha256()
        kept = bytearray()
        count = 0
        for chunk in iter(lambda: stream.read(65536), b""):
            count += len(chunk)
            if count > cap:
                raise InvalidInput()
            d.update(chunk)
            if body:
                kept.extend(chunk)
        last = os.fstat(stream.fileno())
        if (count != st.st_size or last.st_mtime_ns != st.st_mtime_ns
            or not os.path.samestat(st,last)):
            raise InvalidInput()
    return count,d.hexdigest(),bytes(kept)


def _load(root, rel):
    _, sha, data = _opaque_read(root,rel,META_MAX,body=True)
    obj = json.loads(data.decode("utf-8-sig"),object_pairs_hook=_pairs)
    if not isinstance(obj,dict):
        raise InvalidInput()
    return obj,sha


def _identity(row):
    n,h = row.get("expected_B_bytes"),row.get("expected_B_sha256")
    if type(n) is not int or n<=0 or not isinstance(h,str) or not HEX.fullmatch(h):
        raise InvalidInput()
    return n,h


def _baseline(root, manifest):
    base = manifest.get("stock_baseline")
    if not isinstance(base,dict) or base.get("input")!=BASELINE or base.get("identity_lock")!=STOCK_LOCK:
        return False
    n,h = base.get("bytes"),base.get("sha256")
    if type(n) is not int or n!=manifest.get("logical_size_bytes") or n<=0 or not isinstance(h,str) or not HEX.fullmatch(h):
        return False
    lock,_ = _load(root,STOCK_LOCK)
    items = [x for x in lock.get("items",[]) if isinstance(x,dict) and x.get("path")==BASELINE]
    return bool(len(items)==1 and items[0].get("kind")=="quest_pro_v74_stock"
                and items[0].get("bytes")==n and items[0].get("sha256")==h)


def _recorded_name(path: str) -> str:
    """Compare signed-off labels as data only. File reads always use the project path."""
    labels = {
        "out/system_ext/controller_scaffold_check/controller-local-exact":
            "out/system-ext/controller-v365-clean-5cf7d7491a99/controller-local-exact",
        "out/system_recovery/imu/library_check": "out/system_recovery/imu_v336/canonical-20261219-e6c1",
        "out/system_recovery/imu/service_check": "out/system_recovery/imu_v336/service-verify-20261219-a6c1",
        "out/system_recovery/imu_service_rc/verified":
            "out/system_recovery/imu_service_rc_v238/rc-exact-20261219-v233-r2",
    }
    folder, _, name = path.rpartition("/")
    return labels[folder] + "/" + name


def _controller_source(root,row,asset,rec):
    a,r = relative_parts(asset),relative_parts(rec)
    if (len(a)!=5 or a[:2]!=("out","system_ext")
        or a[2]!="controller_scaffold_check"
        or a[3:]!=("controller-local-exact","vrx-controller-scaffold")
        or r!=a[:-1]+("verification-receipt.json",)
        or row.get("manual_B_receipt")!=rec):
        return False,("source_paths_not_in_reviewed_ordinary_run",)
    pin=row.get("source_receipt_sha256")
    if not isinstance(pin,str) or not HEX.fullmatch(pin):
        return False,("source_receipt_pin_missing",)
    info,got_rec=_load(root,rec)
    if got_rec!=pin:
        return False,("source_receipt_pin_mismatch",)
    n,h=_identity(row)
    ref=info.get("reference")
    if (info.get("scope")!="SYSTEM_EXT_B controller scaffold only"
        or info.get("artifact")!=_recorded_name(asset) or type(info.get("source_build_exit_code")) is not int
        or info["source_build_exit_code"]!=0 or info.get("bytes")!=n or info.get("sha256")!=h
        or info.get("fresh_artifact_hash_independently_verified") is not True
        or info.get("whole_image_verified") is not False or info.get("device_modified") is not False
        or any(info.get(k,False) is not False for k in ("historical_binary_used_as_build_input",
               "readback_used_as_build_input","device_access","private_calibration_used"))
        or not isinstance(ref,dict) or ref.get("basis")!="2026-12-18 manual SYSTEM_EXT_B readback"
        or ref.get("single_member_verified_separately") is not True
        or ref.get("bytes_and_sha256_match") is not True or ref.get("mode")!="0755"
        or row.get("expected_B_mode_octal")!="0755"):
        return False,("source_receipt_identity_or_origin_mismatch",)
    # The reference mode is reported by the independent B check; Windows host mode is not B metadata.
    got_n,got_h,_=_opaque_read(root,asset,ARTIFACT_MAX,exact_size=n)
    return (True,()) if (got_n,got_h)==(n,h) else (False,("source_artifact_identity_mismatch",))


def _imu_service_source(root,row,asset,rec):
    run="out/system_recovery/imu/service_check/"
    artifact=run+"vrx-meta-imu-service"
    source_receipt=run+"service-result.json"
    manual_receipt=run+"verification-receipt.json"
    if asset!=artifact or rec!=source_receipt or row.get("manual_B_receipt")!=manual_receipt:
        return False,("imu_service_separate_b_receipt_path_missing_or_unreviewed",)
    for path in (asset,rec,manual_receipt): relative_parts(path)
    source_pin=row.get("source_receipt_sha256")
    direct_pin=row.get("manual_B_receipt_sha256")
    if any(not isinstance(h,str) or not HEX.fullmatch(h) for h in (source_pin,direct_pin)):
        return False,("imu_service_two_receipt_pins_required",)
    if source_pin==direct_pin:
        return False,("imu_service_receipts_must_be_independent",)
    n,h=_identity(row)
    if ((n,h)!=(85904,"1090b1a2a66a2dc4d01942fa7d077137898457e08b753e6da53f2102ea737314")
        or row.get("expected_B_file_type")!="regular" or row.get("expected_B_mode_octal")!="0755"
        or type(row.get("expected_B_uid")) is not int or row["expected_B_uid"]!=0
        or type(row.get("expected_B_gid")) is not int or row["expected_B_gid"]!=0):
        return False,("imu_service_reference_identity_mismatch",)
    src,src_digest=_load(root,source_receipt)
    direct,direct_digest=_load(root,manual_receipt)
    if src_digest!=source_pin or direct_digest!=direct_pin:
        return False,("imu_service_receipt_pin_mismatch",)
    if (src.get("status")!="service_matches_historical_target" or src.get("artifact")!=_recorded_name(artifact)
        or src.get("size")!=n or src.get("sha256")!=h or src.get("expected_historical_sha256")!=h
        or src.get("fresh_dependency_exact") is not True
        or src.get("fresh_dependency_sha256")!="5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff"
        or src.get("stock_only_dependencies") is not True
        or src.get("direct_b_readback_tested") is not False
        or src.get("historic_binary_used") is not False or src.get("device_access") is not False
        or src.get("deployable") is not False
        or src.get("readback_used_as_build_input",False) is not False):
        return False,("imu_service_source_receipt_origin_or_identity_mismatch",)
    ref=direct.get("reference")
    if (direct.get("class")!="imu_v336_service" or direct.get("scope")!="SYSTEM_EXT_B IMU service only"
        or direct.get("artifact")!=_recorded_name(asset) or direct.get("source_build_receipt")!=_recorded_name(rec)
        or direct.get("source_build_receipt_sha256")!=src_digest
        or type(direct.get("source_build_exit_code")) is not int or direct["source_build_exit_code"]!=0
        or type(direct.get("verification_exit_code")) is not int or direct["verification_exit_code"]!=0
        or direct.get("source_build_receipt_reports_direct_B_test") is not False
        or direct.get("bytes")!=n or direct.get("sha256")!=h
        or direct.get("whole_image_verified") is not False or direct.get("device_modified") is not False
        or not isinstance(ref,dict) or ref.get("basis")!="2026-12-18 manual SYSTEM_EXT_B readback"
        or ref.get("path")!="/bin/vrx-meta-imu-service" or ref.get("single_member_verified_separately") is not True
        or ref.get("bytes_and_sha256_match") is not True or ref.get("bytes")!=n or ref.get("sha256")!=h
        or ref.get("regular") is not True or ref.get("mode")!="0755"
        or type(ref.get("uid")) is not int or ref["uid"]!=0 or type(ref.get("gid")) is not int or ref["gid"]!=0):
        return False,("imu_service_direct_b_receipt_origin_or_identity_mismatch",)
    got_n,got_h,_=_opaque_read(root,asset,ARTIFACT_MAX,exact_size=n)
    return (True,()) if (got_n,got_h)==(n,h) else (False,("source_artifact_identity_mismatch",))


def _imu_init_rc_source(root,row,asset,rec):
    run="out/system_recovery/imu_service_rc/verified/"
    artifact=run+"vrx-meta-imu-service.rc"
    source_rec=run+"receipt.json"
    manual_rec=run+"independent-b-slot-proof.json"
    member="etc/init/vrx-meta-imu-service.rc"
    runner="src/system_recovery/imu_service_rc/generate_imu_service_rc.py"
    runner_pin="5e8f9e7cd4b6f0b53a123572a09dca8e18390294ac75839724c4fa85d697ffea"
    lineage="711de673a2ff5407546995545321f9642a7fc72df9a1ccff0ef2b1cc92bce51d"
    source_pin="09b5c0514a29569f69e5d31b45f2f4b42835fd874110dee651e09c3c9cce6a6e"
    manual_pin="9a4942674e58407fd0f97af8eacc6bd79096c8e24d9d59c15e587e92d9e81c56"
    n=461
    h="2b930c7ae67f6ade870f6a0beb0992fba27ad3bf9785848c8b7e356b906869d1"
    file_meta={"mode":"0644","uid":0,"gid":0}
    if (asset!=artifact or rec!=source_rec or row.get("manual_B_receipt")!=manual_rec
        or row.get("source_receipt_sha256")!=source_pin or row.get("manual_B_receipt_sha256")!=manual_pin
        or row.get("source_runner")!=runner or row.get("source_runner_sha256")!=runner_pin
        or row.get("historical_template_source_sha256")!=lineage):
        return False,("imu_init_rc_reviewed_source_and_b_proof_pins_required",)
    if (_identity(row)!=(n,h) or row.get("operation_against_stock")!="add"
        or row.get("expected_B_file_type")!="regular" or row.get("expected_B_mode_octal")!="0644"
        or type(row.get("expected_B_uid")) is not int or row["expected_B_uid"]!=0
        or type(row.get("expected_B_gid")) is not int or row["expected_B_gid"]!=0):
        return False,("imu_init_rc_member_metadata_mismatch",)
    _,actual_runner,_=_opaque_read(root,runner,META_MAX)
    src,actual_src=_load(root,source_rec)
    proof,actual_proof=_load(root,manual_rec)
    if (actual_runner,actual_src,actual_proof)!=(runner_pin,source_pin,manual_pin):
        return False,("imu_init_rc_ordinary_provenance_pin_mismatch",)
    if (src.get("mode")!="ordinary_component_only" or src.get("member")!=member
        or src.get("stock_operation")!="add" or (src.get("bytes"),src.get("sha256"))!=(n,h)
        or src.get("target_filesystem_metadata")!=file_meta or src.get("source_builder_sha256")!=lineage
        or src.get("matches_independently_measured_B_identity") is not True
        or src.get("readback_used_as_build_input") is not False or src.get("image_created") is not False
        or src.get("deployment_eligible") is not False):
        return False,("imu_init_rc_same_run_source_receipt_mismatch",)
    ref,source,stock,scope=(proof.get(k) for k in ("reference","source_build","stock","audit_scope"))
    if (proof.get("schema")!=1 or proof.get("status")!="source_built_component_exact_independent_manual_b"
        or proof.get("member")!=member or proof.get("partition")!="system_ext_b"
        or not all(isinstance(x,dict) for x in (ref,source,stock,scope))):
        return False,("imu_init_rc_independent_b_proof_schema_mismatch",)
    cap=ref.get("bounded_read_cap_bytes")
    if (ref.get("kind")!="manual_readback_20261218_system_ext_b_base_not_merged"
        or ref.get("exact_named_member_only") is not True or ref.get("content_exported") is not False
        or ref.get("reread_when_recording_proof") is not False
        or type(cap) is not int or not n<=cap<=65536
        or ref.get("identity")!={"regular":True,"bytes":n,"sha256":h,**file_meta}
        or source!={"artifact":_recorded_name(asset),"receipt":_recorded_name(rec),"receipt_sha256":source_pin,
                    "bytes":n,"sha256":h,"readback_used_as_input":False}
        or stock.get("image_sha256_from_project_pin")!="ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b"
        or stock.get("exact_named_member_present") is not False or stock.get("stock_relative_operation")!="add"
        or scope.get("file_type_mode_owner_length_and_contents_sha256_only") is not True
        or any(scope.get(k) is not False for k in ("xattrs_or_policy_examined","whole_image_verified",
                                                  "image_created","device_access","deployment_eligible"))):
        return False,("imu_init_rc_independent_b_proof_identity_mismatch",)
    got_n,got_h,_=_opaque_read(root,asset,ARTIFACT_MAX,exact_size=n)
    return (True,()) if (got_n,got_h)==(n,h) else (False,("source_artifact_identity_mismatch",))


def _ordinary_source(root,row,target):
    """Known ordinary adapter only; do not accept an arbitrary producer or private locator."""
    if row.get("source_product_binding_required") is True:
        if row.get("source_product") is not None or row.get("source_receipt") is not None:
            return False,("private_locator_not_allowed_in_manifest",)
        return False,("private_member_requires_separate_authorized_adapter",)
    asset,rec=row.get("source_product"),row.get("source_receipt")
    if not isinstance(asset,str) or not isinstance(rec,str):
        return False,("source_product_or_receipt_missing",)
    if target=="etc/init/vrx-meta-imu-service.rc":
        try:
            return _imu_init_rc_source(root,row,asset,rec)
        except (InvalidInput,OSError,ValueError,UnicodeError):
            return False,("ordinary_source_unavailable_or_invalid",)
    if target=="bin/vrx-meta-imu-service":
        try:
            return _imu_service_source(root,row,asset,rec)
        except (InvalidInput,OSError,ValueError,UnicodeError):
            return False,("ordinary_source_unavailable_or_invalid",)
    if row.get("source_runner")=="src/system_ext/build_controller_scaffold.py" and target=="bin/vrx-controller-scaffold":
        try:
            return _controller_source(root,row,asset,rec)
        except (InvalidInput,OSError,ValueError,UnicodeError):
            return False,("ordinary_source_unavailable_or_invalid",)
    if row.get("source_runner")!=IMU_RUNNER or target!="lib64/libvrx_meta_imu.so":
        return False,("no_reviewed_source_receipt_adapter",)
    try:
        a,r = relative_parts(asset),relative_parts(rec)
        # Exact allowlist and same-run binding, not a loose filename heuristic.
        if (len(a)!=5 or a[:3]!=("out","system_recovery","imu") or a[4]!=IMU_PRODUCT
            or r!=a[:-1]+("result.json",)
            or a[3]!="library_check"):
            return False,("source_paths_not_in_reviewed_ordinary_run",)
        rec_data,rec_sha=_load(root,rec)
        size,want=_identity(row)
        if (rec_data.get("schema")!="vrx_imu_v336_build_result_v1"
            or rec_data.get("component")!="imu-v336" or rec_data.get("status")!="component_byte_match"
            or rec_data.get("artifact")!=_recorded_name(asset) or rec_data.get("bytes")!=size
            or rec_data.get("sha256")!=want or rec_data.get("exact_b") is not True
            or rec_data.get("readback_used_as_build_input") is not False
            or rec_data.get("historical_binary_used_as_build_input") is not False
            or rec_data.get("device_access") is not False
            or rec_data.get("private_calibration_used") is not False):
            return False,("source_receipt_identity_or_origin_mismatch",)
        pin=row.get("source_receipt_sha256")
        if pin is not None and pin!=rec_sha:
            return False,("source_receipt_pin_mismatch",)
        got_n,got_h,_=_opaque_read(root,asset,ARTIFACT_MAX,exact_size=size)
        if (got_n,got_h)!=(size,want):
            return False,("source_artifact_identity_mismatch",)
        return True,() if pin==rec_sha else ("source_receipt_pin_missing",)
    except (InvalidInput,OSError,ValueError,UnicodeError):
        return False,("ordinary_source_unavailable_or_invalid",)


PROFILE_MEMBER = "etc/vrx-meta-camera.profile"


PRIVATE_COMPONENTS={
    "lib64/libvrx_meta_camera_backend.so":(
        "libvrx_meta_camera_backend.so",601824,
        "a86b3c89b19dd921c1e8321cece0a8fcd5c3bffad54038f84d472d272029161e"),
    "bin/vrx-meta-camera-service":(
        "vrx-meta-camera-service",102448,
        "8abf0168258cff0da1facd7999aa4c595ac9b313a9f0d001d17c932545a55a9e"),
}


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


def _private_receipt_ok(group,data,n,h):
    if (data.get("known_B_reference_exact") is not True
        or data.get("deployment_eligible") is not False or data.get("device_operations")!=[]
        or data.get("readback_used_as_input") is not False
        or data.get("historical_binary_used_as_build_input",False) is not False):
        return False
    if group=="backend":
        steps=data.get("commands")
        if not isinstance(steps,dict):
            return False
        build,asm=steps.get("backend"),steps.get("ordinary_assembly")
        return (data.get("mode")=="full_backend" and data.get("full_backend_built") is True
                and data.get("approved_factory_header_used") is True
                and data.get("backend")=={"bytes":n,"sha256":h}
                and data.get("target_B_reference_sha256")==h
                and isinstance(build,dict) and type(build.get("exit")) is int and build["exit"]==0
                and build.get("undefined_count")==0
                and isinstance(asm,dict) and type(asm.get("exit")) is int and asm["exit"]==0)
    return (group=="service" and data.get("mode")=="standalone_service"
            and data.get("service")=={"bytes":n,"sha256":h}
            and data.get("linked_fresh_verified_B_backend") is True)


def _local_camera_bindings(project_root,manifest,request):
    """Validate only two caller-selected same-run pairs in place. Paths never leave this function."""
    state={"private_camera_binding_requested":request is not None,"private_output_opened":False}
    result={}
    issues=Counter()
    if request is None:
        return result,state,issues
    root_text, backend_run, service_run=request
    # Read no locators from the ordinary manifest. Exact known target identities are mandatory.
    rows=[]
    for key in ("changed_members","verified_separate_members"):
        group=manifest.get(key)
        if not isinstance(group,list):
            issues["private_camera_manifest_identity_unapproved"]+=1
            return result,state,issues
        rows.extend(r for r in group if isinstance(r,dict) and isinstance(r.get("path"),str)
                    and r["path"] in PRIVATE_COMPONENTS)
    try:
        if len(rows)!=2 or {r.get("path") for r in rows}!=set(PRIVATE_COMPONENTS):
            raise InvalidInput()
        for row in rows:
            _,n,h=PRIVATE_COMPONENTS[row["path"]]
            if (_identity(row)!=(n,h) or row.get("operation_against_stock") not in ("add","replace")
                or row.get("source_product_binding_required") is not True
                or row.get("source_product") is not None or row.get("source_receipt") is not None):
                raise InvalidInput()
    except InvalidInput:
        issues["private_camera_manifest_identity_unapproved"]+=1
        return result,state,issues
    pairs=[]
    try:
        if not re.fullmatch(r"backend-full-[A-Za-z0-9_-]{1,58}",backend_run) or not re.fullmatch(r"service-[A-Za-z0-9_-]{1,58}",service_run):
            raise InvalidInput()
        root=_private_normal_path(Path(root_text),True)
        project = project_root.resolve(strict=True)
        if root.is_relative_to(project):
            tag = backend_run.removeprefix("backend-full-")
            if service_run != "service-" + tag or root not in (project / "out/camera" / (prefix + tag) for prefix in ("aaquest_camera_", "stage-aaquest_camera_")):
                raise InvalidInput()
        acl_members=[]
        for run,component,target in ((backend_run,"backend","lib64/libvrx_meta_camera_backend.so"),
                                     (service_run,"service","bin/vrx-meta-camera-service")):
            run_dir=_private_normal_path(root/run,True)
            if run_dir.parent!=root:
                raise InvalidInput()
            filename,n,h=PRIVATE_COMPONENTS[target]
            rp=_private_normal_path(run_dir/"receipt.json",False)
            ap=_private_normal_path(run_dir/filename,False)
            if rp.parent!=run_dir or ap.parent!=run_dir:
                raise InvalidInput()
            acl_members.extend((run_dir,rp,ap))
            pairs.append((component,target,rp.relative_to(root).as_posix(),ap.relative_to(root).as_posix(),n,h))
        _owner_acl(root,acl_members)
        for component,target,rp,ap,n,h in pairs:
            state["private_output_opened"]=True
            info,_=_load(root,rp)
            if not _private_receipt_ok(component,info,n,h):
                issues["private_camera_receipt_identity_or_origin_mismatch"]+=1
                continue
            got_n,got_h,_=_opaque_read(root,ap,ARTIFACT_MAX,exact_size=n)
            if (got_n,got_h)!=(n,h):
                issues["private_camera_artifact_identity_mismatch"]+=1
                continue
            result[target]=True
        _owner_acl(root,acl_members)
    except (PrivateDenied,PermissionError):
        result.clear()
        issues["private_camera_access_denied"]+=1
    except (InvalidInput,OSError,ValueError,TypeError,UnicodeError,subprocess.SubprocessError):
        result.clear()
        issues["private_camera_binding_unavailable_or_invalid"]+=1
    return result,state,issues


def _profile_row_ok(row):
    """This row records only non-sensitive metadata; local identities must stay local."""
    return isinstance(row, dict) and row.get("path") == PROFILE_MEMBER and all(
        type(row.get(k)) is int for k in ("expected_B_bytes", "expected_B_uid", "expected_B_gid")
    ) and row == {
        "path": PROFILE_MEMBER,
        "disposition": "verified_source_built_component_private_profile_binding_only",
        "operation_against_stock": "add", "stock_lookup_result": "absent",
        "expected_B_file_type": "regular", "expected_B_bytes": 175,
        "expected_B_mode_octal": "0644", "expected_B_uid": 0, "expected_B_gid": 0,
        "expected_B_sha256": None, "source_product_binding_required": True,
        "source_product": None, "source_receipt": None, "assembly_eligible": False,
    }


def _profile_receipt_identity(info):
    source, artifact, ref = info.get("source"), info.get("artifact"), info.get("reference")
    if (type(info.get("schema_version")) is not int or info["schema_version"] != 1
        or info.get("kind") != "vrx_camera_profile_source_build"
        or type(info.get("source_build_exit_code")) is not int or info["source_build_exit_code"] != 0
        or not all(isinstance(row, dict) for row in (source, artifact, ref))
        or source.get("from_approved_source_inputs_only") is not True
        or source.get("capture_integrity_digests_verified") != 2 or source.get("selected_JSON_records_verified") != 2
        or any(source.get(k) is not False for k in (
            "archival_V252_member_pin_verified", "used_old_image", "used_prior_profile", "used_B_as_build_input",
        ))
        or artifact.get("name") != "vrx-meta-camera.profile" or artifact.get("bytes") != 175
        or artifact.get("re_read_matches") is not True
        or ref.get("basis") != "prior_independent_pinned_2026_12_18_manual_B_exact_member_measurement"
        or ref.get("partition") != "system_ext_b" or ref.get("member") != PROFILE_MEMBER
        or ref.get("bytes") != 175 or ref.get("mode") != "0644"
        or type(ref.get("uid")) is not int or ref["uid"] != 0
        or type(ref.get("gid")) is not int or ref["gid"] != 0
        or ref.get("prior_independent_local_exact_member_measurement") is not True
        or ref.get("reread_B_this_run") is not False or ref.get("used_as_build_input") is not False):
        raise InvalidInput()
    digest = artifact.get("sha256")
    if not isinstance(digest, str) or not HEX.fullmatch(digest) or ref.get("sha256") != digest:
        raise InvalidInput()
    return digest


def _local_profile_binding(project_root, manifest, requested_dir):
    """Hash only this opted-in same-run pair; never report or stage the file."""
    if requested_dir is None:
        return False, None
    try:
        groups = ("changed_members", "stock_members", "verified_separate_members")
        rows = []
        expected_path = tuple(x.casefold() for x in relative_parts(PROFILE_MEMBER))
        for group in groups:
            listed = manifest.get(group)
            if not isinstance(listed, list):
                raise InvalidInput()
            for row in listed:
                if not isinstance(row, dict):
                    raise InvalidInput()
                if tuple(x.casefold() for x in relative_parts(row.get("path"))) == expected_path:
                    rows.append((group, row))
        if len(rows) != 1 or rows[0][0] != "verified_separate_members" or not _profile_row_ok(rows[0][1]):
            return False, "private_profile_manifest_identity_unapproved"
        root = _private_normal_path(Path(requested_dir), True)
        if root.is_relative_to(project_root.resolve(strict=True)):
            raise InvalidInput()
        receipt = _private_normal_path(root / "profile-build-receipt.json", False)
        artifact = _private_normal_path(root / "vrx-meta-camera.profile", False)
        if receipt.parent != root or artifact.parent != root:
            raise InvalidInput()
        _owner_acl(root, (receipt, artifact))
        _, receipt_digest, raw = _opaque_read(root, receipt.name, 16 * 1024, body=True)
        info = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
        if not isinstance(info, dict):
            raise InvalidInput()
        actual_expected = _profile_receipt_identity(info)
        actual_bytes, actual_digest, _ = _opaque_read(root, artifact.name, 175, exact_size=175)
        if actual_bytes != 175 or actual_digest != actual_expected:
            raise InvalidInput()
        _owner_acl(root, (receipt, artifact))
        _, current_receipt, _ = _opaque_read(root, receipt.name, 16 * 1024)
        if current_receipt != receipt_digest:
            raise InvalidInput()
        return True, None
    except (PrivateDenied, PermissionError):
        return False, "private_profile_access_denied"
    except (InvalidInput, OSError, ValueError, TypeError, UnicodeError, subprocess.SubprocessError):
        return False, "private_profile_binding_unavailable_or_invalid"


POSE_PARENT = "app/VrxPoseGatewayV7"
POSE_APK = POSE_PARENT + "/PoseGateway.apk"
POSE_PREBUILT_BYTES = 1_213_002
POSE_PREBUILT_BIND_OPTION = "--bind-existing-pose-prebuilt"
POSE_PREBUILT_SOURCE_SUFFIX = (
    "offline_vrx_controller_pose_gateway_v32_20261217/candidate.v32-ring-window/pose-gateway.apk"
)
POSE_PREBUILT_SHA256 = "7355d76c25c7eb1a8ab3d4d0c755ad5c9e6d89dfded32b4e2451fab5cdb2f717"
POSE_PREBUILT_PROOF = "tests/package_validation/system_ext_b_pose_gateway_prebuilt_identity_receipt.json"
POSE_PREBUILT_PROOF_SHA256 = "532c42f081786e9099d6ea42587753852b5f685191f61ce9fd371c699cdeeee3"
POSE_PREBUILT_TARGET_STAT_PROOF = "tests/package_validation/system_ext_b_pose_gateway_b_target_stat_receipt.json"
POSE_PREBUILT_TARGET_STAT_PROOF_SHA256 = "d1c9d108648731f35145fdc1a3f8a94693b6571baeb174c31d66976b3c4c7ad5"
POSE_PREBUILT_TARGET_METADATA = {"type": "regular", "mode": "0644", "uid": 0, "gid": 0, "nlink": 1}
POSE_REFERENCE_RECEIPT = "tests/package_validation/readback_b_base_receipt.json"
POSE_REFERENCE_SHA256 = "2d9cf3c3902990453d10e971cd0d57962699e42111e01646372b5fda5c9618de"


def _pose_prebuilt_identity_matched(root):
    """Validate the separately checked prebuilt identity receipt, never open the APK."""
    proof, sha = _load(root, POSE_PREBUILT_PROOF)
    return (
        sha == POSE_PREBUILT_PROOF_SHA256
        and proof.get("class") == "system_ext_b_authorized_existing_prebuilt_identity"
        and proof.get("member_path") == POSE_APK
        and proof.get("source_role") == "separately_sourced_existing_local_prebuilt_only"
        and proof.get("historical_artifact_identity") == POSE_PREBUILT_SOURCE_SUFFIX
        and type(proof.get("bytes")) is int and proof["bytes"] == POSE_PREBUILT_BYTES
        and proof.get("sha256") == POSE_PREBUILT_SHA256
        and all(proof.get(k) is True for k in (
            "regular_file_observed", "before_after_file_stat_stable",
            "verified_by_separate_read_only_host_identity_check",
            "matches_existing_B_single_member_identity",
        ))
        and all(proof.get(k) is False for k in (
            "readback_reopened_this_check", "readback_used_as_build_input",
            "source_built_this_check", "modified_or_resigned", "artifact_staged",
            "writer_authorized",
        ))
    )


def _pose_prebuilt_target_metadata_matched(root: Path) -> bool:
    """Validate independent ordinary B-file stat evidence without reopening B."""
    proof, sha = _load(root, POSE_PREBUILT_TARGET_STAT_PROOF)
    if (sha != POSE_PREBUILT_TARGET_STAT_PROOF_SHA256 or type(proof.get("schema_version")) is not int
            or proof["schema_version"] != 1 or proof.get("class") != "system_ext_b_pose_gateway_independent_target_stat"
            or proof.get("member_path") != POSE_APK):
        return False
    metadata = proof.get("metadata")
    if (not isinstance(metadata, dict) or metadata != POSE_PREBUILT_TARGET_METADATA
            or any(type(metadata.get(name)) is not int for name in ("uid", "gid", "nlink"))):
        return False
    identity, identity_pin = _load(root, POSE_REFERENCE_RECEIPT)
    if (identity_pin != POSE_REFERENCE_SHA256 or identity.get("evidence_type")
            != "manual_readback_regular_b_base_logical_hashes_not_merged_runtime"
            or identity.get("independent_fastbootd_slot") != "_b"
            or type(identity.get("metadata_index")) is not int or identity["metadata_index"] != 1):
        return False
    b = identity["partitions"]["system_ext_b"]
    if proof.get("reference") != {
        "identity_receipt": POSE_REFERENCE_RECEIPT,
        "identity_receipt_sha256": POSE_REFERENCE_SHA256,
        "partition": "system_ext_b",
        "slot": "_b",
        "metadata_index": 1,
        "logical_bytes": b["logical_bytes"],
        "base_sha256": b["base_sha256"],
        "approved_metadata_tables_sha256": identity["approved_metadata_tables_sha256"],
    } or type(proof["reference"]["metadata_index"]) is not int:
        return False
    observation = proof.get("observation")
    if not isinstance(observation, dict):
        return False
    return (
        observation.get("independent_owner_authorized_exact_named_member_stat") is True
        and all(type(observation.get(key)) is int and observation[key] == expected for key, expected in (
            ("exit_code", 0), ("filesystem_metadata_bytes_read", 197908),
            ("byte_cap", 8388608), ("member_body_bytes_read", 0),
        ))
        and all(observation.get(key) is False for key in (
            "member_content_hash_computed", "extended_attributes_read",
            "readback_used_as_build_input", "image_written", "device_accessed",
        ))
    )


def _pose_prebuilt_local_path(requested_file: str) -> Path:
    """Accept only the historical local output name, never a reference or APK bundle."""
    if os.name != "nt" or not re.fullmatch(r"[A-Za-z]:\\[^<>:\"|?*\x00-\x1f]+", requested_file):
        raise InvalidInput()
    names = requested_file[3:].replace("/", "\\").split("\\")
    if any(not name or name in (".", "..") or name.endswith((".", " "))
           or name.split(".", 1)[0].upper() in RESERVED for name in names):
        raise InvalidInput()
    suffix = relative_parts(POSE_PREBUILT_SOURCE_SUFFIX)
    if tuple(name.casefold() for name in names[-len(suffix):]) != suffix:
        raise InvalidInput()
    path = Path(requested_file)
    if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:  # DRIVE_FIXED
        raise InvalidInput()
    return path


def _pose_prebuilt_file_stat(path: Path) -> os.stat_result:
    """Stat exactly the nominated file and its ancestors without accepting reparse traversal."""
    for part in (*reversed(path.parents), path):
        result = part.lstat()
        if (stat.S_ISLNK(result.st_mode) or getattr(result, "st_file_attributes", 0) & 0x400
                or (part != path and not stat.S_ISDIR(result.st_mode))):
            raise InvalidInput()
    if (not stat.S_ISREG(result.st_mode) or result.st_nlink != 1 or not result.st_ino
            or result.st_size != POSE_PREBUILT_BYTES):
        raise InvalidInput()
    return result


def _pose_prebuilt_stat_stamp(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, getattr(info, "st_file_attributes", 0))


@contextmanager
def _open_pose_prebuilt_for_hash(path: Path) -> Iterator[BinaryIO]:
    """Use a read-only handle, disallow write/delete sharing and verify its real pathname."""
    import msvcrt

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = api.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    close_file = api.CloseHandle
    close_file.argtypes = (wintypes.HANDLE,)
    close_file.restype = wintypes.BOOL
    attributes = api.GetFileInformationByHandleEx
    attributes.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    attributes.restype = wintypes.BOOL
    final_name = api.GetFinalPathNameByHandleW
    final_name.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    final_name.restype = wintypes.DWORD

    generic_read, file_share_read, open_existing = 0x80000000, 1, 3
    open_reparse_point, flag_sequential_scan = 0x00200000, 0x08000000
    handle = open_file(str(path), generic_read, file_share_read, None, open_existing,
                       open_reparse_point | flag_sequential_scan, None)
    if handle == ctypes.c_void_p(-1).value:
        if ctypes.get_last_error() == 5:  # ERROR_ACCESS_DENIED
            raise PermissionError()
        raise InvalidInput()
    try:
        attribute_tag_info = (wintypes.DWORD * 2)()
        if (not attributes(handle, 9, ctypes.byref(attribute_tag_info), ctypes.sizeof(attribute_tag_info))
                or attribute_tag_info[0] & 0x400):  # FileAttributeTagInfo; reparse bit
            raise InvalidInput()
        final = ctypes.create_unicode_buffer(32768)
        length = final_name(handle, final, len(final), 0)
        if (not 0 < length < len(final)
                or os.path.normcase(final.value.removeprefix("\\\\?\\")) != os.path.normcase(str(path))):
            raise InvalidInput()
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close_file(handle)
        raise
    try:
        stream = os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise
    with stream:
        yield stream


def _local_pose_prebuilt_binding(
    requested_file: str | None, identity_verified: bool,
) -> tuple[bool, str | None]:
    """Hash exactly the opt-in prebuilt without reporting the file path or changing it."""
    if requested_file is None:
        return False, "pose_gateway_prebuilt_local_binding_required"
    if not identity_verified:
        return False, "pose_gateway_prebuilt_binding_identity_unapproved"
    try:
        path = _pose_prebuilt_local_path(requested_file)
        snapshot = _pose_prebuilt_stat_stamp(_pose_prebuilt_file_stat(path))
        digest = hashlib.sha256()
        with _open_pose_prebuilt_for_hash(path) as stream:
            if (snapshot != _pose_prebuilt_stat_stamp(os.fstat(stream.fileno()))
                    or snapshot != _pose_prebuilt_stat_stamp(_pose_prebuilt_file_stat(path))):
                raise InvalidInput()
            remaining = POSE_PREBUILT_BYTES
            while remaining:
                chunk = stream.read(min(remaining, 65536))
                if not chunk:
                    raise InvalidInput()
                digest.update(chunk)
                remaining -= len(chunk)
            if (snapshot != _pose_prebuilt_stat_stamp(os.fstat(stream.fileno()))
                    or snapshot != _pose_prebuilt_stat_stamp(_pose_prebuilt_file_stat(path))):
                raise InvalidInput()
        if digest.hexdigest() != POSE_PREBUILT_SHA256:
            return False, "pose_gateway_prebuilt_local_identity_mismatch"
        return True, None
    except PermissionError:
        return False, "pose_gateway_prebuilt_local_access_denied"
    except (InvalidInput, OSError, TypeError, ValueError):
        return False, "pose_gateway_prebuilt_local_unavailable_or_invalid"


def _retained_pose_parent(root, manifest):
    """Require the exact prebuilt as the one child of the independently observed parent."""
    parent = POSE_PARENT
    apk = POSE_APK
    proof_rel = "tests/package_validation/system_ext_b_pose_parent_receipt.json"
    proof_sha = "6012271c0f125538e88a0f9e86cce4f98d1b0bf9d7f0ef44d8ac82017adf70b2"
    b_rel = "tests/package_validation/readback_b_base_receipt.json"
    b_sha = "2d9cf3c3902990453d10e971cd0d57962699e42111e01646372b5fda5c9618de"
    variant = manifest.get("target_variant")
    if not isinstance(variant, dict) or any(variant.get(k) is not True for k in (
        "all_other_reference_members_required", "compare_expected_content_and_structure",
        "compare_expected_normal_metadata", "original_B_full_image_sha256_is_not_acceptance_for_this_variant",
    )) or variant.get("excluded_target_members") != []:
        return "invalid_pose_gateway_retention_target"
    prebuilt = variant.get("required_existing_pose_prebuilt")
    if not isinstance(prebuilt, dict) or prebuilt != {
        "path": apk,
        "kind": "single_existing_prebuilt_regular_apk",
        "operation_against_stock": "add",
        "stock_precondition": "parent_absent_in_pinned_stock",
        "required_new_target_presence": "present",
        "input_role": "separately_sourced_existing_prebuilt_only",
        "expected_B_bytes": POSE_PREBUILT_BYTES,
        "expected_B_sha256": POSE_PREBUILT_SHA256,
        "prebuilt_identity_receipt": POSE_PREBUILT_PROOF,
        "prebuilt_identity_receipt_sha256": POSE_PREBUILT_PROOF_SHA256,
        "source_built": False,
        "readback_used_as_build_input": False,
        "apk_modified_or_resigned": False,
        "staged": False,
        "local_input_revalidation_before_writer_required": True,
        "local_input_binding_option": POSE_PREBUILT_BIND_OPTION,
        "local_input_historical_suffix": POSE_PREBUILT_SOURCE_SUFFIX,
        "ordinary_B_file_metadata": POSE_PREBUILT_TARGET_METADATA,
        "ordinary_file_metadata_receipt": POSE_PREBUILT_TARGET_STAT_PROOF,
        "ordinary_file_metadata_receipt_sha256": POSE_PREBUILT_TARGET_STAT_PROOF_SHA256,
        "ordinary_file_metadata_proof_complete": True,
    } or type(prebuilt["expected_B_bytes"]) is not int or any(prebuilt[k] is not False for k in (
        "source_built", "readback_used_as_build_input", "apk_modified_or_resigned", "staged",
    )) or prebuilt["local_input_revalidation_before_writer_required"] is not True or (
        prebuilt["ordinary_file_metadata_proof_complete"] is not True
        or any(type(prebuilt["ordinary_B_file_metadata"][name]) is not int for name in ("uid", "gid", "nlink"))
    ):
        return "invalid_exact_pose_gateway_prebuilt_rule"
    row = variant.get("retained_parent_directory")
    if not isinstance(row, dict) or any(type(row.get(k)) is not int for k in (
        "uid", "gid", "expected_immediate_entries",
    )) or row != {
        "path": parent, "kind": "directory", "operation_against_stock": "add_directory_with_required_prebuilt_child",
        "mode": "0755", "uid": 0, "gid": 0, "expected_immediate_entries": 1,
        "proof_receipt": proof_rel, "proof_receipt_sha256": proof_sha,
    }:
        return "retained_pose_parent_not_bound"
    # The APK is handled only by its dedicated prebuilt rule, not a source row.
    # Reject overlapping ordinary member operations and aliases in this branch.
    branch = tuple(part.casefold() for part in relative_parts(parent))
    for group in ("changed_members", "stock_members", "verified_separate_members"):
        rows = manifest.get(group)
        if not isinstance(rows, list):
            return "invalid_pose_parent_operation_inventory"
        for member in rows:
            if not isinstance(member, dict):
                return "invalid_pose_parent_operation_inventory"
            parts = tuple(part.casefold() for part in relative_parts(member.get("path")))
            if branch[:len(parts)] == parts or parts[:len(branch)] == branch:
                return "pose_parent_or_prebuilt_leaf_operation_conflict"
    proof, actual = _load(root, proof_rel)
    identity, actual_b = _load(root, b_rel)
    if actual != proof_sha or actual_b != b_sha:
        return "retained_pose_parent_receipt_invalid"
    stock = manifest["stock_baseline"]
    b = identity["partitions"]["system_ext_b"]
    if (proof.get("schema_version") != 1 or proof.get("class") != "system_ext_b_apk_exclusion_parent"
        or proof.get("parent_path") != "/" + parent or proof.get("excluded_path") != "/" + apk
        or proof.get("stock") != {
            "source_identity_lock": STOCK_LOCK, "sha256": stock["sha256"], "bytes": stock["bytes"], "present": False,
        }
        or identity.get("evidence_type") != "manual_readback_regular_b_base_logical_hashes_not_merged_runtime"
        or identity.get("independent_fastbootd_slot") != "_b" or identity.get("metadata_index") != 1
        or proof.get("B_base") != {
            "basis": "2026-12-18 manual SYSTEM_EXT_B base", "identity_receipt": b_rel,
            "identity_receipt_sha256": b_sha, "base_sha256": b["base_sha256"], "logical_bytes": b["logical_bytes"],
            "approved_metadata_tables_sha256": identity["approved_metadata_tables_sha256"],
            "metadata_index": 1, "slot": "_b", "present": True, "type": "directory",
            "mode": row["mode"], "uid": row["uid"], "gid": row["gid"],
            "immediate_entries": {
                "depth": 1, "dot_entries_excluded": True, "entry_count": 1,
                "excluded_path_present": True, "other_sibling_count": 0,
            },
        }
        or proof.get("target") != {
            "parent_action": "add_empty_directory",
            "expected_immediate_entries": 0, "excludes_only_exact_apk": True,
        }):
        return "retained_pose_parent_receipt_invalid"
    evidence = proof["verification"]
    if (evidence.get("source_anchors_stable") is not True
        or evidence.get("member_body_bytes_read") != 0
        or any(evidence.get(k) is not False for k in (
            "member_sha256_computed", "recursive", "other_entry_names_recorded", "image_written", "device_accessed",
        ))):
        return "retained_pose_parent_receipt_invalid"
    return None


def audit(root, manifest, private_request=None, profile_request=None, pose_request=None):
    private_bindings,state,private_issues=_local_camera_bindings(root,manifest,private_request)
    issues=Counter(private_issues)
    profile_bound, profile_issue = _local_profile_binding(root, manifest, profile_request)
    if profile_issue is not None:
        issues[profile_issue] += 1
    if (manifest.get("schema_version")!=1 or manifest.get("partition")!="system_ext_b"
        or manifest.get("readback_role")!="comparison_only"
        or not isinstance(manifest.get("historical_parent_provenance"),dict)
        or manifest["historical_parent_provenance"].get("allowed_as_build_input") is not False):
        issues["invalid_manifest_origin_or_schema"]+=1
    for field,code in (("complete_tree_delta","complete_stock_tree_delta_unproved"),
                       ("assembly_allowed","manifest_explicitly_holds_assembly")):
        if manifest.get(field) is not True:
            issues[code]+=1
    if manifest.get("payloads_staged") is not False or manifest.get("image_generated") is not False:
        issues["manifest_is_not_a_pre_staging_plan"]+=1
    for field in ("required_before_assembly","observed_members_not_ready_for_staging"):
        if manifest.get(field)!=[]:
            issues["unresolved_manifest_requirements"]+=1
    # A distinct source tree-delta verifier/consumer has not yet been reviewed.
    # This audit cannot use boolean edits as a substitute for that prerequisite.
    issues["reviewed_stock_tree_operation_proof_consumer_not_implemented"]+=1
    try:
        if not _baseline(root,manifest): issues["stock_baseline_not_bound_to_lock"]+=1
    except (InvalidInput,OSError,ValueError,UnicodeError):
        issues["stock_baseline_lock_unavailable_or_invalid"]+=1
    try:
        pose_parent_issue = _retained_pose_parent(root, manifest)
    except (InvalidInput, OSError, ValueError, TypeError, KeyError, AttributeError):
        pose_parent_issue = "retained_pose_parent_receipt_invalid"
    if pose_parent_issue is not None:
        issues[pose_parent_issue] += 1
    try:
        pose_prebuilt_matched = pose_parent_issue is None and _pose_prebuilt_identity_matched(root)
    except (InvalidInput, OSError, ValueError, TypeError, KeyError, UnicodeError):
        pose_prebuilt_matched = False
    if not pose_prebuilt_matched:
        issues["pose_gateway_prebuilt_identity_unverified"] += 1
    pose_bound, pose_binding_issue = _local_pose_prebuilt_binding(pose_request, pose_prebuilt_matched)
    if pose_binding_issue is not None:
        issues[pose_binding_issue] += 1
    # The fixed B ordinary stat receipt is independent of the optional local input check.
    try:
        pose_target_metadata_bound = pose_parent_issue is None and _pose_prebuilt_target_metadata_matched(root)
    except (InvalidInput, OSError, ValueError, TypeError, KeyError, AttributeError):
        pose_target_metadata_bound = False
    if not pose_target_metadata_bound:
        issues["pose_gateway_prebuilt_target_file_metadata_required"] += 1
    rows=0
    locations=set()
    valid_sources=0
    for group in ("changed_members","stock_members","verified_separate_members"):
        items=manifest.get(group)
        if not isinstance(items,list):
            issues["malformed_member_group"]+=1
            continue
        for row in items:
            rows+=1
            try:
                if not isinstance(row,dict):raise InvalidInput()
                target=row.get("path")
                part=tuple(x.casefold() for x in relative_parts(target))
                if part in locations:
                    issues["duplicate_target_path"]+=1
                    continue
                locations.add(part)
                op=row.get("operation_against_stock")
                if group=="stock_members":
                    if row.get("disposition")!="keep_stock_unchanged" or op not in (None,"keep"):
                        issues["invalid_stock_keep_operation"]+=1
                    _identity(row)
                    continue
                if target == PROFILE_MEMBER:
                    if group != "verified_separate_members" or not _profile_row_ok(row):
                        issues["private_profile_manifest_identity_unapproved"] += 1
                    elif not profile_bound and profile_issue is None:
                        issues["private_profile_local_binding_required"] += 1
                    continue
                if op not in ("add","replace","delete"):
                    issues["stock_relative_operation_unproved"]+=1
                if op=="delete":
                    if any(row.get(k) is not None for k in ("source_product","source_receipt","expected_B_sha256","expected_B_bytes")):
                        issues["delete_has_payload_or_target_identity"]+=1
                    continue
                _identity(row)
                if target in private_bindings:
                    continue
                good,source_issues=_ordinary_source(root,row,target)
                valid_sources+=int(good)
                issues.update(source_issues)
            except (InvalidInput,TypeError,ValueError):
                issues["unsafe_or_invalid_member"]+=1
    if any(part[:i] in locations for part in locations for i in range(1,len(part))):
        issues["file_directory_target_collision"]+=1
    if not rows: issues["no_members"]+=1
    return {"status":"incomplete_staging_plan" if issues else "staging_evidence_ready",
            "member_count":rows,"ordinary_source_artifacts_bound":valid_sources,
            "private_camera_artifacts_bound":len(private_bindings)+int(profile_bound),
            "private_camera_profile_bound":profile_bound,
            "all_source_artifacts_bound":valid_sources+len(private_bindings)+int(profile_bound),
            "retained_pose_parent_directory_bound":pose_parent_issue is None,
            "pose_gateway_prebuilt_identity_matched":pose_prebuilt_matched,
            "authorized_existing_prebuilts_matched":int(pose_prebuilt_matched),
            "pose_gateway_prebuilt_source_built":False,
            "pose_gateway_prebuilt_live_binding_requested":pose_request is not None,
            "pose_gateway_prebuilt_live_binding_verified":pose_bound,
            "pose_gateway_prebuilt_target_file_metadata_bound":pose_target_metadata_bound,
            "authorized_existing_prebuilts_bound":int(pose_bound),
            "blockers":dict(sorted(issues.items())),"writer_authorized":False,
            "destination_created":False,"image_created":False,"device_access":False,
            "readback_opened":False,"stock_image_opened":False,**state}


def main():
    args=sys.argv[1:]
    private = None
    private_profile = None
    pose_file = None
    options = {"--bind-private-camera": 3, "--bind-private-camera-profile": 1, POSE_PREBUILT_BIND_OPTION: 1}
    seen = set()
    while args:
        option = args[0]
        count = options.get(option, 0)
        if not count or option in seen or len(args) <= count or any(a.startswith("--") for a in args[1:1+count]):
            print(json.dumps({"status":"invalid_staging_audit_options","writer_authorized":False,"destination_created":False}))
            return 2
        seen.add(option)
        if option == "--bind-private-camera":
            private = args[1:1+count]
        elif option == "--bind-private-camera-profile":
            private_profile = args[1]
        else:
            pose_file = args[1]
        args = args[count+1:]
    try:
        manifest,_=_load(ROOT,MANIFEST)
        report=audit(ROOT,manifest,private,private_profile,pose_file)
    except (InvalidInput,OSError,ValueError,UnicodeError):
        print(json.dumps({"status":"manifest_unavailable_or_invalid","writer_authorized":False,"destination_created":False}))
        return 2
    print(json.dumps(report))
    return 1 if report["blockers"] else 0


if __name__=="__main__":
    raise SystemExit(main())
