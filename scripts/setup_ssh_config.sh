#!/usr/bin/env bash
set -euo pipefail

# 幂等配置 Colab 专用 SSH 密钥 (~/.ssh/colab_ed25519) 与 ~/.ssh/config 片段，
# 检测本机端口占用，并输出低延迟压缩隧道启动命令（不触碰用户已有密钥与其他 Host 配置）。

SESSION="comfyui"
LOCAL_PORT="8188"
REMOTE_PORT="8188"
COLAB_BIN="${COLAB_BIN:-}"
PROXY_MODE="${PROXY_MODE:-auto}"

usage() {
  cat <<'EOF'
Usage: setup_ssh_config.sh [OPTIONS]

Options:
  --session <name>       Colab session name (default: comfyui)
  --port <local_port>    Local forwarded port (default: 8188)
  --remote-port <port>   Remote ComfyUI port on VM (default: 8188)
  --colab-bin <path>     Path to colab CLI binary (default: $HOME/.local/bin/colab or PATH)
  --proxy <auto|none|URL> Proxy setting for ProxyCommand (default: auto)
  -h, --help             Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --session)
      [ "$#" -ge 2 ] || { echo "ERROR: --session requires a value" >&2; exit 1; }
      SESSION="$2"; shift 2 ;;
    --port)
      [ "$#" -ge 2 ] || { echo "ERROR: --port requires a value" >&2; exit 1; }
      LOCAL_PORT="$2"; shift 2 ;;
    --remote-port)
      [ "$#" -ge 2 ] || { echo "ERROR: --remote-port requires a value" >&2; exit 1; }
      REMOTE_PORT="$2"; shift 2 ;;
    --colab-bin)
      [ "$#" -ge 2 ] || { echo "ERROR: --colab-bin requires a value" >&2; exit 1; }
      COLAB_BIN="$2"; shift 2 ;;
    --proxy)
      [ "$#" -ge 2 ] || { echo "ERROR: --proxy requires a value" >&2; exit 1; }
      PROXY_MODE="$2"; shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      usage >&2
      exit 1 ;;
  esac
done

for cmd in ssh ssh-keygen python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: Required command '$cmd' not found in PATH." >&2
    exit 1
  fi
done

if [ -z "$COLAB_BIN" ]; then
  if [ -x "$HOME/.local/bin/colab" ]; then
    COLAB_BIN="$HOME/.local/bin/colab"
  else
    COLAB_BIN="$(command -v colab || true)"
  fi
elif [ ! -x "$COLAB_BIN" ]; then
  COLAB_BIN="$(command -v "$COLAB_BIN" || true)"
fi

if [ -z "$COLAB_BIN" ] || [ ! -x "$COLAB_BIN" ]; then
  echo "ERROR: colab CLI executable not found. Run setup_local_colab_cli.sh first or pass --colab-bin." >&2
  exit 1
fi

COLAB_BIN="$(python3 -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "$COLAB_BIN")"

detect_proxy() {
  local existing="${HTTPS_PROXY:-${https_proxy:-${HTTP_PROXY:-${http_proxy:-}}}}"
  if [ -n "$existing" ]; then
    echo "$existing"
    return 0
  fi
  for port in 7890 7897 6152 1087 10809; do
    if python3 -c "import socket; s=socket.create_connection(('127.0.0.1', $port), 0.3); s.close()" 2>/dev/null; then
      echo "http://127.0.0.1:$port"
      return 0
    fi
  done
  return 1
}

PROXY_URL=""
case "$PROXY_MODE" in
  none|NONE|off|OFF)
    PROXY_URL="" ;;
  auto|AUTO)
    PROXY_URL="$(detect_proxy || true)" ;;
  *)
    PROXY_URL="$PROXY_MODE" ;;
esac

SSH_DIR="$HOME/.ssh"
KEY_PATH="$SSH_DIR/colab_ed25519"
CFG_PATH="$SSH_DIR/config"
SSH_HOST="colab-$SESSION"

mkdir -p "$SSH_DIR"
chmod 700 "$SSH_DIR"

if [ ! -f "$KEY_PATH" ]; then
  ssh-keygen -t ed25519 -N "" -f "$KEY_PATH" -C "$SSH_HOST" >/dev/null
  echo "[ssh] Generated new dedicated key: $KEY_PATH"
else
  echo "[ssh] Reusing existing dedicated key: $KEY_PATH"
