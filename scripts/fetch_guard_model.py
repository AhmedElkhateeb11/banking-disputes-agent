"""Download the injection classifier for the input guard and check every file against a pinned hash.

python -m scripts.fetch_guard_model [folder]

Wolf Defender Edge v2.2 by Patronus Studio, Apache-2.0, int8 ONNX (58 MB). The hashes were taken from the
publisher's quantization manifest and from the files of the v2.2 tag. A file that does not match is deleted.
"""

import hashlib
import sys
from pathlib import Path

import httpx

REPO = "https://huggingface.co/patronus-studio/wolf-defender-prompt-injection-edge/resolve/v2.2/"
FILES = {
    "model.onnx": (
        "onnx/int8_int4_embeddings/model.onnx",
        "05bf55cfcb2c858be4f9eae1d4e6b25bc7d8f6cc83c101f380c4ecb603bf5e53",
    ),
    "tokenizer.json": (
        "tokenizer.json",
        "b3f42c219f2199c2c79649d4a8dee96a1868db65f15ab83fc47978a485e1ade3",
    ),
    "tokenizer_config.json": (
        "tokenizer_config.json",
        "a610934a0c3e4f0287078cfaf77b6931fd13598445d27f860cc436b8bf2c4454",
    ),
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, (source, expected) in FILES.items():
        target = folder / name
        if target.is_file() and digest(target) == expected:
            continue
        with httpx.stream("GET", REPO + source, follow_redirects=True, timeout=120) as response:
            response.raise_for_status()
            with target.open("wb") as out:
                for chunk in response.iter_bytes():
                    out.write(chunk)
        if digest(target) != expected:
            target.unlink()
            raise SystemExit(f"{name}: hash mismatch, file removed")
        print(f"{name}: ok")


if __name__ == "__main__":
    fetch(Path(sys.argv[1] if len(sys.argv) > 1 else ".cache/guard-model"))
