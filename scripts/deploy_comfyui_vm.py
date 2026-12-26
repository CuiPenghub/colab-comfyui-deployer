"""在 Colab GPU 虚拟机上一键部署 ComfyUI、Crystools 与 Drive 分层持久化架构。"""

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request

COMFY_DIR = os.environ.get("COMFY_DIR", "/content/ComfyUI")
DRIVE_MYDRIVE = os.environ.get("DRIVE_MYDRIVE", "/content/drive/MyDrive")
DRIVE_ROOT = os.environ.get("DRIVE_ROOT", f"{DRIVE_MYDRIVE}/ComfyUI_Storage")
COMFY_PORT = int(os.environ.get("COMFY_PORT", "8188"))

MODEL_SUBDIRS = [
    "checkpoints",
    "diffusion_models",
    "text_encoders",
    "vae",
    "loras",
    "controlnet",
    "model_patches",
    "upscale_models",
]

DRIVE_VIEW_YAML = """google_drive:
    base_path: /content/ComfyUI/drive_models_view/
    is_default: false
    checkpoints: checkpoints/
    diffusion_models: diffusion_models/
    unet: diffusion_models/
    text_encoders: text_encoders/
    clip: text_encoders/
    vae: vae/
    loras: loras/
    controlnet: controlnet/
    model_patches: model_patches/
    upscale_models: upscale_models/
"""

BACKUP_SH = r"""#!/usr/bin/env bash
set -euo pipefail
DRIVE_ROOT="${DRIVE_ROOT:-/content/drive/MyDrive/ComfyUI_Storage}"
COMFY_DIR="${COMFY_DIR:-/content/ComfyUI}"
mkdir -p "$DRIVE_ROOT/user_backup"

NODES_TMP=$(mktemp)
for d in "$COMFY_DIR/custom_nodes"/*; do
  if [ -d "$d/.git" ]; then
    url=$(git -C "$d" config --get remote.origin.url || true)
    if [ -n "$url" ]; then
      echo "$url" >> "$NODES_TMP"
    fi
  fi
done
if [ -s "$NODES_TMP" ]; then
  sort -u "$NODES_TMP" > "$DRIVE_ROOT/custom_nodes.txt"
fi
rm -f "$NODES_TMP"

if [ -f "$COMFY_DIR/user/default/comfy.settings.json" ]; then
  cp -f "$COMFY_DIR/user/default/comfy.settings.json" "$DRIVE_ROOT/user_backup/comfy.settings.json"
fi
if [ -f "$COMFY_DIR/extra_model_paths.yaml" ]; then
  cp -f "$COMFY_DIR/extra_model_paths.yaml" "$DRIVE_ROOT/extra_model_paths.yaml"
else
  rm -f "$DRIVE_ROOT/extra_model_paths.yaml"
fi
echo "Backup complete -> $DRIVE_ROOT"
"""

