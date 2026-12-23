#!/usr/bin/env python3
"""Resumable streaming archive -> AVIF -> R2 page-image pipeline (#151).

For every FOIPOP release PDF: copy one PDF from the Drive archive into a spool
directory, render each page at a fixed width, encode it as AVIF, write it to R2
with put-if-absent under an immutable key, record it in a private state SQLite,
then delete the spooled PDF. Nothing is ever held for the whole corpus; the
spool holds at most ``--prefetch`` PDFs.

Key scheme (immutable, never overwritten):
    page-images/v1/<asset_id>/p<NNNN>.avif      (NNNN = 1-based, zero-padded)

Settings come from the benchmarks on #151: 1200 px wide, AVIF q38, speed 8, RGB
(≈28.5 KB median, ≈8.4 GB projected for 259,637 pages; 3.1x faster to encode than
the first run's q40/speed 6). Each page row records its own settings tag.

The canonical SQLite is opened read-only (``mode=ro``) and only to learn the
asset list and expected page counts. Progress lives in ``--state`` (its own
SQLite file beside the repo), so a rerun skips finished pages and the run can
be stopped at any point. A page count that disagrees with the canonical
database is recorded as a warning; every page the PDF actually has is still
rendered.

PDF pages are rasterised with pypdfium2 and encoded as AVIF with Pillow >= 11.3
when native AVIF support is available, otherwise with an ``ffmpeg`` still-picture
fallback (``libaom-av1``), so it also works from the repo venv's Pillow 10.4, e.g.

    <venv>/bin/python scripts/render_page_images_avif.py \
        --upload --bucket <your-r2-bucket> --pilot-first pilot.txt

Without ``--upload`` it writes the AVIF files under ``--out`` instead (local
prototype / dry run). It never prints credential values.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import multiprocessing
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, ThreadPoolExecutor, wait
from pathlib import Path
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
WORKER_SCRIPTS = HERE.parent / "cloudflare" / "foipop-public-worker" / "scripts"

KEY_PREFIX = "page-images/v1/"
WIDTH = 1200
QUALITY = 38
SPEED = 8
CONTENT_TYPE = "image/avif"
CRED_TTL_SECONDS = 3600
CRED_REFRESH_SECONDS = 2700
sys.path.insert(0, str(HERE))
import foipop_runtime_paths as runtime_paths  # noqa: E402


STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS page_images (
    asset_id TEXT NOT NULL,
    page_number INTEGER NOT NULL,
    r2_key TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    settings TEXT NOT NULL,
    done_at TEXT NOT NULL,
    PRIMARY KEY (asset_id, page_number)
);
CREATE TABLE IF NOT EXISTS asset_status (
    asset_id TEXT PRIMARY KEY,
    pdf_pages INTEGER,
    expected_pages INTEGER,
    status TEXT NOT NULL,
    warning TEXT,
    updated_at TEXT NOT NULL
);
"""


def page_key(asset_id: str, page_number: int) -> str:
    return f"{KEY_PREFIX}{asset_id}/p{page_number:04d}.avif"


def settings_tag() -> str:
    return f"w{WIDTH}-q{QUALITY}-s{SPEED}-rgb"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------- rendering

def render_page_pil(pdf_path: str, page_number: int):
    """Rasterise one 1-based PDF page at ``WIDTH`` px wide, RGB, as a PIL Image."""
    import pypdfium2 as pdfium
    from PIL import Image

    doc = pdfium.PdfDocument(pdf_path)
    try:
        page_count = len(doc)
        if not 1 <= page_number <= page_count:
            raise IndexError(f"page_number {page_number} out of range 1..{page_count}")
        page = doc[page_number - 1]
        try:
            page_w, _page_h = page.get_size()
            if page_w <= 0:
                raise ValueError(f"page {page_number} has invalid width {page_w!r}")
            bitmap = page.render(scale=WIDTH / page_w)
            try:
                img = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        doc.close()
    if img.width != WIDTH:
        height = max(1, round(img.height * WIDTH / img.width))
        img = img.resize((WIDTH, height), Image.Resampling.LANCZOS)
    return img


