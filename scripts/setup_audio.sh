#!/usr/bin/env bash
# Set up real audio input/output for LiveDesk without sudo.
#
# 1. installs the `audio` extra (sounddevice + pulsectl) into the project .venv;
# 2. on Linux, if libpulse is missing (typical on a minimal WSL image), downloads the
#    official Debian/Ubuntu packages with `apt-get download` (no root) and unpacks them
#    with `dpkg -x` (no maintainer scripts run) into .local-libs/audio/. The PulseAudio
#    backend loads them from there. Nothing outside the project is modified.
#
# WSL2/WSLg: the Windows default microphone and speaker appear as RDPSource/RDPSink
# through the WSLg PulseAudio server (PULSE_SERVER=unix:/mnt/wslg/PulseServer).
# macOS/Windows: step 1 is enough; sounddevice bundles PortAudio.
set -euo pipefail
cd "$(dirname "$0")/.."
uv sync --inexact --extra audio  # --inexact: keep any other extras installed

if [ "$(uname -s)" != "Linux" ]; then
  echo "audio extra installed (no system-library check needed on $(uname -s))"; exit 0
fi
if /sbin/ldconfig -p 2>/dev/null | grep -q "libpulse-simple.so.0"; then
  echo "system libpulse found: OK"; exit 0
fi
if ! command -v apt-get >/dev/null || ! command -v dpkg >/dev/null; then
  echo "libpulse is missing and apt-get/dpkg are not available: install libpulse0" >&2
  echo "(or your distribution's PulseAudio/PipeWire client library), then rerun." >&2
  exit 1
fi
# libpulse0 and the libraries it links that minimal images lack. Names with a t64
# suffix exist on Ubuntu 24.04+; older releases use the plain names.
pick() { apt-cache show "$1" >/dev/null 2>&1 && echo "$1" || echo "$2"; }
pkgs="libpulse0 libsndfile1 libasyncns0 libvorbis0a libvorbisenc2 libogg0 libopus0 libmp3lame0"
pkgs="$pkgs $(pick libflac12t64 libflac12) $(pick libmpg123-0t64 libmpg123-0)"
mkdir -p .local-libs/audio-debs
# shellcheck disable=SC2086  # word splitting of the package list is intended
(cd .local-libs/audio-debs && apt-get download $pkgs)
for d in .local-libs/audio-debs/*.deb; do dpkg -x "$d" .local-libs/audio; done
echo "libpulse unpacked into .local-libs/audio (project-local)"
uv run livedesk devices
