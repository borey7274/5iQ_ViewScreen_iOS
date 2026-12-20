"""IPA Cloner for Jailbroken iOS (AppSync Unified) — clones .ipa with new Bundle ID & Display Name."""
from __future__ import annotations

import os
import plistlib
import re
import shutil
import tempfile
import zipfile
from pathlib import Path


def _find_app_dir(root: Path) -> Path | None:
    payload = root / "Payload"
    if not payload.is_dir():
        return None
    for p in payload.iterdir():
        if p.is_dir() and p.name.endswith(".app") and (p / "Info.plist").is_file():
            return p
    return None


def inspect_ipa(ipa_path: str | Path) -> dict:
    p = Path(ipa_path)
    if not p.is_file():
        return {"ok": False, "error": "IPA file not found"}
    with zipfile.ZipFile(p, "r") as zf:
        info_name = None
        for nm in zf.namelist():
            if re.match(r"^Payload/[^/]+\.app/Info\.plist$", nm):
                info_name = nm
                break
        if not info_name:
            return {"ok": False, "error": "Payload/*.app/Info.plist not found"}
        pl = plistlib.loads(zf.read(info_name))
        return {
            "ok": True,
            "bundle_id": str(pl.get("CFBundleIdentifier") or ""),
            "display_name": str(pl.get("CFBundleDisplayName") or pl.get("CFBundleName") or p.stem),
            "version": str(pl.get("CFBundleShortVersionString") or ""),
            "min_os": str(pl.get("MinimumOSVersion") or ""),
        }


def _rewrite_plist_bundle(plist_path: Path, old_bid: str, new_bid: str, new_name: str | None = None, min_os: str | None = None) -> None:
    pl = plistlib.loads(plist_path.read_bytes())
    cur_bid = str(pl.get("CFBundleIdentifier") or "")
    if cur_bid == old_bid:
        pl["CFBundleIdentifier"] = new_bid
    elif cur_bid.startswith(old_bid + "."):
        pl["CFBundleIdentifier"] = new_bid + cur_bid[len(old_bid):]
    if new_name:
        pl["CFBundleDisplayName"] = new_name
        pl["CFBundleName"] = new_name
    if min_os:
        pl["MinimumOSVersion"] = min_os
    plist_path.write_bytes(plistlib.dumps(pl, fmt=plistlib.FMT_BINARY))


def clone_ipa(
    ipa_path: str | Path,
    suffix: str = "c2",
    new_name: str | None = None,
    min_os: str | None = None,
    out_dir: str | Path | None = None,
) -> dict:
    """Clone an .ipa by rewriting CFBundleIdentifier, DisplayName, and optional MinimumOSVersion."""
    src = Path(ipa_path)
    if not src.is_file():
        return {"ok": False, "error": f"File not found: {src}"}

    clean_suf = re.sub(r"[^a-zA-Z0-9._-]", "", (suffix or "c2").strip()) or "c2"
    dest_dir = Path(out_dir) if out_dir else (Path(__file__).resolve().parent / "Cloned_IPAs")
    dest_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="iq_clone_") as td:
        tmp = Path(td)
        with zipfile.ZipFile(src, "r") as zf:
            zf.extractall(tmp)

        app_dir = _find_app_dir(tmp)
        if not app_dir:
            return {"ok": False, "error": "Invalid IPA: Payload/*.app not found"}

        main_plist = app_dir / "Info.plist"
        orig_pl = plistlib.loads(main_plist.read_bytes())
        old_bid = str(orig_pl.get("CFBundleIdentifier") or "")
        orig_name = str(orig_pl.get("CFBundleDisplayName") or orig_pl.get("CFBundleName") or src.stem)
        if not old_bid:
            return {"ok": False, "error": "CFBundleIdentifier missing in Info.plist"}

        new_bid = clean_suf if "." in clean_suf else f"{old_bid}.{clean_suf}"
        final_name = (new_name or "").strip() or f"{orig_name} {clean_suf}"
        final_min_os = (min_os or "").strip() or None

        _rewrite_plist_bundle(main_plist, old_bid, new_bid, new_name=final_name, min_os=final_min_os)

        # Update PlugIns / Extensions / Watch apps so bundle IDs don't collide
        for sub_name in ("PlugIns", "Extensions", "Watch"):
            sub_dir = app_dir / sub_name
            if sub_dir.is_dir():
                for sub_plist in sub_dir.rglob("Info.plist"):
                    try:
                        _rewrite_plist_bundle(sub_plist, old_bid, new_bid)
                    except Exception:
                        pass

        # Remove stale _CodeSignature since Info.plist changed (AppSync Unified installs unsigned)
        for sig_dir in app_dir.rglob("_CodeSignature"):
            if sig_dir.is_dir():
                shutil.rmtree(sig_dir, ignore_errors=True)

        out_path = dest_dir / f"{src.stem}_{clean_suf}.ipa"
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zout:
            for root, _, files in os.walk(tmp):
                for fn in files:
                    fp = Path(root) / fn
                    arc = fp.relative_to(tmp).as_posix()
                    zout.write(fp, arc)

    size_mb = round(out_path.stat().st_size / (1024 * 1024), 2)
    return {
        "ok": True,
        "out_path": str(out_path),
        "filename": out_path.name,
        "old_bundle_id": old_bid,
        "bundle_id": new_bid,
        "display_name": final_name,
        "size_mb": size_mb,
    }