def _encode_avif(img) -> bytes:
    """Encode an RGB image as AVIF: native Pillow if available, else ffmpeg."""
    from PIL import Image

    if "AVIF" in Image.SAVE:
        buf = io.BytesIO()
        img.save(buf, "AVIF", quality=QUALITY, speed=SPEED)
        return buf.getvalue()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            "AVIF encoding unavailable: Pillow has no AVIF writer and ffmpeg is not on PATH"
        )
    crf = max(0, min(63, round((100 - QUALITY) * 0.63)))
    raw = img.tobytes()
    with tempfile.TemporaryDirectory(prefix="render-avif-") as tmpdir:
        out = Path(tmpdir) / "page.avif"
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{img.width}x{img.height}", "-i", "-",
            "-frames:v", "1", "-c:v", "libaom-av1",
            "-still-picture", "1", "-pix_fmt", "yuv444p",
            "-crf", str(crf), "-f", "avif", str(out),
        ]
        try:
            subprocess.run(cmd, input=raw, check=True, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"ffmpeg AVIF encode failed: {exc!r}") from exc
        data = out.read_bytes()
    if not data:
        raise RuntimeError("ffmpeg AVIF encode produced no output")
    return data


def render_page(pdf_path: str, page_number: int) -> tuple[int, bytes, int, int]:
    """Render one 1-based page to AVIF bytes. Runs in a worker process."""
    img = render_page_pil(pdf_path, page_number)
    return page_number, _encode_avif(img), img.width, img.height


def pdf_page_count(pdf_path: str) -> int:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(pdf_path)
    try:
        return len(doc)
    finally:
        doc.close()


# ---------------------------------------------------------------- inputs

def load_assets(db_path: Path, listing: Path) -> list[tuple[str, str, int]]:
    """(asset_id, drive-relative path, expected page count), ordered by path."""
    paths: dict[str, str] = {}
    for line in listing.read_text("utf-8").splitlines():
        rel = line.split(";", 1)[-1].strip()
        name = rel.rsplit("/", 1)[-1]
        if not name.endswith(".pdf") or "__" not in name:
            continue
        paths[name[:-4].rsplit("__", 1)[1]] = rel
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        counts = dict(con.execute("SELECT asset_id, count(*) FROM foipop_pages GROUP BY asset_id"))
    finally:
        con.close()
    missing = sorted(set(counts) - set(paths))
    if missing:
        print(f"[warn] {len(missing)} assets have pages but no Drive PDF: {missing[:10]}", file=sys.stderr, flush=True)
    return sorted(((a, paths[a], n) for a, n in counts.items() if a in paths), key=lambda t: t[1])


def order_assets(assets, pilot: list[str]):
    by_id = {a[0]: a for a in assets}
    first = [by_id[a] for a in pilot if a in by_id]
    seen = {a[0] for a in first}
    return first + [a for a in assets if a[0] not in seen]


# ---------------------------------------------------------------- state

class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.executescript(STATE_SCHEMA)
        self.lock = threading.Lock()

    def done_pages(self, asset_id: str) -> set[int]:
        with self.lock:
            return {r[0] for r in self.con.execute(
                "SELECT page_number FROM page_images WHERE asset_id=?", (asset_id,))}

    def finished_assets(self) -> set[str]:
        with self.lock:
            return {r[0] for r in self.con.execute("SELECT asset_id FROM asset_status WHERE status='done'")}

    def record_page(self, asset_id, page_number, key, sha, size, w, h):
        with self.lock:
            self.con.execute(
                "INSERT OR REPLACE INTO page_images VALUES (?,?,?,?,?,?,?,?,?)",
                (asset_id, page_number, key, sha, size, w, h, settings_tag(), now()))
            self.con.commit()

    def record_asset(self, asset_id, pdf_pages, expected, status, warning=None):
        with self.lock:
            self.con.execute(
                "INSERT OR REPLACE INTO asset_status VALUES (?,?,?,?,?,?)",
                (asset_id, pdf_pages, expected, status, warning, now()))
            self.con.commit()


# ---------------------------------------------------------------- sinks

class LocalSink:
    def __init__(self, out: Path):
        self.out = out

    def put(self, key: str, data: bytes, sha: str) -> None:
        dest = self.out / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(dest)


