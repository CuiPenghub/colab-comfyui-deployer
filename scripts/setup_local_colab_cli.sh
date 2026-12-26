#!/usr/bin/env bash
set -euo pipefail

# 在本机创建独立且架构正确的 google-colab-cli 虚拟环境：
# 1) 前置探测本地代理端口（避免 pip install 与后续请求受 TUN Fake-IP 影响）
# 2) Apple Silicon 下优先原生 arm64 Python（避免 Rosetta 架构错配）
# 3) macOS 免 sudo 注入 certifi 根证书 hook
# 4) 检查 PATH 与安全探测登录态（未登录时不触发阻塞式 input()）

VENV_DIR="${COLAB_CLI_VENV:-$HOME/.local/share/google-colab-cli}"
BIN_DIR="${COLAB_CLI_BIN_DIR:-$HOME/.local/bin}"
BIN_LINK="$BIN_DIR/colab"
OS_NAME="$(uname -s)"
HOST_ARCH="$(uname -m)"

pick_native_python() {
  if [ "$OS_NAME" = "Darwin" ] && [ "$HOST_ARCH" = "arm64" ]; then
    for cand in \
      /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
      /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
      /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
      /opt/homebrew/bin/python3 \
      "$(command -v python3 || true)"; do
      [ -n "$cand" ] && [ -x "$cand" ] || continue
      if [ "$("$cand" -c 'import platform; print(platform.machine())' 2>/dev/null || true)" = "arm64" ]; then
        echo "$cand"
        return 0
      fi
    done
    echo "ERROR: Apple Silicon (arm64) Mac detected, but no native arm64 python3 found (avoid Rosetta x86_64)." >&2
    return 1
  fi

  local py
  py="$(command -v python3 || true)"
  if [ -z "$py" ] || [ ! -x "$py" ]; then
    echo "ERROR: python3 not found. Please install Python 3.10+ (e.g. Homebrew, python.org, or apt install python3 python3-venv)." >&2
    return 1
  fi
  echo "$py"
}

detect_proxy() {
  local py_exec="$1"
  local existing="${HTTPS_PROXY:-${https_proxy:-${HTTP_PROXY:-${http_proxy:-}}}}"
  if [ -n "$existing" ]; then
    echo "$existing"
    return 0
  fi
  for port in 7890 7897 6152 1087 10809; do
    if "$py_exec" -c "import socket; s=socket.create_connection(('127.0.0.1', $port), 0.3); s.close()" 2>/dev/null; then
      echo "http://127.0.0.1:$port"
      return 0
    fi
  done
  return 1
}

PY_BIN="$(pick_native_python)"
echo "[setup] Host OS=$OS_NAME arch=$HOST_ARCH python=$PY_BIN"

PROXY_URL="$(detect_proxy "$PY_BIN" || true)"
if [ -n "$PROXY_URL" ]; then
  export HTTP_PROXY="$PROXY_URL" HTTPS_PROXY="$PROXY_URL"
  export http_proxy="$PROXY_URL" https_proxy="$PROXY_URL"
  echo "DETECTED_PROXY=$PROXY_URL"
  echo "[net] Using local proxy for pip & colab: $PROXY_URL"
else
  echo "DETECTED_PROXY=NONE"
  echo "[net] No local HTTP/mixed proxy port detected (direct network)."
fi

mkdir -p "$BIN_DIR" "$(dirname "$VENV_DIR")"

if [ -x "$VENV_DIR/bin/python" ]; then
  if [ "$OS_NAME" = "Darwin" ] && [ "$HOST_ARCH" = "arm64" ]; then
    venv_arch="$("$VENV_DIR/bin/python" -c 'import platform; print(platform.machine())' 2>/dev/null || true)"
    if [ "$venv_arch" != "arm64" ]; then
      echo "[setup] Removing non-arm64 venv ($venv_arch) at $VENV_DIR..."
      rm -rf "$VENV_DIR"
    fi
  fi
fi

if [ ! -x "$VENV_DIR/bin/python" ]; then
  echo "[setup] Creating venv at $VENV_DIR..."
  if ! "$PY_BIN" -m venv "$VENV_DIR"; then
    echo "ERROR: Failed to create venv at $VENV_DIR." >&2
    if [ "$OS_NAME" = "Linux" ]; then
      echo "Hint (Debian/Ubuntu/WSL2): sudo apt-get update && sudo apt-get install -y python3-venv" >&2
    fi
    exit 1
  fi
fi

echo "[setup] Installing/upgrading google-colab-cli & certifi..."
"$VENV_DIR/bin/python" -m pip install -q --upgrade pip certifi google-colab-cli
ln -sfn "$VENV_DIR/bin/colab" "$BIN_LINK"
echo "COLAB_BIN=$BIN_LINK"

