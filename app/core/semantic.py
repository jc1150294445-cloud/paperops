"""In-process multilingual E5, BGE and multilingual NLI inference. No downloads or external API calls."""
from functools import lru_cache
from threading import Lock

from app.core import config

NLI = "mdeberta-xnli-q8-0864ced-v1"
DIM = 384
MODEL = "e5-small-q8-761b726-v1"
RANKER = "bge-base-q8-280bcc2-v1"
_lock = Lock()


def installed(name):
    folder = config.MODEL_DIR / name
    return all((folder / f).is_file() for f in ("tokenizer.json", "model.onnx"))


@lru_cache(maxsize=3)
def _load(name):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    folder = config.MODEL_DIR / name
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    options.log_severity_level = 4
    model = ort.InferenceSession(str(folder / "model.onnx"), sess_options=options,
                                 providers=["CPUExecutionProvider"])
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    pad = "[PAD]" if name == "nli" else "<pad>"
    tokenizer.enable_padding(pad_id=tokenizer.token_to_id(pad), pad_token=pad)
    return tokenizer, model


def _run(name, inputs):
    import numpy as np

    with _lock:
        tokenizer, model = _load(name)
        batch = tokenizer.encode_batch(inputs)
        tensors = {"input_ids": [b.ids for b in batch], "attention_mask": [b.attention_mask for b in batch],
                   "token_type_ids": [b.type_ids for b in batch]}
        feeds = {i.name: np.asarray(tensors[i.name], dtype=np.int64) for i in model.get_inputs()}
        values = model.run(None, feeds)[0]
        if name == "embed":
            mask = feeds["attention_mask"][:, :, None].astype(np.float32)
            pooled = (values * mask).sum(1) / mask.sum(1)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            if (norms == 0).any() or pooled.shape != (len(inputs), DIM):
                raise ValueError("invalid embedding")
            values = pooled / norms
        elif name == "nli":
            if values.shape != (len(inputs), 3):
                raise ValueError("invalid NLI output")
            values = np.exp(values - values.max(axis=1, keepdims=True))
            values /= values.sum(axis=1, keepdims=True)
        else:
            values = values.reshape(len(inputs))
        if not np.isfinite(values).all():
            raise ValueError("non-finite model output")
        return values.tolist()


def embed(texts, *, query=False):
    prefix = "query: " if query else "passage: "
    return _run("embed", [prefix + text[:2048] for text in texts])


def rerank(query, texts):
    scores = []
    for i in range(0, len(texts), 4):
        scores.extend(_run("rerank", [(query[:1024], t) for t in texts[i:i+4]]))
    return scores


def infer_nli(pairs):
    """Pinned label order: entailment, neutral, contradiction."""
    return _run("nli", pairs)