class R2Sink:
    """put-if-absent through compact_r2.R2, refreshing scoped temp credentials."""

    def __init__(self, bucket: str, spool: Path):
        sys.path.insert(0, str(WORKER_SCRIPTS))
        from compact_r2 import R2  # noqa: E402

        self.account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
        self.token = os.environ["CLOUDFLARE_API_TOKEN"]
        self.bucket = bucket
        self.spool = spool
        self.lock = threading.Lock()
        self.minted = 0.0
        self.refresh()
        self.r2 = R2(self.account, bucket)

    def _api(self, method, path, body=None):
        req = Request(
            f"https://api.cloudflare.com/client/v4/accounts/{self.account}{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode("utf-8"),
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
        )
        with urlopen(req, timeout=30) as resp:
            return json.load(resp)["result"]

    def refresh(self) -> None:
        parent = self._api("GET", "/tokens/verify")["id"]
        cred = self._api("POST", "/r2/temp-access-credentials", {
            "bucket": self.bucket,
            "parentAccessKeyId": parent,
            "permission": "object-read-write",
            "ttlSeconds": CRED_TTL_SECONDS,
            "prefixes": [KEY_PREFIX],
        })
        os.environ["R2_ACCESS_KEY_ID"] = cred["accessKeyId"]
        os.environ["R2_SECRET_ACCESS_KEY"] = cred["secretAccessKey"]
        os.environ["R2_SESSION_TOKEN"] = cred["sessionToken"]
        if hasattr(self, "r2"):
            self.r2.access = cred["accessKeyId"]
            self.r2.secret = cred["secretAccessKey"]
        self.minted = time.monotonic()
        print(f"[r2] minted temp creds bucket={self.bucket} prefix={KEY_PREFIX} ttl={CRED_TTL_SECONDS}s", flush=True)

    def put(self, key: str, data: bytes, sha: str) -> None:
        with self.lock:
            if time.monotonic() - self.minted > CRED_REFRESH_SECONDS:
                self.refresh()
        descriptor = {"content_type": CONTENT_TYPE, "sha256": sha, "byte_size": len(data), "content_encoding": "identity"}
        with tempfile.NamedTemporaryFile(dir=self.spool, suffix=".avif") as fh:
            fh.write(data)
            fh.flush()
            self.r2.put_absent(key, Path(fh.name), descriptor)


# ---------------------------------------------------------------- driver

def fetch_pdf(remote: str, rel: str, spool: Path, asset_id: str) -> Path:
    dest = spool / f"{asset_id}.pdf"
    tmp = spool / f"{asset_id}.pdf.part"
    with open(tmp, "wb") as fh:
        subprocess.run(["rclone", "cat", f"{remote}/{rel}"], stdout=fh, check=True, timeout=1800)
    tmp.replace(dest)
    return dest