TOGGLE_SH = r"""#!/usr/bin/env bash
set -euo pipefail

DRIVE_ROOT="${DRIVE_ROOT:-/content/drive/MyDrive/ComfyUI_Storage}"
COMFY_DIR="${COMFY_DIR:-/content/ComfyUI}"
VIEW_DIR="$COMFY_DIR/drive_models_view"
BACKUP_YAML="$DRIVE_ROOT/extra_model_paths.drive.yaml"
COMFY_YAML="$COMFY_DIR/extra_model_paths.yaml"
DRIVE_ACTIVE_YAML="$DRIVE_ROOT/extra_model_paths.yaml"

usage() {
  echo "Usage: $0 <on|off|status> [--restart]"
  exit 1
}

ACTION="${1:-}"
RESTART=0
if [ "${2:-}" = "--restart" ]; then
  RESTART=1
elif [ -n "${2:-}" ]; then
  usage
fi

ensure_drive_view_links() {
  local subdirs=(checkpoints diffusion_models text_encoders vae loras controlnet model_patches upscale_models)
  for sd in "${subdirs[@]}"; do
    mkdir -p "$VIEW_DIR/$sd" "$DRIVE_ROOT/models/$sd"
    ln -sfn "$DRIVE_ROOT/models/$sd" "$VIEW_DIR/$sd/drive"
  done
}

restart_comfy() {
  if [ -f /content/comfyui.pid ]; then
    local old_pid
    old_pid=$(cat /content/comfyui.pid || true)
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
      kill "$old_pid" || true
      for _ in $(seq 1 12); do
        if ! kill -0 "$old_pid" 2>/dev/null; then
          break
        fi
        sleep 0.5
      done
      kill -KILL "$old_pid" 2>/dev/null || true
    fi
  fi
  pkill -f "main\.py --listen 127\.0\.0\.1 --port 8188" || true
  sleep 1
  cd "$COMFY_DIR"
  FLAGS=""
  if python3 main.py --help 2>&1 | grep -q -- "--enable-manager"; then
    FLAGS="$FLAGS --enable-manager"
  fi
  if python3 main.py --help 2>&1 | grep -q -- "--enable-assets"; then
    FLAGS="$FLAGS --enable-assets"
  fi
  nohup python3 main.py --listen 127.0.0.1 --port 8188 $FLAGS </dev/null >/content/comfyui.log 2>&1 &
  echo $! > /content/comfyui.pid
  for _ in $(seq 1 60); do
    if curl -fsS http://127.0.0.1:8188/system_stats >/dev/null 2>&1; then
      echo "ComfyUI hot-restarted cleanly (PID=$(cat /content/comfyui.pid); cloudflared untouched)."
      return 0
    fi
    sleep 2
  done
  echo "ERROR: ComfyUI failed to respond on 127.0.0.1:8188"
  return 1
}

case "$ACTION" in
  on)
    [ -f "$BACKUP_YAML" ] || { echo "ERROR: Missing $BACKUP_YAML"; exit 1; }
    ensure_drive_view_links
    cp -f "$BACKUP_YAML" "$COMFY_YAML"
    cp -f "$BACKUP_YAML" "$DRIVE_ACTIVE_YAML"
    echo "Drive model scanning: ON with drive/ prefix."
    [ "$RESTART" -eq 1 ] && restart_comfy || echo "Run '$0 on --restart' to apply."
    ;;
  off)
    rm -f "$COMFY_YAML" "$DRIVE_ACTIVE_YAML"
    echo "Drive model scanning: OFF (local SSD /content/ComfyUI/models only)."
    [ "$RESTART" -eq 1 ] && restart_comfy || echo "Run '$0 off --restart' to apply."
    ;;
  status)
    if [ -f "$COMFY_YAML" ]; then
      echo "Drive model scanning: ON with drive/ prefix ($COMFY_YAML present)"
    else
      echo "Drive model scanning: OFF (local SSD only)"
    fi
    ;;
  *)
    usage
    ;;
esac
"""

