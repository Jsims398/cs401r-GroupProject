#!/usr/bin/env python3
"""Download the public DxAI datasets into data/<source>/, in the layout ml/dxai expects.

Design: docs/architecture.md §4.1. Standard library only; run from the repo root:

    python scripts/fetch_public_datasets.py                 # every automatic source
    python scripts/fetch_public_datasets.py ear_ocasd       # just one
    python scripts/fetch_public_datasets.py --list          # show sources and status

Each finished source gets data/<source>/_source.json (origin, archive SHA-256, licence
pointer, retrieval time). scripts/upload-datasets.sh turns that into the S3 manifest.

Some sources cannot be fetched by a script:
  ear_chile    figshare answers scripts with a browser check. Download the file in a
               browser and put it in data/_downloads/ear_chile/ (any name), then re-run.
  icbhi_2017   the official site's TLS certificate has expired (checked 2026-12-04).
               Either pass --allow-expired-cert icbhi_2017 (downloads without verifying
               the certificate; recorded as tls_verified=false), or download it in a
               browser into data/_downloads/icbhi_2017/ and re-run.
  yaseen_2018  optional (design Q6). Mendeley has no stable download URL; put the zip in
               data/_downloads/yaseen_2018/ and run with yaseen_2018 named explicitly.

Downloads resume after an interruption. Archives are deleted after extraction unless
--keep-archives is given; their SHA-256 is kept in _source.json.
"""

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

USER_AGENT = "dxai-dataset-fetch/1.0"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"}
CHUNK = 1024 * 1024


# ── Sources ──────────────────────────────────────────────────────────────────
# "urls": archive name -> URL. Empty for manual-only sources.
# "manual": instructions shown when the archive must be placed by hand.
SOURCES = {
    "challenge-2016": {
        "modality": "heart",
        "origin": "https://physionet.org/content/challenge-2016/1.0.0/",
        "license": "Open Data Commons Attribution License v1.0 (see origin page)",
        "urls": {"challenge-2016.zip": "https://physionet.org/static/published-projects/challenge-2016/"
                 "classification-of-heart-sound-recordings-the-physionetcomputing-in-cardiology-challenge-2016-1.0.0.zip"},
    },
    "circor_2022": {
        "modality": "heart",
        "origin": "https://physionet.org/content/circor-heart-sound/1.0.3/",
        "license": "Open Data Commons Attribution License v1.0 (see origin page)",
        "urls": {"circor_2022.zip": "https://physionet.org/static/published-projects/circor-heart-sound/"
                 "the-circor-digiscope-phonocardiogram-dataset-1.0.3.zip"},
    },
    "icbhi_2017": {
        "modality": "lung",
        "origin": "https://bhichallenge.med.auth.gr/ICBHI_2017_Challenge",
        "license": "see origin page",
        "urls": {"icbhi_2017.zip": "https://bhichallenge.med.auth.gr/sites/default/files/"
                 "ICBHI_final_database/ICBHI_final_database.zip"},
        "manual": "Download ICBHI_final_database.zip from the origin page (or the Kaggle "
                  "'respiratory-sound-database' archive) into data/_downloads/icbhi_2017/.",
    },
    "ear_chile": {
        "modality": "ear",
        "origin": "https://figshare.com/ndownloader/files/21793293",
        "license": "see origin page",
        "urls": {},  # figshare blocks non-browser clients
        "manual": "Open https://figshare.com/ndownloader/files/21793293 in a browser and save "
                  "the file (a RAR archive, ~10 MB) into data/_downloads/ear_chile/.",
    },
    "ear_ocasd": {
        "modality": "ear",
        "origin": "https://github.com/anas2908/Sumotosima",
        "license": "see origin repository",
        "urls": {"ear_ocasd.zip": "https://github.com/anas2908/Sumotosima/raw/main/Sumotosima%20Data.zip"},
    },
    "ham10000": {
        "modality": "skin",
        "origin": "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/DBW86T",
        "license": "see origin page (Harvard Dataverse terms)",
        # Dataverse file IDs, checked 2026-12-04 by the served filename. ml/dxai/skin.py has
        # these swapped (it treats 3172585 as the metadata).
        "urls": {
            "HAM10000_metadata.tab": "https://dataverse.harvard.edu/api/access/datafile/3172582",
            "HAM10000_images_part_1.zip": "https://dataverse.harvard.edu/api/access/datafile/3172585",
            "HAM10000_images_part_2.zip": "https://dataverse.harvard.edu/api/access/datafile/3172584",
        },
    },
    "yaseen_2018": {
        "modality": "heart",
        "origin": "https://data.mendeley.com/datasets/jbtmkx33t8/3",
        "license": "see origin page",
        "urls": {},
        "optional": True,
        "manual": "Click 'Download All' on the origin page and put the zip into "
                  "data/_downloads/yaseen_2018/.",
    },
}


