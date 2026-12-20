#!/usr/bin/env bash
# Set up the sandboxed Chromium used by the `browser` extra, without sudo (D-028).
#
# 1. installs Playwright's headless Chromium into ~/.cache/ms-playwright;
# 2. on Linux, if Chromium's shared libraries are missing (typical on a minimal WSL
#    image), downloads the official Debian/Ubuntu packages with `apt-get download`
#    (no root) and unpacks them with `dpkg -x` (no maintainer scripts run) into
#    .local-libs/, which the browser adapter adds to Chromium's LD_LIBRARY_PATH.
#
# macOS needs only step 1. On Linux distributions without apt-get, install the
# missing libraries with your package manager (or `sudo uv run playwright
# install-deps chromium`) and rerun this script.
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync --inexact --extra browser  # --inexact: keep any other extras installed
uv run playwright install chromium

if [ "$(uname -s)" != "Linux" ]; then
  echo "Chromium installed (no system-library check needed on $(uname -s))"; exit 0
fi

shell=$(find "$HOME/.cache/ms-playwright" -path '*chromium_headless_shell-*' \
  -name chrome-headless-shell -type f 2>/dev/null | sort | tail -1)
if [ -z "$shell" ]; then
  echo "cannot find Playwright's chrome-headless-shell under ~/.cache/ms-playwright" >&2
  exit 1
fi
missing=$(ldd "$shell" | awk '/not found/ {print $1}')
if [ -z "$missing" ]; then
  echo "Chromium libraries OK"; exit 0
fi
echo "missing system libraries: $missing"
if ! command -v apt-get >/dev/null || ! command -v dpkg >/dev/null; then
  echo "apt-get/dpkg not available: install the libraries above with your package" >&2
  echo "manager (or: sudo uv run playwright install-deps chromium), then rerun." >&2
  exit 1
fi
arch=$(dpkg --print-architecture)
case "$arch" in
  amd64) triplet=x86_64-linux-gnu ;;
  arm64) triplet=aarch64-linux-gnu ;;
  *) echo "unsupported architecture for the project-local fallback: $arch" >&2; exit 1 ;;
esac
# Ubuntu 24.04+ renamed libasound2 to libasound2t64 (64-bit time_t transition).
asound=libasound2t64
apt-cache show "$asound" >/dev/null 2>&1 || asound=libasound2
mkdir -p .local-libs/debs
(cd .local-libs/debs && apt-get download libnspr4 libnss3 "$asound")
for d in .local-libs/debs/*.deb; do dpkg -x "$d" .local-libs/root; done
libdir="$PWD/.local-libs/root/usr/lib/$triplet"
if LD_LIBRARY_PATH="$libdir" ldd "$shell" | grep "not found"; then
  echo "still missing libraries (see above)" >&2; exit 1
fi
echo "Chromium libraries OK (project-local: $libdir)"
if [ "$triplet" != "x86_64-linux-gnu" ]; then
  echo "set LIVEDESK_BROWSER_LIBS=$libdir before running LiveDesk"
fi
