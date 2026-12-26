"""端到端验收 ComfyUI VM 路径解析优先级、本地 SSD 状态、Crystools 与本地隧道 API 响应速度。"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

COMFY_DIR = os.environ.get("COMFY_DIR", "/content/ComfyUI")


def verify_vm(required_models):
    extra_yaml = os.path.join(COMFY_DIR, "extra_model_paths.yaml")
    sub_code = """
import json, os, sys
sys.path.insert(0, %r)
import folder_paths
if os.path.exists(%r):
    from utils.extra_config import load_extra_path_config
    load_extra_path_config(%r)

for key in ("diffusion_models", "text_encoders", "vae", "loras"):
    paths = folder_paths.get_folder_paths(key)
    print(f"paths[{key}] = {paths}")
    local_idx = next((i for i, p in enumerate(paths) if p.startswith("/content/ComfyUI/models/")), None)
    view_idx = next((i for i, p in enumerate(paths) if "drive_models_view" in p or p.startswith("/content/drive/")), None)
    if view_idx is not None:
        assert local_idx is not None and local_idx < view_idx, f"Local SSD priority violated for {key}: {paths}"

req = %r
for rel in req:
    folder, fn = rel.split("/", 1)
    resolved = folder_paths.get_full_path(folder, fn)
    print(f"resolve {rel} -> {resolved}")
    assert resolved and resolved.startswith("/content/ComfyUI/models/"), f"Not resolved to local SSD: {resolved}"
print("VM_FOLDER_PATHS_OK")
""" % (COMFY_DIR, extra_yaml, extra_yaml, required_models)

    # 必须在全新 Python 子进程校验，避免命中 Jupyter 内核里旧版 folder_paths 缓存。
    out = subprocess.check_output([sys.executable, "-c", sub_code], text=True)
    print(out, flush=True)

    db_path = os.path.join(COMFY_DIR, "user", "comfyui.db")
    if os.path.exists("/content/comfyui.pid"):
        argv_txt = ""
        pid = open("/content/comfyui.pid", encoding="utf-8").read().strip()
        cmd_p = f"/proc/{pid}/cmdline"
        if os.path.exists(cmd_p):
            argv_txt = open(cmd_p, "rb").read().replace(b"\x00", b" ").decode("utf-8", errors="replace")
            print("ComfyUI cmdline:", argv_txt, flush=True)
        if "--enable-assets" in argv_txt:
            assert os.path.exists(db_path), f"Missing SQLite asset DB at {db_path}"
            print(f"Asset DB OK: {db_path} ({os.path.getsize(db_path)/1024:.1f} KB)", flush=True)

    if os.path.exists("/content/comfyui.log"):
        log_txt = open("/content/comfyui.log", encoding="utf-8", errors="replace").read()
        assert "import failed" not in log_txt.lower(), "Custom node import failure detected in comfyui.log"
        if os.path.exists(os.path.join(COMFY_DIR, "custom_nodes", "ComfyUI-Crystools")):
            assert "crystools" in log_txt.lower(), "Crystools log entry missing!"
            print("Crystools log verified OK.", flush=True)

    if os.path.exists("/content/cloudflared.pid"):
        cf_pid = int(open("/content/cloudflared.pid", encoding="utf-8").read().strip())
        os.kill(cf_pid, 0)
        url_txt = open("/content/comfyui_url.txt").read().strip() if os.path.exists("/content/comfyui_url.txt") else ""
        print(f"cloudflared alive PID={cf_pid} URL={url_txt}", flush=True)

    print("=== DISK SPACE ===", flush=True)
    print(subprocess.check_output(["df", "-h", "/"], text=True), flush=True)
    print("VM_VERIFY_ALL_OK", flush=True)


def verify_local(base_url):
    base = base_url.rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.hostname in ("127.0.0.1", "localhost", "::1"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener()

    endpoints = [
        "/system_stats",
        "/models/diffusion_models",
        "/models/text_encoders",
        "/models/vae",
        "/models/loras",
        "/api/assets?include_tags=output&limit=100",
        "/object_info",
    ]
    for path in endpoints:
        t0 = time.monotonic()
        with opener.open(f"{base}{path}", timeout=20) as resp:
            body = resp.read()
            dt_ms = (time.monotonic() - t0) * 1000
            assert resp.status == 200, f"HTTP {resp.status} on {path}"
            if path == "/system_stats":
                st = json.loads(body.decode())
                dev = st["devices"][0]
                print(
                    f"{path:42s} 200 {dt_ms:6.1f} ms | VRAM free: {dev['vram_free']/1e9:.2f}/{dev['vram_total']/1e9:.2f} GB | argv={st['system']['argv']}"
                )
            elif "assets" in path:
                d = json.loads(body.decode())
                print(f"{path:42s} 200 {dt_ms:6.1f} ms | indexed assets: {len(d.get('assets', []))}")
            elif path.startswith("/models/"):
                items = json.loads(body.decode())
                local_cnt = sum(1 for x in items if not x.startswith("drive/"))
                drive_cnt = sum(1 for x in items if x.startswith("drive/"))
                print(f"{path:42s} 200 {dt_ms:6.1f} ms | local={local_cnt}, drive={drive_cnt}")
            else:
                print(f"{path:42s} 200 {dt_ms:6.1f} ms | {len(body)} bytes")
    print("LOCAL_API_VERIFY_OK", flush=True)


def main():
    default_mode = os.environ.get("CHECK_MODE") or ("vm" if os.path.isdir(COMFY_DIR) else "local")
    parser = argparse.ArgumentParser(description="Verify ComfyUI readiness on Colab VM or local tunnel.")
    parser.add_argument("--mode", choices=("vm", "local"), default=default_mode)
    parser.add_argument("--base-url", default=os.environ.get("COMFY_BASE_URL", "http://127.0.0.1:8188"))
    parser.add_argument("--require", default=os.environ.get("REQUIRED_MODELS", ""), help="Comma-separated folder/name")
    args, _ = parser.parse_known_args()

    req_list = [r.strip() for r in args.require.split(",") if r.strip()]
    if args.mode == "vm":
        verify_vm(req_list)
    else:
        verify_local(args.base_url)


if __name__ == "__main__":
    main()
