"""Pinned Chroma ONNX export of sentence-transformers/all-MiniLM-L6-v2."""

import hashlib
import io
import tarfile
from functools import cache

import httpx

from services.retrieval.corpus import ROOT

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "913d7300ceae3b2dbc2c50d1de4baacab4be7b9380491c27fab7418616a16ec3"
URL = "https://chroma-onnx-models.s3.us-east-1.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz"
DIRECTORY = ROOT / ".cache" / REVISION
FILES = {
    "model.onnx": "4f148ba8ae9c2c7fbee4af2b132db8d06c6a6545b47fc83bbb98c3d22b8393e6",
    # Public file hashes, not secrets: gitleaks reads "token" in the file name as a key.
    "tokenizer.json": "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0",  # gitleaks:allow
}


def prepare() -> None:
    if not all((DIRECTORY / name).is_file() for name in FILES):
        response = httpx.get(URL, timeout=60)
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest() != REVISION:
            raise ValueError("Unexpected model archive")
        DIRECTORY.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as archive:
            for name in FILES:
                member = archive.extractfile("onnx/" + name)
                if member is None:
                    raise ValueError(name)
                (DIRECTORY / name).write_bytes(member.read())
    verify()


def verify() -> None:
    for name, digest in FILES.items():
        if hashlib.sha256((DIRECTORY / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unverified model file: {name}")


class Encoder:
    def __init__(self) -> None:
        import onnxruntime as ort  # type: ignore[import-untyped]
        from tokenizers import Padding, Tokenizer, Truncation

        verify()
        spec = Tokenizer.from_file(str(DIRECTORY / "tokenizer.json"))
        spec.truncation = Truncation(max_length=256)
        spec.padding = Padding(pad_id=0, pad_token="[PAD]")  # noqa: S106 - a vocabulary token, not a password
        self.tokenizer = spec.compile()
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(DIRECTORY / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )

    def encode(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        vectors: list[list[float]] = []
        for start in range(0, len(texts), 16):
            batch = self.tokenizer.encode_batch(texts[start : start + 16])
            mask = np.array([item.attention_mask for item in batch], dtype=np.int64)
            inputs = {
                "input_ids": np.array([item.ids for item in batch], dtype=np.int64),
                "attention_mask": mask,
                "token_type_ids": np.zeros_like(mask),
            }
            hidden = np.asarray(self.session.run(None, inputs)[0])
            # Average real tokens only, then normalize so a dot product gives cosine similarity.
            pooled = (hidden * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
            vectors.extend((pooled / np.linalg.norm(pooled, axis=1, keepdims=True)).tolist())
        return vectors


@cache
def encoder() -> Encoder:
    return Encoder()


if __name__ == "__main__":
    prepare()
