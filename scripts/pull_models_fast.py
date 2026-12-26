"""从 HuggingFace 多文件并发高速直拉官方模型清单到本地 SSD（支持 Range 预检、磁盘总空间校验、可选串行 Drive 备份与 Gated Token 安全销毁）。"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import errno
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request

LOCAL_MODELS = os.environ.get("LOCAL_MODELS", "/content/ComfyUI/models")
DRIVE_MODELS = os.environ.get("DRIVE_MODELS", "/content/drive/MyDrive/ComfyUI_Storage/models")
STAGING_DIR = os.environ.get("HF_STAGING_DIR", "/tmp/hf_pull")

print_lock = threading.Lock()
drive_lock = threading.Lock()


def log(msg):
    with print_lock:
        print(msg, flush=True)


def read_token(token_file):
    if not token_file or not os.path.exists(token_file):
        return None
    token = open(token_file, encoding="utf-8").read().strip()
    return token or None


def probe_url(url, token=None):
    headers = {"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status not in (200, 206):
                raise RuntimeError(f"Unexpected HTTP {resp.status} for {url}")
            cr = resp.headers.get("Content-Range", "")
            m = re.search(r"/(\d+)$", cr)
            if m:
                return resp.status, int(m.group(1))
            cl = resp.headers.get("Content-Length")
            if cl and resp.status == 200:
                return resp.status, int(cl)
            return resp.status, None
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise RuntimeError(
                f"HTTP {exc.code} 访问受限 ({url})：请先在 HuggingFace 网页同意模型协议并传入只读 --hf-token-file。"
            ) from exc
        raise


def ensure_aria2():
    if shutil.which("aria2c"):
        return True
    try:
        subprocess.run(["apt-get", "update", "-qq"], check=True)
        subprocess.run(["apt-get", "install", "-y", "-qq", "aria2"], check=True)
        return shutil.which("aria2c") is not None
    except Exception:
        return False


def free_bytes(path="/"):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def move_atomic(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        tmp = dst + ".tmp"
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
        os.remove(src)


def copy_to_drive(src_path, drive_final_path):
    os.makedirs(os.path.dirname(drive_final_path), exist_ok=True)
    tmp_path = drive_final_path + ".tmp"
    total = os.path.getsize(src_path)
    copied = 0
    chunk_size = 16 * 1024 * 1024
    last_print = time.monotonic()
    with open(src_path, "rb") as src, open(tmp_path, "wb") as dst:
        while True:
            buf = src.read(chunk_size)
            if not buf:
                break
            dst.write(buf)
            copied += len(buf)
            now = time.monotonic()
            if now - last_print >= 15:
                pct = copied / total * 100.0 if total else 100.0
                log(
                    f"  [drive backup] {os.path.basename(drive_final_path)}: {copied/1e9:.2f}/{total/1e9:.2f} GB ({pct:.1f}%)"
                )
                last_print = now
        dst.flush()
        os.fsync(dst.fileno())
    os.replace(tmp_path, drive_final_path)


def download_file(url, dst_dir, dst_name, use_aria2, aria2_conn=8, token=None, task_idx=0):
    os.makedirs(dst_dir, exist_ok=True)
    dst_path = os.path.join(dst_dir, dst_name)
    secret_files = []
    tid = threading.get_ident()
    try:
        if use_aria2:
            cmd = [
                "aria2c",
                "-x", str(aria2_conn),
                "-s", str(aria2_conn),
                "-k", "1M",
                "-c",
                "--allow-overwrite=true",
                "--auto-file-renaming=false",
                "--summary-interval=15",
            ]
            if token:
                in_file = os.path.join(dst_dir, f".aria2_{os.getpid()}_{tid}_{task_idx}.txt")
                fd = os.open(in_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as af:
                    af.write(f"{url}\n  dir={dst_dir}\n  out={dst_name}\n  header=Authorization: Bearer {token}\n")
                secret_files.append(in_file)
                cmd.extend(["--input-file", in_file])
            else:
                cmd.extend(["--dir", dst_dir, "--out", dst_name, url])
        else:
            cmd = ["curl", "-fL", "-C", "-", "-o", dst_path]
            if token:
                cfg_file = os.path.join(dst_dir, f".curl_{os.getpid()}_{tid}_{task_idx}.cfg")
                fd = os.open(cfg_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as cf:
                    cf.write(f'header = "Authorization: Bearer {token}"\n')
                secret_files.append(cfg_file)
                cmd.extend(["-K", cfg_file])
            cmd.append(url)

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        last_print = time.monotonic()
        last_line = ""
        for line in proc.stdout:
            s = line.strip()
            if s and "Authorization" not in s:
                last_line = s
            now = time.monotonic()
            if now - last_print >= 15:
                log(f"  [dl] {dst_name}: {last_line[:120]}")
                last_print = now
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"Download failed (exit {rc}) for {url}; last: {last_line}")
        return dst_path
    finally:
        for sf in secret_files:
            if os.path.exists(sf):
                os.remove(sf)


def parse_items(args):
    items = []
    if args.manifest and os.path.exists(args.manifest):
        loaded = json.load(open(args.manifest, encoding="utf-8"))
        for entry in loaded:
            items.append((entry["rel"], entry["url"]))
    for raw in args.item:
        if "=" not in raw:
            raise ValueError(f"--item must look like dir/name=url, got: {raw}")
        rel, url = raw.split("=", 1)
        items.append((rel.strip(), url.strip()))
    deduped = []
    seen = set()
    for rel, url in items:
        if rel not in seen:
            seen.add(rel)
            deduped.append((rel, url))
    return deduped


def pull_one_item(idx, total, rel, url, expected, args, use_aria2, token):
    dst = os.path.join(LOCAL_MODELS, rel)

    if not args.force and os.path.exists(dst):
        cur = os.path.getsize(dst)
        if (expected and cur == expected) or (not expected and cur > 0):
            log(f"[{idx}/{total}] SKIP local already valid ({cur/1e9:.2f} GB): {rel}")
            if args.backup_drive and os.path.isdir(DRIVE_MODELS):
                d_dst = os.path.join(DRIVE_MODELS, rel)
                with drive_lock:
                    if not (os.path.exists(d_dst) and os.path.getsize(d_dst) == cur):
                        copy_to_drive(dst, d_dst)
            return 0

    t0 = time.monotonic()
    stage_path = os.path.join(STAGING_DIR, rel)
    stage_dir = os.path.dirname(stage_path)
    fname = os.path.basename(rel)
    log(f"[{idx}/{total}] START {rel}")
    staged = download_file(
        url,
        stage_dir,
        fname,
        use_aria2,
        aria2_conn=args.aria2_conn,
        token=token,
        task_idx=idx,
    )
    sz = os.path.getsize(staged)
    if expected and sz != expected:
        raise RuntimeError(f"Size mismatch for {rel}: got {sz}, expected {expected}")
    move_atomic(staged, dst)
    dt = max(0.001, time.monotonic() - t0)
    log(f"[{idx}/{total}] LOCAL DONE {dst} ({sz/1e9:.2f} GB in {dt:.1f}s, {sz/1e6/dt:.1f} MB/s)")

    if args.backup_drive and os.path.isdir(DRIVE_MODELS):
        d_dst = os.path.join(DRIVE_MODELS, rel)
        with drive_lock:
            if not (os.path.exists(d_dst) and os.path.getsize(d_dst) == sz):
                copy_to_drive(dst, d_dst)
                log(f"[{idx}/{total}] DRIVE BACKUP DONE {d_dst}")

    return sz


def main():
    parser = argparse.ArgumentParser(description="Fast concurrent preflight-checked HuggingFace model puller.")
    parser.add_argument("--manifest", default=os.environ.get("MANIFEST_PATH", "/tmp/official_models_manifest.json"))
    parser.add_argument("--item", action="append", default=[], help="Extra rel=url item")
    parser.add_argument("--backup-drive", action="store_true", default=os.environ.get("BACKUP_DRIVE") == "1")
    parser.add_argument("--hf-token-file", default=os.environ.get("HF_TOKEN_FILE", ""))
    parser.add_argument(
        "--concurrency",
        type=int,
        default=int(os.environ.get("PULL_CONCURRENCY", "3")),
        help="Number of model files to download concurrently (default: 3)",
    )
    parser.add_argument(
        "--aria2-conn",
        type=int,
        default=int(os.environ.get("ARIA2_CONN", "8")),
        help="aria2c -x/-s connections per file (default: 8)",
    )
    parser.add_argument("--force", action="store_true")
    args, _ = parser.parse_known_args()
    args.concurrency = max(1, args.concurrency)
    args.aria2_conn = max(1, args.aria2_conn)

    token = read_token(args.hf_token_file)
    try:
        items = parse_items(args)
        if not items:
            log("No models queued. Nothing to do.")
            log("PULL_SUMMARY files=0 downloaded=0.00 GB elapsed=0.0s avg=0.0 MB/s")
            log("PULL_MODELS_ALL_DONE")
            return

        log("=== PREFLIGHT URL CHECK ===")
        exact_sizes = {}
        total_pending_bytes = 0
        for rel, url in items:
            status, exact_sz = probe_url(url, token=token)
            exact_sizes[rel] = exact_sz
            sz_s = f"{exact_sz/1e9:.2f} GB" if exact_sz else "unknown"
            log(f"  [OK {status}] {rel} ({sz_s})")
            dst = os.path.join(LOCAL_MODELS, rel)
            already_valid = False
            if not args.force and os.path.exists(dst):
                cur = os.path.getsize(dst)
                if (exact_sz and cur == exact_sz) or (not exact_sz and cur > 0):
                    already_valid = True
            if not already_valid and exact_sz:
                total_pending_bytes += exact_sz
        log("PREFLIGHT_ALL_OK")

        avail = free_bytes("/")
        required_with_headroom = total_pending_bytes + 10 * 1024**3
        if total_pending_bytes > 0 and avail < required_with_headroom:
            raise RuntimeError(
                f"Insufficient disk headroom on /: need {total_pending_bytes/1e9:.2f} GB + 10 GB headroom, "
                f"available {avail/1e9:.2f} GB"
            )

        use_aria2 = ensure_aria2()
        workers = min(args.concurrency, len(items))
        log(f"=== CONCURRENT PULL START (files={len(items)}, concurrency={workers}, aria2={use_aria2}, conn={args.aria2_conn}) ===")

        batch_t0 = time.monotonic()
        downloaded_total = 0
        errors = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fut_map = {
                pool.submit(
                    pull_one_item,
                    idx,
                    len(items),
                    rel,
                    url,
                    exact_sizes.get(rel),
                    args,
                    use_aria2,
                    token,
                ): rel
                for idx, (rel, url) in enumerate(items, 1)
            }
            for fut in as_completed(fut_map):
                rel = fut_map[fut]
                try:
                    downloaded_total += fut.result()
                except Exception as exc:
                    errors.append(f"{rel}: {exc}")

        if errors:
            for err in errors:
                log(f"[ERROR] {err}")
            raise RuntimeError(f"{len(errors)} file(s) failed during concurrent pull: " + "; ".join(errors))

        wall_elapsed = max(0.001, time.monotonic() - batch_t0)
        avg_mbps = downloaded_total / 1e6 / wall_elapsed
        log(
            f"PULL_SUMMARY files={len(items)} downloaded={downloaded_total/1e9:.2f} GB "
            f"elapsed={wall_elapsed:.1f}s avg={avg_mbps:.1f} MB/s"
        )
        log("PULL_MODELS_ALL_DONE")
    finally:
        if args.hf_token_file and os.path.exists(args.hf_token_file):
            os.remove(args.hf_token_file)
            log("Cleaned temporary HF token file.")


if __name__ == "__main__":
    main()
