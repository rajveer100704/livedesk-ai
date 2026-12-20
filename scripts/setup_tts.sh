#!/usr/bin/env bash
# Optional local text-to-speech: the Piper engine and one voice (D-035, docs/AUDIO_PIPELINE.md).
#
# Piper (piper-tts) is licensed GPL-3.0-or-later. LiveDesk is Apache-2.0 and does not
# bundle, declare or lock it: this script installs it into this checkout's .venv only,
# after you accept its licence. The voice (en_US-ljspeech-medium) was trained on the
# public-domain LJ Speech dataset; it goes to ~/.cache/livedesk/voices, never the repo.
#
#   scripts/setup_tts.sh               # asks before installing
#   scripts/setup_tts.sh --accept-gpl  # non-interactive
set -euo pipefail

PIPER_VERSION="1.9.2"
REVISION="c6f97394e50f7b497d4c739188a49a0f1b532767"
BASE="https://huggingface.co/rhasspy/piper-voices/resolve/${REVISION}/en/en_US/ljspeech/medium"
DEST="${LIVEDESK_VOICE_DIR:-$HOME/.cache/livedesk/voices}"

cd "$(dirname "$0")/.."

echo "Piper TTS ${PIPER_VERSION} is licensed GPL-3.0-or-later (https://github.com/OHF-Voice/piper1-gpl)."
echo "It will be installed into this project's .venv only; LiveDesk itself stays Apache-2.0."
if [[ "${1:-}" != "--accept-gpl" ]]; then
  read -r -p "Install it? [y/N] " answer
  [[ "$answer" == [yY]* ]] || { echo "not installed"; exit 1; }
fi

uv pip install "piper-tts==${PIPER_VERSION}"

mkdir -p "$DEST"
for f in en_US-ljspeech-medium.onnx en_US-ljspeech-medium.onnx.json MODEL_CARD; do
  [[ -s "$DEST/$f" ]] || curl -fsSL -o "$DEST/$f" "$BASE/$f"
done
(
  cd "$DEST"
  sha256sum -c - <<SUMS
6f52a751e2349abe7a76735eb09dc1875298c77ea2342ffd2fef79ff81b87f22  en_US-ljspeech-medium.onnx
141d612cc0a95ed7efc1ca936b845c2364967f2e9217c5dbfcf69fc4d6c65860  en_US-ljspeech-medium.onnx.json
SUMS
)
echo "voice ready in $DEST. Try: uv run livedesk tts-test \"Hello from LiveDesk.\""
