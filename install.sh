#!/usr/bin/env bash
# JClarity installer for Linux / macOS: Python venv + dependencies + Slang (slangc) + FFmpeg check + self-check.
set -euo pipefail
cd "$(dirname "$0")"

step() { printf '\n\033[36m==> %s\033[0m\n' "$1"; }
ok()   { printf '    \033[32m[OK]\033[0m %s\n' "$1"; }
warn() { printf '    \033[33m[!]\033[0m %s\n' "$1"; }

step "Checking Python 3.10+"
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PY="$c"; break; fi
  done
fi
[ -n "$PY" ] || { echo "Python 3.10+ not found. Install it (apt install python3 python3-venv | brew install python)."; exit 1; }
ok "Using $($PY --version) ($PY)"

step "Creating .venv and installing Python dependencies"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e ".[dev]"
ok "Python dependencies installed (incl. MCP SDK)"

find_tool() { .venv/bin/python -c "from jclarity.tools_locator import find_$1; print(find_$1() or '')" 2>/dev/null || true; }

step "Checking FFmpeg"
FF="$(find_tool ffmpeg)"
if [ -n "$FF" ]; then ok "FFmpeg found: $FF"; else
  warn "FFmpeg not found (apt install ffmpeg | brew install ffmpeg). Falling back to a bundled static build (imageio-ffmpeg)..."
  .venv/bin/python -m pip install imageio-ffmpeg || true
  FF="$(find_tool ffmpeg)"
  [ -n "$FF" ] && ok "FFmpeg ready: $FF" || warn "FFmpeg is missing: video export will be unavailable."
fi

step "Checking Shader Slang compiler (slangc)"
SL="$(find_tool slangc)"
if [ -n "$SL" ]; then ok "slangc found: $SL"; else
  warn "slangc not found. Downloading the latest release from GitHub..."
  OS="$(uname -s)"; ARCH="$(uname -m)"
  URL="$(.venv/bin/python - "$OS" "$ARCH" <<'PYEOF'
import json, re, sys, urllib.request
os_name, arch = sys.argv[1], sys.argv[2]
req = urllib.request.Request("https://api.github.com/repos/shader-slang/slang/releases/latest", headers={"User-Agent": "JClarity-Installer"})
rel = json.load(urllib.request.urlopen(req, timeout=30))
names = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
if os_name == "Darwin":
    wanted = [rf"^slang-[0-9.]+-macos-{'aarch64' if arch == 'arm64' else 'x86_64'}\.(zip|tar\.gz)$"]
else:
    cpu = "aarch64" if arch in ("aarch64", "arm64") else "x86_64"
    # the glibc-2.27 build runs on old and new distributions alike
    wanted = [rf"^slang-[0-9.]+-linux-{cpu}-glibc-2\.27\.tar\.gz$", rf"^slang-[0-9.]+-linux-{cpu}\.tar\.gz$"]
for pat in wanted:
    for n, u in names.items():
        if re.match(pat, n):
            print(u); raise SystemExit
PYEOF
)" || true
  if [ -z "$URL" ]; then
    warn "Could not pick a Slang build automatically. Download it from https://github.com/shader-slang/slang/releases into .tools/slang"
  else
    mkdir -p .tools/slang
    echo "    Downloading $URL"
    curl -fL --progress-bar -o .tools/slang_dl "$URL"
    case "$URL" in
      *.zip) unzip -q -o .tools/slang_dl -d .tools/slang ;;
      *)     tar -xzf .tools/slang_dl -C .tools/slang ;;
    esac
    rm -f .tools/slang_dl
    chmod +x .tools/slang/bin/* 2>/dev/null || true
    SL="$(find_tool slangc)"
    [ -n "$SL" ] && ok "Slang installed: $SL" || warn "Slang was unpacked, but slangc was not found under .tools/slang"
  fi
fi

step "Environment check"
.venv/bin/python run.py --check || true
echo
echo "Linux without a display: server-side rendering needs EGL (apt install libegl1 libgl1 libgles2 mesa-utils-bin)."
step "Done. Start with ./run.sh"