RESTORE_SH = r"""#!/usr/bin/env bash
set -euo pipefail
DRIVE_ROOT="${DRIVE_ROOT:-/content/drive/MyDrive/ComfyUI_Storage}"
COMFY_DIR="${COMFY_DIR:-/content/ComfyUI}"
VIEW_DIR="$COMFY_DIR/drive_models_view"

[ -d "$DRIVE_ROOT" ] || { echo "ERROR: $DRIVE_ROOT not found. Run 'colab drivemount' first."; exit 1; }
[ -d "$COMFY_DIR/.git" ] || git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git "$COMFY_DIR"

export COMFY_DIR DRIVE_ROOT
python3 - <<'PY'
import os, re, shutil, subprocess, sys

comfy_dir = os.environ.get("COMFY_DIR", "/content/ComfyUI")
drive_root = os.environ.get("DRIVE_ROOT", "/content/drive/MyDrive/ComfyUI_Storage")

def filter_reqs(src, dst):
    pkg_re = re.compile(r"^\s*([A-Za-z0-9._-]+)")
    skip = {"torch", "torchvision", "torchaudio"}
    out = []
    with open(src, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s and not s.startswith("#") and not s.startswith("-"):
                m = pkg_re.match(s)
                if m and re.sub(r"[-_.]+", "-", m.group(1)).lower() in skip:
                    continue
            out.append(line)
    with open(dst, "w", encoding="utf-8") as f:
        f.writelines(out)

def pip_install(req):
    uv = shutil.which("uv")
    if uv:
        subprocess.run([uv, "pip", "install", "--system", "-r", req], check=True)
    else:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", req], check=True)

filter_reqs(os.path.join(comfy_dir, "requirements.txt"), "/tmp/restore_reqs.txt")
pip_install("/tmp/restore_reqs.txt")
mgr_reqs = os.path.join(comfy_dir, "manager_requirements.txt")
if os.path.exists(mgr_reqs):
    filter_reqs(mgr_reqs, "/tmp/restore_mgr_reqs.txt")
    pip_install("/tmp/restore_mgr_reqs.txt")

nodes_file = os.path.join(drive_root, "custom_nodes.txt")
if os.path.exists(nodes_file):
    with open(nodes_file, encoding="utf-8") as f:
        for line in f:
            url = line.strip()
            if not url or url.startswith("#"):
                continue
            name = os.path.basename(url.rstrip("/")).removesuffix(".git")
            dst = os.path.join(comfy_dir, "custom_nodes", name)
            if not os.path.exists(os.path.join(dst, ".git")):
                subprocess.run(["git", "clone", "--depth", "1", url, dst], check=True)
            req = os.path.join(dst, "requirements.txt")
            if os.path.exists(req):
                tmp = f"/tmp/restore_{name}_reqs.txt"
                filter_reqs(req, tmp)
                pip_install(tmp)

uv = shutil.which("uv")
if uv:
    subprocess.run([uv, "pip", "install", "--system", "--upgrade", "nvidia-ml-py"], check=True)
else:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--upgrade", "nvidia-ml-py"], check=True)
PY

for sd in checkpoints diffusion_models text_encoders vae loras controlnet model_patches upscale_models; do
  mkdir -p "$VIEW_DIR/$sd" "$DRIVE_ROOT/models/$sd"
  ln -sfn "$DRIVE_ROOT/models/$sd" "$VIEW_DIR/$sd/drive"
done

if [ -f "$DRIVE_ROOT/extra_model_paths.yaml" ]; then
  cp -f "$DRIVE_ROOT/extra_model_paths.yaml" "$COMFY_DIR/extra_model_paths.yaml"
elif [ -f "$DRIVE_ROOT/extra_model_paths.drive.yaml" ]; then
  cp -f "$DRIVE_ROOT/extra_model_paths.drive.yaml" "$COMFY_DIR/extra_model_paths.yaml"
fi

for helper in sync_model_to_local.sh toggle_drive_models.sh; do
  if [ -f "$DRIVE_ROOT/$helper" ]; then
    cp -f "$DRIVE_ROOT/$helper" "/content/$helper"
    chmod +x "/content/$helper"
  fi
done

mkdir -p "$COMFY_DIR/user/default" "$DRIVE_ROOT/workflows" "$DRIVE_ROOT/output" "$DRIVE_ROOT/input"
if [ -f "$DRIVE_ROOT/user_backup/comfy.settings.json" ]; then
  cp -f "$DRIVE_ROOT/user_backup/comfy.settings.json" "$COMFY_DIR/user/default/comfy.settings.json"
fi

rm -rf "$COMFY_DIR/output" "$COMFY_DIR/input" "$COMFY_DIR/user/default/workflows"
ln -sfn "$DRIVE_ROOT/output" "$COMFY_DIR/output"
ln -sfn "$DRIVE_ROOT/input" "$COMFY_DIR/input"
ln -sfn "$DRIVE_ROOT/workflows" "$COMFY_DIR/user/default/workflows"

if ! command -v cloudflared >/dev/null 2>&1; then
  curl -fsSL -o /usr/local/bin/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
  chmod +x /usr/local/bin/cloudflared
fi

pkill -f "/content/ComfyUI/main.py" || true
pkill -f "cloudflared tunnel --url http://127.0.0.1:8188" || true
sleep 1

cd "$COMFY_DIR"
FLAGS=""
if python3 main.py --help 2>&1 | grep -q -- "--enable-manager"; then
  FLAGS="$FLAGS --enable-manager"
fi
if python3 main.py --help 2>&1 | grep -q -- "--enable-assets"; then
  FLAGS="$FLAGS --enable-assets"
fi
nohup python3 main.py --listen 127.0.0.1 --port 8188 $FLAGS </dev/null >/content/comfyui.log 2>&1 &
echo $! > /content/comfyui.pid

for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8188/system_stats >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

nohup cloudflared tunnel --url http://127.0.0.1:8188 --no-autoupdate </dev/null >/content/cloudflared.log 2>&1 &
echo $! > /content/cloudflared.pid

for _ in $(seq 1 45); do
  URL=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' /content/cloudflared.log | head -n 1 || true)
  if [ -n "$URL" ]; then
    echo "$URL" > /content/comfyui_url.txt
    echo "ComfyUI restored! URL: $URL"
    exit 0
  fi
  sleep 1
done
echo "Timed out waiting for cloudflared URL"
cat /content/cloudflared.log
exit 1
"""