# ── Helpers ──────────────────────────────────────────────────────────────────

def log(msg):
    print(msg, flush=True)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def tls_context(insecure=False):
    """Verified TLS context. Prefers Mozilla's CA bundle (certifi) when installed: on some
    Windows machines the system store holds an expired Let's Encrypt intermediate, and Python
    then rejects valid sites such as physionet.org. Verification stays on either way."""
    if insecure:
        return ssl._create_unverified_context()
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def download(url, dest, insecure=False, retries=8):
    """Download url to dest, resuming a partial file. Never logs the final (signed) URL."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    ctx = tls_context(insecure)
    for attempt in range(1, retries + 1):
        have = part.stat().st_size if part.exists() else 0
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        if have:
            req.add_header("Range", f"bytes={have}-")
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=120) as resp:
                if have and resp.status != 206:      # server ignored Range: start over
                    have = 0
                    part.unlink(missing_ok=True)
                total = resp.headers.get("Content-Length")
                total = int(total) + have if total else None
                done, last = have, 0.0
                with open(part, "ab" if have else "wb") as out:
                    while chunk := resp.read(CHUNK):
                        out.write(chunk)
                        done += len(chunk)
                        if time.time() - last > 5:
                            pct = f" {100 * done // total}%" if total else ""
                            log(f"    {dest.name}: {done // 2**20} MB{pct}")
                            last = time.time()
            part.replace(dest)
            return
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404):
                raise
            if isinstance(getattr(e, "reason", e), ssl.SSLCertVerificationError):
                raise                      # retrying will not fix a certificate
            log(f"    attempt {attempt}/{retries} failed: {e}")
            time.sleep(min(60, 5 * attempt))
    raise RuntimeError(f"download failed after {retries} attempts: {dest.name}")


def strip_top(name):
    """'top/a/b.wav' -> 'a/b.wav' (zip archives wrap everything in one folder)."""
    parts = name.split("/", 1)
    return parts[1] if len(parts) == 2 else ""


def safe_join(root, rel):
    """Join and refuse paths that escape root (zip-slip)."""
    out = (root / rel).resolve()
    if not str(out).startswith(str(root.resolve())):
        raise ValueError(f"unsafe path in archive: {rel}")
    return out


def extract_zip(zip_path, dest, member_map):
    """Extract members; member_map(name) -> relative output path or None to skip."""
    n = 0
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = member_map(info.filename)
            if not rel:
                continue
            out = safe_join(dest, rel)
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK)
            n += 1
    return n


def find_7z():
    for cand in (shutil.which("7z"), r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
        if cand and Path(cand).exists():
            return cand
    return None


def promote(tmp_dest, dest, attempts=10):
    """Move the finished tmp folder into place. On Windows, antivirus or editor file watchers
    briefly hold freshly written files open, so a folder rename can fail with 'Access is
    denied'; retry, then fall back to moving the top-level entries one by one."""
    shutil.rmtree(dest, ignore_errors=True)
    for i in range(attempts):
        try:
            tmp_dest.replace(dest)
            return
        except PermissionError:
            time.sleep(2 + i)
    dest.mkdir(parents=True, exist_ok=True)
    for child in list(tmp_dest.iterdir()):
        for i in range(attempts):
            try:
                shutil.move(str(child), str(dest / child.name))
                break
            except PermissionError:
                if i == attempts - 1:
                    raise
                time.sleep(2 + i)
    tmp_dest.rmdir()


def count_files(root, exts=None):
    return sum(1 for p in root.rglob("*") if p.is_file() and (exts is None or p.suffix.lower() in exts))


# ── Per-source extraction (layouts match ml/dxai loaders) ────────────────────

def build_challenge_2016(archives, dest):
    # Loader: challenge-2016/training-{a..f}/{*.wav,*.hea,REFERENCE.csv}
    extract_zip(archives["challenge-2016.zip"], dest, strip_top)
    missing = [sf for sf in "abcdef" if not (dest / f"training-{sf}" / "REFERENCE.csv").exists()]
    if missing:
        raise RuntimeError(f"unexpected layout, top level is {sorted(p.name for p in dest.iterdir())}")
    return count_files(dest, {".wav"})