fi
chmod 600 "$KEY_PATH"
[ -f "${KEY_PATH}.pub" ] && chmod 644 "${KEY_PATH}.pub"

python3 - "$CFG_PATH" "$SESSION" "$SSH_HOST" "$KEY_PATH" "$COLAB_BIN" "$PROXY_URL" <<'PY'
import os
import re
import shlex
import shutil
import sys

cfg_path, session, ssh_host, key_path, colab_bin, proxy_url = sys.argv[1:7]

begin_marker = f"# BEGIN colab-comfyui-deployer:{session}"
end_marker = f"# END colab-comfyui-deployer:{session}"

proxy_prefix = ""
if proxy_url:
    p_q = shlex.quote(proxy_url)
    proxy_prefix = f"env HTTP_PROXY={p_q} HTTPS_PROXY={p_q} "

proxy_cmd = f'{proxy_prefix}"{colab_bin}" ssh --proxy-mode -s {shlex.quote(session)} --identity "{key_path}"'

block = "\n".join([
    begin_marker,
    f"Host {ssh_host}",
    "  HostName colab-runtime",
    "  User root",
    f"  IdentityFile {key_path}",
    "  IdentitiesOnly yes",
    "  Compression yes",
    "  StrictHostKeyChecking no",
    "  UserKnownHostsFile /dev/null",
    "  LogLevel ERROR",
    "  ServerAliveInterval 30",
    "  ServerAliveCountMax 3",
    f"  ProxyCommand {proxy_cmd}",
    end_marker,
]) + "\n"

existing = ""
if os.path.exists(cfg_path):
    shutil.copy2(cfg_path, f"{cfg_path}.bak.colab-comfyui")
    os.chmod(f"{cfg_path}.bak.colab-comfyui", 0o600)
    with open(cfg_path, encoding="utf-8") as f:
        existing = f.read()

lines = existing.splitlines(keepends=True)

# 1. 移除已有的托管标记块（如有）
cleaned = []
in_managed = False
for line in lines:
    stripped = line.strip()
    if stripped == begin_marker:
        in_managed = True
        continue
    if stripped == end_marker:
        in_managed = False
        continue
    if not in_managed:
        cleaned.append(line)

# 2. 若存在手工编写的同名 Host <ssh_host> 段落，同样清理避免重复冲突
final_lines = []
skip_host_stanza = False
host_exact_re = re.compile(r"^\s*Host\s+" + re.escape(ssh_host) + r"(?:\s*(?:#.*)?)?$", re.IGNORECASE)
any_stanza_re = re.compile(r"^\s*(Host|Match)\s+", re.IGNORECASE)

for line in cleaned:
    if skip_host_stanza:
        if any_stanza_re.match(line):
            skip_host_stanza = False
        else:
            continue
    if host_exact_re.match(line):
        skip_host_stanza = True
        continue
    final_lines.append(line)

body = "".join(final_lines).rstrip("\n")
new_content = f"{body}\n\n{block}" if body else block

with open(cfg_path, "w", encoding="utf-8") as f:
    f.write(new_content)
os.chmod(cfg_path, 0o600)
print(f"[ssh] Updated {cfg_path} cleanly (mode 0600) for Host {ssh_host}")
PY

PORT_STATUS="$(python3 - "$LOCAL_PORT" <<'PY'
import socket, sys
port = int(sys.argv[1])
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(("127.0.0.1", port))
    print("FREE")
except OSError:
    print("IN_USE")
finally:
    s.close()
PY
)"

echo "SSH_HOST=$SSH_HOST"
echo "LOCAL_PORT=$LOCAL_PORT"
echo "REMOTE_PORT=$REMOTE_PORT"
echo "DETECTED_PROXY=${PROXY_URL:-NONE}"
echo "PORT_STATUS=$PORT_STATUS"
if [ "$PORT_STATUS" != "FREE" ]; then
  echo "[warn] Local port 127.0.0.1:$LOCAL_PORT is already in use!"
  echo "       Free it (e.g. kill existing SSH tunnel) or re-run with: --port $((LOCAL_PORT + 1))"
fi
echo "TUNNEL_CMD=ssh -C -N -L 127.0.0.1:${LOCAL_PORT}:127.0.0.1:${REMOTE_PORT} -o ExitOnForwardFailure=yes ${SSH_HOST}"
