"""Pinned CPU MiniLM encoder. Only the explicit setup command downloads files."""
import hashlib
import os
import platform
from functools import lru_cache
from pathlib import Path

from langchain_core.embeddings import Embeddings

REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
BASE = f"https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{REVISION}"
FILES = {
    "onnx/model.onnx": "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
    "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
}


def directory():
    return Path(os.getenv("PAPERDESK_MODEL_DIR", ".models/minilm")).resolve()


def download(*, compact=False):
    import httpx

    directory().mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        path = directory() / Path(name).name
        if compact and name == "onnx/model.onnx":
            if platform.machine().lower() in {"arm64", "aarch64"}:
                name = "onnx/model_qint8_arm64.onnx"
                expected = "4278337fd0ff3c68bfb6291042cad8ab363e1d9fbc43dcb499fe91c871902474"
            else:
                name = "onnx/model_quint8_avx2.onnx"
                expected = "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21"
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == expected:
            continue
        response = httpx.get(f"{BASE}/{name}", follow_redirects=True, timeout=120)
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest() != expected:
            raise ValueError(f"MiniLM checksum mismatch for {name}")
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(response.content)
        temporary.replace(path)


class MiniLM(Embeddings):
    def __init__(self, folder):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        if os.getenv("PAPERDESK_COMPACT") == "1":
            options.intra_op_num_threads = 1
            options.enable_cpu_mem_arena = False
            options.enable_mem_pattern = False
        self.model = ort.InferenceSession(str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")

    def embed_documents(self, texts):
        import numpy as np

        vectors = []
        for offset in range(0, len(texts), 16):
            encoded = self.tokenizer.encode_batch(texts[offset:offset + 16])
            inputs = {key: np.asarray([getattr(item, attr) for item in encoded], dtype=np.int64)
                      for key, attr in (("input_ids", "ids"), ("attention_mask", "attention_mask"),
                                        ("token_type_ids", "type_ids"))}
            hidden = self.model.run(None, inputs)[0]
            mask = inputs["attention_mask"][..., None]
            pooled = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
            vectors.extend((pooled / np.linalg.norm(pooled, axis=1, keepdims=True)).tolist())
        return vectors

    def embed_query(self, text):
        return self.embed_documents([text])[0]


@lru_cache(maxsize=1)
def encoder(folder):
    return MiniLM(folder)


def index_config():
    mode = os.getenv("PAPERDESK_SEMANTIC_MEMORY", "auto").lower()
    if mode not in {"0", "1", "auto"}:
        raise ValueError("PAPERDESK_SEMANTIC_MEMORY must be 0, 1 or auto")
    if mode == "0":
        return None
    if not all((directory() / Path(name).name).is_file() for name in FILES):
        if mode == "auto":
            return None
        raise RuntimeError("Run python -m paperdesk.agent.embeddings to install MiniLM")
    return {"dims": 384, "embed": encoder(directory()), "fields": ["text"],
            "distance_type": "cosine", "ann_index_config": {"kind": "hnsw"}}


if __name__ == "__main__":
    download(compact=os.getenv("PAPERDESK_COMPACT") == "1")