def build_circor_2022(archives, dest):
    # Loader: circor_2022/training_data.csv + circor_2022/training_data/*.wav
    extract_zip(archives["circor_2022.zip"], dest, strip_top)
    if not (dest / "training_data.csv").exists() or not (dest / "training_data").is_dir():
        raise RuntimeError(f"unexpected layout, top level is {sorted(p.name for p in dest.iterdir())}")
    return count_files(dest / "training_data", {".wav"})


def build_icbhi_2017(archives, dest):
    # Loader: icbhi_2017/audio_and_txt_files/{*.wav,*.txt}. Accepts the official zip
    # (ICBHI_final_database/*) or the Kaggle zip (…/audio_and_txt_files/*, patient_diagnosis.csv).
    (zip_path,) = archives.values()

    def mapping(name):
        base = name.rsplit("/", 1)[-1]
        if not base:
            return None
        if base.lower().endswith((".wav", ".txt")) and base[:3].isdigit():
            return f"audio_and_txt_files/{base}"
        return base                      # diagnosis/demographic files at top level
    extract_zip(zip_path, dest, mapping)
    n = count_files(dest / "audio_and_txt_files", {".wav"})
    if n == 0:
        raise RuntimeError("no recordings found in the ICBHI archive")
    return n


def build_ear_ocasd(archives, dest):
    # Same as ear.download_ocasd_data: images only, "Sumotosima Data/<Class>/<img>" -> "<Class>/<img>"
    def mapping(name):
        parts = name.split("/")
        if len(parts) < 3 or Path(name).suffix.lower() not in IMAGE_EXTS:
            return None
        return f"{parts[-2]}/{parts[-1]}"
    extract_zip(archives["ear_ocasd.zip"], dest, mapping)
    return count_files(dest, IMAGE_EXTS)


def build_ear_chile(archives, dest):
    # Same result as ear.download_chile_data + _flatten_chile_dirs: one folder per class,
    # train/test splits merged (we make our own split). Needs 7-Zip for the RAR archive.
    (archive,) = archives.values()
    seven = find_7z()
    if not seven:
        raise RuntimeError("7-Zip is needed to unpack the RAR archive (winget install 7zip.7zip)")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([seven, "x", "-y", f"-o{tmp}", str(archive)], check=True, capture_output=True)
        for img in Path(tmp).rglob("*"):
            if not img.is_file() or img.suffix.lower() not in IMAGE_EXTS:
                continue
            out = dest / img.parent.name / img.name
            if out.exists():                 # same name in two splits: keep both
                out = out.with_name(f"{img.parent.parent.name}_{img.name}")
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(img), out)
    return count_files(dest, IMAGE_EXTS)


