"""Fetch the STT evaluation corpus into a user cache (never into the repository).

Corpus: 73 utterances from LibriSpeech dev-clean (read English speech by real
speakers), as packaged in ``hf-internal-testing/librispeech_asr_dummy``.
LibriSpeech: V. Panayotov, G. Chen, D. Povey, S. Khudanpur, "LibriSpeech: an ASR
corpus based on public domain audio books", ICASSP 2015. Licence: CC BY 4.0
(https://www.openslr.org/12).

Usage (pyarrow is needed only by this script, not by LiveDesk):

    uv run --with pyarrow python scripts/fetch_stt_corpus.py [--dest DIR]

It writes ``<dest>/<id>.flac`` and ``<dest>/manifest.json``
(id, file, reference text, speaker).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

URL = (
    "https://huggingface.co/datasets/hf-internal-testing/librispeech_asr_dummy/"
    "resolve/main/clean/validation-00000-of-00001.parquet"
)
SHA256 = "4e69a06fa5edc90921e5e7e39a7084881f8b3ed9c805c574f4f39c6fde27c603"
DEFAULT_DEST = Path.home() / ".cache/livedesk/corpus/librispeech-dev-clean-73"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    args = ap.parse_args()
    dest: Path = args.dest
    dest.mkdir(parents=True, exist_ok=True)
    parquet = dest / "source.parquet"
    if not parquet.exists() or _sha(parquet) != SHA256:
        print(f"downloading {URL}")
        with urllib.request.urlopen(URL, timeout=60) as resp:
            parquet.write_bytes(resp.read())
    if _sha(parquet) != SHA256:
        print("checksum mismatch: refusing to use the corpus", file=sys.stderr)
        return 1
    import pyarrow.parquet as pq

    manifest = []
    for row in pq.read_table(parquet).to_pylist():
        name = f"{row['id']}.flac"
        (dest / name).write_bytes(row["audio"]["bytes"])
        manifest.append(
            {"id": row["id"], "file": name, "text": row["text"], "speaker": row["speaker_id"]}
        )
    (dest / "manifest.json").write_text(
        json.dumps(
            {
                "source": URL,
                "sha256": SHA256,
                "licence": "CC BY 4.0 (LibriSpeech)",
                "utterances": manifest,
            },
            indent=1,
        )
    )
    print(f"{len(manifest)} utterances in {dest}")
    return 0


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


if __name__ == "__main__":
    sys.exit(main())