def run(args) -> int:
    assets = load_assets(Path(args.db), Path(args.listing))
    pilot = [l.split()[0] for l in Path(args.pilot_first).read_text().splitlines() if l.strip()] if args.pilot_first else []
    assets = order_assets(assets, pilot)
    if args.only_pilot:
        assets = assets[: len(pilot)]
    if args.limit:
        assets = assets[: args.limit]

    state = State(Path(args.state))
    finished = state.finished_assets()
    todo = [a for a in assets if a[0] not in finished]
    total_pages = sum(a[2] for a in assets)
    done_before = sum(a[2] for a in assets if a[0] in finished)
    print(f"[plan] assets={len(assets)} todo={len(todo)} pages={total_pages} already={done_before} "
          f"settings={settings_tag()} sink={'r2:' + args.bucket if args.upload else args.out}", flush=True)

    spool = Path(args.spool)
    spool.mkdir(parents=True, exist_ok=True)
    sink = R2Sink(args.bucket, spool) if args.upload else LocalSink(Path(args.out))

    t0 = time.monotonic()
    pages_done = 0
    bytes_done = 0
    fetcher = ThreadPoolExecutor(max_workers=args.prefetch, thread_name_prefix="fetch")
    uploader = ThreadPoolExecutor(max_workers=args.uploads, thread_name_prefix="put")
    fetches: list[tuple[tuple, Future]] = []
    queue = list(todo)

    def top_up():
        while queue and len(fetches) < args.prefetch:
            a = queue.pop(0)
            fetches.append((a, fetcher.submit(fetch_pdf, args.remote, a[1], spool, a[0])))

    def store(asset_id, page_number, data, w, h):
        sha = hashlib.sha256(data).hexdigest()
        key = page_key(asset_id, page_number)
        sink.put(key, data, sha)
        state.record_page(asset_id, page_number, key, sha, len(data), w, h)
        return len(data)

    failures = 0
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context("spawn")) as renderers:
        top_up()
        while fetches:
            (asset_id, rel, expected), fut = fetches.pop(0)
            top_up()
            try:
                pdf = fut.result()
                pdf_pages = pdf_page_count(str(pdf))
            except Exception as exc:  # noqa: BLE001 - record and continue; never drop silently
                failures += 1
                state.record_asset(asset_id, None, expected, "failed", f"fetch/open: {exc!r}"[:500])
                print(f"[fail] {asset_id} fetch/open {exc!r}", file=sys.stderr, flush=True)
                continue
            warning = None if pdf_pages == expected else f"pdf_pages={pdf_pages} expected={expected}"
            have = state.done_pages(asset_id)
            renders = [renderers.submit(render_page, str(pdf), n) for n in range(1, pdf_pages + 1) if n not in have]
            puts = []
            ok = True
            for r in renders:
                try:
                    n, data, w, h = r.result()
                except Exception as exc:  # noqa: BLE001
                    ok = False
                    print(f"[fail] {asset_id} render {exc!r}", file=sys.stderr, flush=True)
                    continue
                puts.append(uploader.submit(store, asset_id, n, data, w, h))
            for p in puts:
                try:
                    bytes_done += p.result()
                    pages_done += 1
                except Exception as exc:  # noqa: BLE001
                    ok = False
                    print(f"[fail] {asset_id} put {exc!r}", file=sys.stderr, flush=True)
            pdf.unlink(missing_ok=True)
            if not ok:
                failures += 1
            state.record_asset(asset_id, pdf_pages, expected, "done" if ok else "partial", warning)
            elapsed = time.monotonic() - t0
            rate = pages_done / elapsed if elapsed else 0.0
            remaining = total_pages - done_before - pages_done
            eta_h = remaining / rate / 3600 if rate else float("nan")
            print(f"[asset] {asset_id} pages={pdf_pages} {'ok' if ok else 'PARTIAL'}"
                  f"{' warn=' + warning if warning else ''} | total {done_before + pages_done}/{total_pages} "
                  f"{rate:.1f} p/s {bytes_done / 1e6:.0f} MB eta={eta_h:.2f}h", flush=True)
    fetcher.shutdown()
    uploader.shutdown()
    shutil.rmtree(spool, ignore_errors=True)
    print(f"[done] pages={pages_done} MB={bytes_done / 1e6:.1f} failures={failures} "
          f"elapsed={(time.monotonic() - t0) / 3600:.2f}h", flush=True)
    return 1 if failures else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", help="canonical SQLite, opened read-only (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    ap.add_argument("--listing", required=True, help="`rclone lsf -R --format sp` listing of --remote")
    ap.add_argument("--remote", help="rclone path of the PDF archive (default: $FOIPOP_ARCHIVE_REMOTE)")
    ap.add_argument("--state", required=True, help="private progress SQLite (beside the repo)")
    ap.add_argument("--spool", required=True, help="scratch dir for in-flight PDFs")
    ap.add_argument("--out", help="local output root when not uploading")
    ap.add_argument("--upload", action="store_true", help="write to R2 (needs Cloudflare env)")
    ap.add_argument("--bucket", help="R2 bucket for --upload")
    ap.add_argument("--pilot-first", help="file of asset ids to process first, in order")
    ap.add_argument("--only-pilot", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 4))
    ap.add_argument("--uploads", type=int, default=16)
    ap.add_argument("--prefetch", type=int, default=3)
    args = ap.parse_args(argv)
    args.remote = runtime_paths.archive_remote(args.remote)
    args.db = args.db or str(runtime_paths.canonical_database())
    if args.upload and not args.bucket:
        ap.error("--upload needs --bucket")
    if not args.upload and not args.out:
        ap.error("without --upload, --out is required")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