SYNC_SH = r"""#!/usr/bin/env bash
set -euo pipefail

DRIVE_MODELS="${DRIVE_MODELS:-/content/drive/MyDrive/ComfyUI_Storage/models}"
LOCAL_MODELS="${LOCAL_MODELS:-/content/ComfyUI/models}"
STAGING_DIR="/tmp/hf_local_sync"

usage() {
  echo "Usage: $0 [--from-drive] <z_image_turbo|z_image|z_image_int8|moss|qwen|krea2|h3|flux3|all>"
  exit 1
}

FROM_DRIVE=0
if [ "${1:-}" = "--from-drive" ]; then
  FROM_DRIVE=1
  shift
fi

PRESET="${1:-}"
[ -z "$PRESET" ] && usage

ensure_downloader() {
  if command -v aria2c >/dev/null 2>&1; then
    return 0
  fi
  if [ "$FROM_DRIVE" -eq 0 ]; then
    echo "[INFO] Installing aria2..."
    apt-get update -qq && apt-get install -y -qq aria2 || true
  fi
}

file_size() {
  stat -c%s "$1"
}

copy_from_drive() {
  local rel="$1"
  local min_bytes="$2"
  local src="$DRIVE_MODELS/$rel"
  local dst="$LOCAL_MODELS/$rel"
  if [ ! -f "$src" ]; then
    echo "[ERROR] Not found in Google Drive: $src"
    return 1
  fi
  mkdir -p "$(dirname "$dst")"
  if [ -f "$dst" ] && [ "$(file_size "$dst")" -eq "$(file_size "$src")" ]; then
    echo "[OK] Already on local SSD (matches Drive): $rel"
    return 0
  fi
  echo "[COPY FROM DRIVE] $rel -> local SSD..."
  cp -f "$src" "$dst.tmp"
  mv -f "$dst.tmp" "$dst"
  if [ "$(file_size "$dst")" -lt "$min_bytes" ]; then
    echo "[ERROR] Copied file too small: $dst"
    rm -f "$dst"
    return 1
  fi
}

download_hf() {
  local rel="$1"
  local url="$2"
  local min_bytes="$3"
  local dst="$LOCAL_MODELS/$rel"
  local stage_path="$STAGING_DIR/$rel"
  mkdir -p "$(dirname "$stage_path")" "$(dirname "$dst")"

  echo "[HF DOWNLOAD] $rel -> local SSD..."
  if command -v aria2c >/dev/null 2>&1; then
    aria2c -x 8 -s 8 -k 1M -c --allow-overwrite=true --auto-file-renaming=false \
      --summary-interval=15 --dir "$(dirname "$stage_path")" --out "$(basename "$stage_path")" "$url"
  else
    curl -fL -C - --progress-bar -o "$stage_path" "$url"
  fi

  local got
  got="$(file_size "$stage_path")"
  if [ "$got" -lt "$min_bytes" ]; then
    echo "[ERROR] Downloaded size $got < expected min $min_bytes for $rel"
    rm -f "$stage_path"
    return 1
  fi
  mv -f "$stage_path" "$dst"
  echo "[DONE] $rel ($got bytes -> local SSD)"
}

pull_public() {
  local rel="$1"
  local url="$2"
  local min_bytes="$3"
  local dst="$LOCAL_MODELS/$rel"

  if [ -f "$dst" ] && [ "$(file_size "$dst")" -ge "$min_bytes" ]; then
    echo "[OK] Already on local SSD ($(file_size "$dst") bytes): $rel"
    return 0
  fi

  if [ "$FROM_DRIVE" -eq 0 ]; then
    if download_hf "$rel" "$url" "$min_bytes"; then
      return 0
    fi
    echo "[WARN] HuggingFace download failed for $rel, falling back to Google Drive..."
  fi
  copy_from_drive "$rel" "$min_bytes"
}

pull_drive_only() {
  local rel="$1"
  local min_bytes="$2"
  local dst="$LOCAL_MODELS/$rel"
  if [ -f "$dst" ] && [ "$(file_size "$dst")" -ge "$min_bytes" ]; then
    echo "[OK] Already on local SSD ($(file_size "$dst") bytes): $rel"
    return 0
  fi
  copy_from_drive "$rel" "$min_bytes"
}

ensure_downloader

case "$PRESET" in
  z_image_turbo)
    pull_public "diffusion_models/z_image_turbo_bf16.safetensors" "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/diffusion_models/z_image_turbo_bf16.safetensors" 10500000000
    pull_public "text_encoders/qwen_3_4b.safetensors" "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/text_encoders/qwen_3_4b.safetensors" 6800000000
    pull_public "vae/ae.safetensors" "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors" 300000000
    ;;
  z_image)
    pull_public "diffusion_models/z_image_bf16.safetensors" "https://huggingface.co/Comfy-Org/z_image/resolve/main/split_files/diffusion_models/z_image_bf16.safetensors" 10500000000
    pull_public "text_encoders/qwen_3_4b.safetensors" "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/text_encoders/qwen_3_4b.safetensors" 6800000000
    pull_public "vae/ae.safetensors" "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors" 300000000
    ;;
  z_image_int8)
    pull_public "diffusion_models/z_image_turbo_int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/diffusion_models/z_image_turbo_int8_convrot.safetensors" 5500000000
    pull_public "text_encoders/qwen_3_4b_fp8_mixed.safetensors" "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/text_encoders/qwen_3_4b_fp8_mixed.safetensors" 5000000000
    pull_public "vae/ae.safetensors" "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors" 300000000
    ;;
  moss)
    pull_public "diffusion_models/moss_image_sft_int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/diffusion_models/moss_image_sft_int8_convrot.safetensors" 4800000000
    pull_public "text_encoders/qwen3.5_9b_w4a8_gptq.safetensors" "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/text_encoders/qwen3.5_9b_w4a8_gptq.safetensors" 6500000000
    pull_public "vae/flux2-vae_small.safetensors" "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/vae/flux2-vae_small.safetensors" 200000000
    pull_public "vae/flux2-vae.safetensors" "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/vae/flux2-vae.safetensors" 280000000
    pull_public "loras/moss_image_edit_lora_rank_64_bf16.safetensors" "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/loras/moss_image_edit_lora_rank_64_bf16.safetensors" 200000000
    ;;
  qwen)
    pull_public "diffusion_models/qwen_image_2.1_turbo_int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/diffusion_models/qwen_image_2.1_turbo_int8_convrot.safetensors" 6500000000
    pull_public "diffusion_models/qwen_image_2.1_int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/diffusion_models/qwen_image_2.1_int8_convrot.safetensors" 6500000000
    pull_public "text_encoders/qwen3vl_8b_int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/text_encoders/qwen3vl_8b_int8_convrot.safetensors" 8000000000
    pull_public "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i.int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/text_encoders/qwen3.5_9b_qwen_image_2.1_pe_t2i.int8_convrot.safetensors" 8000000000
    pull_public "text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/text_encoders/qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors" 8000000000
    pull_public "vae/qwen_image_2.1_vae_bf16.safetensors" "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/vae/qwen_image_2.1_vae_bf16.safetensors" 550000000
    ;;
  krea2)
    pull_public "diffusion_models/krea2_turbo_fp8_scaled.safetensors" "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/diffusion_models/krea2_turbo_fp8_scaled.safetensors" 11500000000
    pull_public "text_encoders/qwen3vl_4b_fp8_scaled.safetensors" "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/text_encoders/qwen3vl_4b_fp8_scaled.safetensors" 4500000000
    pull_public "vae/qwen_image_vae.safetensors" "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/vae/qwen_image_vae.safetensors" 200000000
    pull_public "loras/krea2_darkbrush.safetensors" "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/loras/krea2_darkbrush.safetensors" 350000000
    ;;
  h3)
    pull_public "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/MiniMax-H3-Image/resolve/main/diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors" 18000000000
    pull_public "text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors" 24000000000
    pull_public "text_encoders/qwen3.5_9b_w4a8_gptq.safetensors" "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/text_encoders/qwen3.5_9b_w4a8_gptq.safetensors" 6500000000
    pull_public "vae/minimax_h3_image_vae_fp16.safetensors" "https://huggingface.co/Comfy-Org/MiniMax-H3-Image/resolve/main/vae/minimax_h3_image_vae_fp16.safetensors" 950000000
    ;;
  flux3)
    pull_drive_only "diffusion_models/flux3-image-klein-int8-convrot.safetensors" 5000000000
    pull_drive_only "text_encoders/qwen3.5_9b_flux3_prompt_upsampler_w4a8.safetensors" 5800000000
    pull_public "text_encoders/qwen3vl_4b_int8_convrot.safetensors" "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/text_encoders/qwen3vl_4b_int8_convrot.safetensors" 4200000000
    pull_public "vae/flux2-vae.safetensors" "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/vae/flux2-vae.safetensors" 280000000
    ;;
  all)
    for p in z_image_turbo z_image moss qwen krea2 h3 flux3; do
      if [ "$FROM_DRIVE" -eq 1 ]; then
        "$0" --from-drive "$p"
      else
        "$0" "$p"
      fi
    done
    ;;
  *)
    usage
    ;;
esac
"""


