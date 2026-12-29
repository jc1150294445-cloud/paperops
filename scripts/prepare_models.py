"""Download pinned ONNX weights. This command never reads project configuration."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
import argparse

import httpx

MODELS = {
    "nli": ("mDeBERTa-v3-base-xnli-multilingual-nli-2mil7", "0864ced79bf1ef851bfaf9dd9de0aa54d735d9d0",
            "ccb655bf617edf1d3b0ccdc5b4576a4322e28cee5ce9ab8cd21af4b1f13e6836",
            "e23095eb61ba944c7be3a5d3e8ec19e37ce7ced0daa03550bde03e83c21b3f8a"),
    "embed": ("multilingual-e5-small", "761b726dd34fb83930e26aab4e9ac3899aa1fa78",
              "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
              "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
    "rerank": ("bge-reranker-base", "280bcc27a84e0b898c251e06fddb25171bd9b101",
               "dd98f3e67837d23210a6b7550c08cced4f61845b940ac45be3565840a10f3244",
               "48564c5c7d3fa64d85d95e65414a542385f88b0f128fd8d4163fd7a57f2be05c"),
}


def download(item):
    dest, url, digest = item
    dest.parent.mkdir(exist_ok=True, parents=True)
    if dest.exists():
        with dest.open("rb") as existing:
            from hashlib import file_digest
            if file_digest(existing, "sha256").hexdigest() == digest:
                return
        raise SystemExit(f"Unexpected file: {dest}")
    for attempt in range(3):
        temp = None
        try:
            with httpx.stream("GET", url, follow_redirects=True, timeout=90) as response:
                response.raise_for_status()
                with NamedTemporaryFile(dir=dest.parent, delete=False) as out:
                    temp = Path(out.name)
                    check = sha256()
                    for block in response.iter_bytes(1024 * 1024):
                        out.write(block)
                        check.update(block)
            if check.hexdigest() != digest:
                raise ValueError("checksum")
            temp.replace(dest)
            print("Verified", dest, flush=True)
            return
        except (httpx.HTTPError, ValueError) as exc:
            print(dest.name, type(exc).__name__, getattr(getattr(exc, "response", None), "status_code", ""), flush=True)
        finally:
            if temp:
                temp.unlink(missing_ok=True)
    raise SystemExit(f"Download failed: {dest}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    jobs = []
    for name, (repo, revision, weights, tokenizer) in MODELS.items():
        url = f"https://huggingface.co/Xenova/{repo}/resolve/{revision}/"
        directory = args.directory / name
        jobs.extend([(directory / "model.onnx", url + "onnx/model_quantized.onnx", weights),
                     (directory / "tokenizer.json", url + "tokenizer.json", tokenizer)])
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(download, jobs))