def build_ham10000(archives, dest):
    # Loader: ham10000/HAM10000_metadata.csv + ham10000/images/ISIC_*.jpg
    with open(archives["HAM10000_metadata.tab"], newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    if not rows or "image_id" not in rows[0]:
        raise RuntimeError("metadata file does not look like HAM10000_metadata")
    with open(dest / "HAM10000_metadata.csv", "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    for name in ("HAM10000_images_part_1.zip", "HAM10000_images_part_2.zip"):
        extract_zip(archives[name], dest, lambda m: f"images/{Path(m).name}"
                    if Path(m).suffix.lower() in IMAGE_EXTS else None)
    n = count_files(dest / "images", IMAGE_EXTS)
    if n < 10000:
        raise RuntimeError(f"expected 10015 images, found {n}")
    return n


def build_yaseen_2018(archives, dest):
    # Loader walks the tree for class folders N/AS/MR/MS/MVP; keep the archive layout.
    (zip_path,) = archives.values()
    extract_zip(zip_path, dest, lambda m: m)
    return count_files(dest, {".wav"})


BUILDERS = {
    "challenge-2016": build_challenge_2016,
    "circor_2022": build_circor_2022,
    "icbhi_2017": build_icbhi_2017,
    "ear_chile": build_ear_chile,
    "ear_ocasd": build_ear_ocasd,
    "ham10000": build_ham10000,
    "yaseen_2018": build_yaseen_2018,
}


# ── Main ─────────────────────────────────────────────────────────────────────

def is_done(data_dir, name):
    return (data_dir / name / "_source.json").exists()


def fetch(name, data_dir, insecure, keep_archives):
    src = SOURCES[name]
    dest = data_dir / name
    dl_dir = data_dir / "_downloads" / name
    if is_done(data_dir, name):
        log(f"[SKIP] {name}: already in {dest} (delete the folder to fetch again)")
        return True

    manual_files = sorted(p for p in dl_dir.glob("*") if p.is_file() and not p.name.endswith(".part")) \
        if dl_dir.exists() else []
    archives = {}
    tls_verified = not insecure
    if src["urls"] and not (manual_files and set(p.name for p in manual_files) - set(src["urls"])):
        log(f"[GET ] {name}")
        try:
            for fname, url in src["urls"].items():
                path = dl_dir / fname
                if not path.exists():
                    download(url, path, insecure=insecure)
                archives[fname] = path
        except Exception as e:
            log(f"[FAIL] {name}: {e}")
            if "manual" in src:
                log(f"       {src['manual']}")
            if name == "icbhi_2017" and not insecure:
                log("       Or: --allow-expired-cert icbhi_2017 (the site's certificate has expired).")
            return False
    elif manual_files:
        log(f"[USE ] {name}: {', '.join(p.name for p in manual_files)} from {dl_dir}")
        archives = {p.name: p for p in manual_files}
        tls_verified = None                 # fetched by a person, outside this script
    else:
        log(f"[WAIT] {name}: needs a manual download. {src['manual']}")
        return False

    log(f"[HASH] {name}")
    archive_info = [{"name": n, "sha256": sha256_file(p), "bytes": p.stat().st_size,
                     "url": src["urls"].get(n)} for n, p in archives.items()]

    log(f"[EXTR] {name} -> {dest}")
    tmp_dest = data_dir / f".{name}.partial"
    shutil.rmtree(tmp_dest, ignore_errors=True)
    tmp_dest.mkdir(parents=True)
    try:
        n_records = BUILDERS[name](archives, tmp_dest)
    except Exception as e:
        shutil.rmtree(tmp_dest, ignore_errors=True)
        log(f"[FAIL] {name}: {e}")
        return False

    meta = {
        "source": name,
        "modality": src["modality"],
        "origin": src["origin"],
        "license": src["license"],
        "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "retrieved_with": "scripts/fetch_public_datasets.py",
        "tls_verified": tls_verified,
        "archives": archive_info,
        "records": n_records,
    }
    # _source.json is written last, into the final folder: its presence marks a finished source.
    try:
        promote(tmp_dest, dest)
    except OSError as e:
        log(f"[FAIL] {name}: could not move {tmp_dest} to {dest}: {e}. Re-run to retry.")
        return False
    (dest / "_source.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    if not keep_archives:
        shutil.rmtree(dl_dir, ignore_errors=True)
    log(f"[DONE] {name}: {n_records} records, {count_files(dest)} files")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sources", nargs="*", help="sources to fetch (default: all non-optional)")
    ap.add_argument("--data-dir", default="data", type=Path)
    ap.add_argument("--allow-expired-cert", action="append", default=[], metavar="SOURCE",
                    help="download SOURCE without verifying its TLS certificate (recorded in _source.json)")
    ap.add_argument("--keep-archives", action="store_true")
    ap.add_argument("--list", action="store_true", help="show sources and whether they are fetched")
    args = ap.parse_args()

    if args.list:
        for name, src in SOURCES.items():
            state = "done" if is_done(args.data_dir, name) else ("manual" if not src["urls"] else "todo")
            log(f"{name:15s} {src['modality']:6s} {state:7s} {'(optional) ' if src.get('optional') else ''}{src['origin']}")
        return 0

    names = args.sources or [n for n, s in SOURCES.items() if not s.get("optional")]
    unknown = set(names + args.allow_expired_cert) - set(SOURCES)
    if unknown:
        ap.error(f"unknown source(s): {', '.join(sorted(unknown))}")

    results = {}
    for n in names:                       # one failing source must not stop the others
        try:
            results[n] = fetch(n, args.data_dir, n in args.allow_expired_cert, args.keep_archives)
        except Exception as e:
            log(f"[FAIL] {n}: {type(e).__name__}: {e}")
            results[n] = False
    log("\nSummary: " + ", ".join(f"{n}={'ok' if ok else 'not done'}" for n, ok in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