def run(cmd, **kwargs):
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, **kwargs)


def pip_install_req_file(req_path):
    uv_bin = shutil.which("uv")
    if uv_bin:
        try:
            run([uv_bin, "pip", "install", "--system", "-r", req_path])
            return
        except subprocess.CalledProcessError as exc:
            print(f"uv pip install failed ({exc}), falling back to pip...", flush=True)
    run([sys.executable, "-m", "pip", "install", "-q", "-r", req_path])


def filter_requirements(src_path, dst_path, skip_pkgs):
    pkg_re = re.compile(r"^\s*([A-Za-z0-9._-]+)")
    kept = []
    skipped = []
    with open(src_path, encoding="utf-8") as f:
        for raw_line in f:
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("-"):
                kept.append(raw_line)
                continue
            m = pkg_re.match(stripped)
            if m and re.sub(r"[-_.]+", "-", m.group(1)).lower() in skip_pkgs:
                skipped.append(stripped)
                continue
            kept.append(raw_line)
    with open(dst_path, "w", encoding="utf-8") as f:
        f.writelines(kept)
    print(f"Filtered {src_path} -> {dst_path}, skipped: {skipped}", flush=True)


def ensure_symlink(local_path, drive_target):
    os.makedirs(drive_target, exist_ok=True)
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    if os.path.islink(local_path):
        if os.readlink(local_path) == drive_target:
            return
        os.unlink(local_path)
    elif os.path.isdir(local_path):
        for entry in os.listdir(local_path):
            src = os.path.join(local_path, entry)
            dst = os.path.join(drive_target, entry)
            if not os.path.exists(dst):
                shutil.move(src, dst)
        shutil.rmtree(local_path)
    elif os.path.exists(local_path):
        os.remove(local_path)
    os.symlink(drive_target, local_path)