case ":$PATH:" in
  *":$BIN_DIR:"*)
    echo "[path] $BIN_DIR is already in PATH."
    ;;
  *)
    echo "[path] NOTICE: $BIN_DIR is NOT in current PATH."
    echo "       Run in this shell: export PATH=\"$BIN_DIR:\$PATH\""
    echo "       Or persist in ~/.zshrc / ~/.bashrc: echo 'export PATH=\"$HOME/.local/bin:\$PATH\"' >> ~/.zshrc"
    ;;
esac

# macOS Python 3.x 官方安装包默认无 root 权限修改系统 OpenSSL 目录时，
# 写入免 sudo 的 site-packages 启动 hook，让请求与 websocket 自动读取 certifi CA。
"$VENV_DIR/bin/python" - <<'PY'
import os, site, ssl

needs_fix = False
try:
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) == 0:
        needs_fix = True
except Exception:
    needs_fix = True

if not needs_fix:
    print("[ssl] Default CA trust store already populated.")
else:
    hook_code = (
        "import os\n"
        "try:\n"
        "    import certifi\n"
        "    ca = certifi.where()\n"
        "    if os.path.exists(ca):\n"
        "        os.environ.setdefault('SSL_CERT_FILE', ca)\n"
        "        os.environ.setdefault('REQUESTS_CA_BUNDLE', ca)\n"
        "except Exception:\n"
        "    pass\n"
    )
    targets = []
    for p in site.getsitepackages():
        if os.path.isdir(p) and os.access(p, os.W_OK):
            targets.append(p)
    user_sp = site.getusersitepackages()
    os.makedirs(user_sp, exist_ok=True)
    if os.access(user_sp, os.W_OK):
        targets.append(user_sp)

    for sp in dict.fromkeys(targets):
        with open(os.path.join(sp, "_certifi_ca_fix.py"), "w", encoding="utf-8") as f:
            f.write(hook_code)
        with open(os.path.join(sp, "_certifi_ca_fix.pth"), "w", encoding="utf-8") as f:
            f.write("import _certifi_ca_fix\n")
        print(f"[ssl] Installed non-invasive certifi hook in {sp}")
PY

echo "[check] colab version:"
"$BIN_LINK" version

PROXY_PREFIX=""
if [ -n "$PROXY_URL" ]; then
  PROXY_PREFIX="HTTP_PROXY=$PROXY_URL HTTPS_PROXY=$PROXY_URL "
fi

print_login_instructions() {
  echo ""
  echo "[next] Please run ONE of the following commands in your OWN interactive terminal:"
  echo "  1) Desktop (recommended, browser copy-paste code):"
  echo "     ${PROXY_PREFIX}$BIN_LINK --auth=oauth2 sessions"
  echo "     (Open the printed Google URL in your browser, approve, and paste the authorization code back.)"
  echo "  2) Headless Linux / WSL2 without desktop keyring (gcloud ADC with 4 scopes):"
  echo "     ${PROXY_PREFIX}gcloud auth application-default login --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory"
  echo "     ${PROXY_PREFIX}$BIN_LINK --auth=adc sessions"
}

echo "[check] Checking existing credentials (non-blocking)..."
HAS_CREDS="$("$VENV_DIR/bin/python" - <<'PY'
import os

found = False
try:
    from colab_cli import auth as colab_auth
    fn = getattr(colab_auth, "_get_token_from_keyring", None)
    if callable(fn) and fn():
        found = True
except Exception:
    pass

legacy_tok = os.path.expanduser("~/.config/colab-cli/token.json")
if os.path.isfile(legacy_tok) and os.path.getsize(legacy_tok) > 0:
    found = True

gac = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or os.path.expanduser(
    "~/.config/gcloud/application_default_credentials.json"
)
if gac and os.path.isfile(gac) and os.path.getsize(gac) > 0:
    found = True

print("YES" if found else "NO")
PY
)"

if [ "$HAS_CREDS" = "YES" ]; then
  if "$BIN_LINK" whoami </dev/null; then
    echo "AUTH_STATUS=SIGNED_IN"
  elif "$BIN_LINK" --auth=adc whoami </dev/null 2>/dev/null; then
    echo "AUTH_STATUS=SIGNED_IN_ADC"
    echo "[auth] ADC credentials valid (pass --auth=adc to colab commands)."
  else
    echo "AUTH_STATUS=NEEDS_REAUTH"
    print_login_instructions
  fi
else
  echo "AUTH_STATUS=NOT_SIGNED_IN"
  print_login_instructions
fi