def write_exec(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(path, 0o755)


def drive_is_writable():
    if not os.path.isdir(DRIVE_MYDRIVE):
        return False
    probe = os.path.join(DRIVE_MYDRIVE, ".comfy_write_probe")
    try:
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok\n")
        os.remove(probe)
        return True
    except OSError:
        return False


def main():
    global COMFY_DIR, DRIVE_ROOT, COMFY_PORT
    parser = argparse.ArgumentParser(description="Deploy ComfyUI + Crystools + mandatory Drive tiered persistence on Colab VM.")
    parser.add_argument("--comfy-dir", default=COMFY_DIR)
    parser.add_argument("--drive-root", default=DRIVE_ROOT)
    parser.add_argument("--port", type=int, default=COMFY_PORT)
    args, _ = parser.parse_known_args()
    COMFY_DIR = args.comfy_dir
    DRIVE_ROOT = args.drive_root
    COMFY_PORT = args.port

    if not drive_is_writable():
        print(
            f"ERROR: Google Drive 未挂载或不可写 ({DRIVE_MYDRIVE})。\n"
            "必须先挂载 Google Drive 才能保存配置、工作流、插件清单与生成素材；\n"
            "请先在本机终端运行 `colab drivemount -s comfyui` 完成授权后再继续。",
            file=sys.stderr,
            flush=True,
        )
        sys.exit(1)

    if not shutil.which("aria2c"):
        subprocess.run(["apt-get", "update", "-qq"], check=False)
        subprocess.run(["apt-get", "install", "-y", "-qq", "aria2"], check=False)

    if not os.path.exists(os.path.join(COMFY_DIR, ".git")):
        run(["git", "clone", "--depth", "1", "https://github.com/comfyanonymous/ComfyUI.git", COMFY_DIR])
    else:
        print("ComfyUI already exists at", COMFY_DIR, flush=True)

    skip = {"torch", "torchvision", "torchaudio"}
    filter_requirements(os.path.join(COMFY_DIR, "requirements.txt"), "/tmp/comfy_reqs_filtered.txt", skip)
    pip_install_req_file("/tmp/comfy_reqs_filtered.txt")

    mgr_req = os.path.join(COMFY_DIR, "manager_requirements.txt")
    if os.path.exists(mgr_req):
        filter_requirements(mgr_req, "/tmp/comfy_mgr_reqs_filtered.txt", skip)
        pip_install_req_file("/tmp/comfy_mgr_reqs_filtered.txt")

    crystools_dir = os.path.join(COMFY_DIR, "custom_nodes", "ComfyUI-Crystools")
    if not os.path.exists(os.path.join(crystools_dir, ".git")):
        run(["git", "clone", "--depth", "1", "https://github.com/crystian/ComfyUI-Crystools.git", crystools_dir])
    ct_req = os.path.join(crystools_dir, "requirements.txt")
    if os.path.exists(ct_req):
        filter_requirements(ct_req, "/tmp/crystools_reqs_filtered.txt", skip)
        pip_install_req_file("/tmp/crystools_reqs_filtered.txt")

    uv_bin = shutil.which("uv")
    if uv_bin:
        run([uv_bin, "pip", "install", "--system", "--upgrade", "nvidia-ml-py"])
    else:
        run([sys.executable, "-m", "pip", "install", "-q", "--upgrade", "nvidia-ml-py"])

    run([
        sys.executable,
        "-c",
        "import torch, pynvml; assert torch.cuda.is_available(); pynvml.nvmlInit(); "
        "print('CUDA:', torch.__version__, 'GPU:', pynvml.nvmlDeviceGetName(pynvml.nvmlDeviceGetHandleByIndex(0)))",
    ])

    for sd in MODEL_SUBDIRS:
        os.makedirs(os.path.join(DRIVE_ROOT, "models", sd), exist_ok=True)
        view_parent = os.path.join(COMFY_DIR, "drive_models_view", sd)
        ensure_symlink(os.path.join(view_parent, "drive"), os.path.join(DRIVE_ROOT, "models", sd))
    for d in ("workflows", "output", "input", "user_backup"):
        os.makedirs(os.path.join(DRIVE_ROOT, d), exist_ok=True)

    ensure_symlink(os.path.join(COMFY_DIR, "output"), os.path.join(DRIVE_ROOT, "output"))
    ensure_symlink(os.path.join(COMFY_DIR, "input"), os.path.join(DRIVE_ROOT, "input"))
    ensure_symlink(os.path.join(COMFY_DIR, "user", "default", "workflows"), os.path.join(DRIVE_ROOT, "workflows"))

    for p in (
        os.path.join(COMFY_DIR, "extra_model_paths.yaml"),
        os.path.join(DRIVE_ROOT, "extra_model_paths.yaml"),
        os.path.join(DRIVE_ROOT, "extra_model_paths.drive.yaml"),
    ):
        with open(p, "w", encoding="utf-8") as f:
            f.write(DRIVE_VIEW_YAML)

    nodes_txt = os.path.join(DRIVE_ROOT, "custom_nodes.txt")
    existing_nodes = []
    if os.path.isfile(nodes_txt):
        with open(nodes_txt, encoding="utf-8") as nf:
            existing_nodes = [ln.strip() for ln in nf if ln.strip() and not ln.strip().startswith("#")]
    crystools_url = "https://github.com/crystian/ComfyUI-Crystools.git"
    if crystools_url not in existing_nodes:
        existing_nodes.append(crystools_url)
    with open(nodes_txt, "w", encoding="utf-8") as f:
        for u in dict.fromkeys(existing_nodes):
            f.write(f"{u}\n")

    backup_settings = os.path.join(DRIVE_ROOT, "user_backup", "comfy.settings.json")
    local_settings_dir = os.path.join(COMFY_DIR, "user", "default")
    local_settings = os.path.join(local_settings_dir, "comfy.settings.json")
    if os.path.isfile(backup_settings) and not os.path.exists(local_settings):
        os.makedirs(local_settings_dir, exist_ok=True)
        shutil.copy2(backup_settings, local_settings)

    write_exec(os.path.join(DRIVE_ROOT, "backup_comfyui.sh"), BACKUP_SH)
    write_exec(os.path.join(DRIVE_ROOT, "sync_model_to_local.sh"), SYNC_SH)
    write_exec("/content/sync_model_to_local.sh", SYNC_SH)
    write_exec(os.path.join(DRIVE_ROOT, "toggle_drive_models.sh"), TOGGLE_SH)
    write_exec("/content/toggle_drive_models.sh", TOGGLE_SH)
    write_exec(os.path.join(DRIVE_ROOT, "restore_comfyui.sh"), RESTORE_SH)
    for sp in (
        os.path.join(DRIVE_ROOT, "backup_comfyui.sh"),
        os.path.join(DRIVE_ROOT, "sync_model_to_local.sh"),
        "/content/sync_model_to_local.sh",
        os.path.join(DRIVE_ROOT, "toggle_drive_models.sh"),
        "/content/toggle_drive_models.sh",
        os.path.join(DRIVE_ROOT, "restore_comfyui.sh"),
    ):
        run(["bash", "-n", sp])
    print("Google Drive persistence & drive/ view configured at", DRIVE_ROOT, flush=True)

    help_out = subprocess.check_output([sys.executable, "main.py", "--help"], cwd=COMFY_DIR, text=True)
    cmd = [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", str(COMFY_PORT)]
    if "--enable-manager" in help_out:
        cmd.append("--enable-manager")
        open("/content/.comfyui_builtin_manager", "w").close()
    if "--enable-assets" in help_out:
        cmd.append("--enable-assets")

    pid_file = "/content/comfyui.pid"
    if os.path.exists(pid_file):
        try:
            old_pid = int(open(pid_file, encoding="utf-8").read().strip())
            os.kill(old_pid, signal.SIGTERM)
            time.sleep(1)
        except Exception:
            pass
    subprocess.run(["pkill", "-f", rf"main\.py --listen 127\.0\.0\.1 --port {COMFY_PORT}"], check=False)
    time.sleep(1)

    log_f = open("/content/comfyui.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        cmd,
        cwd=COMFY_DIR,
        stdin=subprocess.DEVNULL,
        stdout=log_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    with open(pid_file, "w", encoding="utf-8") as f:
        f.write(str(proc.pid))
    print(f"Started ComfyUI PID={proc.pid}: {' '.join(cmd)}", flush=True)

    no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 120
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = open("/content/comfyui.log", encoding="utf-8", errors="replace").read()[-3000:]
            raise RuntimeError(f"ComfyUI exited unexpectedly:\n{tail}")
        try:
            with no_proxy_opener.open(f"http://127.0.0.1:{COMFY_PORT}/system_stats", timeout=2) as r:
                if r.status == 200:
                    ready = True
                    break
        except Exception:
            pass
        time.sleep(2)
    assert ready, "Timed out waiting for ComfyUI HTTP 200"

    if not shutil.which("cloudflared"):
        run([
            "curl", "-fsSL", "-o", "/usr/local/bin/cloudflared",
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
        ])
        os.chmod("/usr/local/bin/cloudflared", 0o755)

    cf_pid_file = "/content/cloudflared.pid"
    cf_alive = False
    if os.path.exists(cf_pid_file):
        try:
            os.kill(int(open(cf_pid_file).read().strip()), 0)
            cf_alive = True
        except Exception:
            pass

    if not cf_alive:
        cf_log = open("/content/cloudflared.log", "w", encoding="utf-8")
        cf_proc = subprocess.Popen(
            ["cloudflared", "tunnel", "--url", f"http://127.0.0.1:{COMFY_PORT}", "--no-autoupdate"],
            cwd="/content",
            stdin=subprocess.DEVNULL,
            stdout=cf_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        with open(cf_pid_file, "w", encoding="utf-8") as f:
            f.write(str(cf_proc.pid))
        url_re = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
        for _ in range(45):
            txt = open("/content/cloudflared.log", encoding="utf-8", errors="replace").read()
            m = url_re.search(txt)
            if m:
                with open("/content/comfyui_url.txt", "w", encoding="utf-8") as uf:
                    uf.write(m.group(0) + "\n")
                print("Fallback cloudflared URL:", m.group(0), flush=True)
                break
            time.sleep(1)

    print("DEPLOY_COMFYUI_VM_DONE", flush=True)


if __name__ == "__main__":
    main()
