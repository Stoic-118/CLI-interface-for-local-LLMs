"""Local 'chat with your files' RAG for Echo.

Uses fastembed (ONNX embeddings — no PyTorch) + brute-force cosine in numpy.
Fully offline after the embedding model downloads once. Index/data lives under
~/.openjarvis/rag/.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

RAG_DIR = Path.home() / ".openjarvis" / "rag"
TEXT_EXT = {
    ".py", ".md", ".txt", ".rst", ".js", ".ts", ".tsx", ".jsx", ".json", ".toml",
    ".yaml", ".yml", ".html", ".css", ".scss", ".java", ".c", ".cc", ".cpp", ".h",
    ".hpp", ".go", ".rs", ".rb", ".sh", ".ps1", ".ini", ".cfg", ".conf", ".sql",
    ".csv", ".tex", ".xml",
}
_MAX_FILE = 1_000_000
_CHUNK = 800
_OVERLAP = 100


def _embedder():
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise RuntimeError(
            "fastembed is not installed. Install with:\n"
            '  uv pip install --python "C:\\OpenJarvis\\src\\.venv\\Scripts\\python.exe" fastembed'
        ) from exc
    return TextEmbedding()


def _embed(texts: list[str]) -> np.ndarray:
    model = _embedder()
    vecs = np.array(list(model.embed(texts)), dtype=np.float32)
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vecs / norms


def _chunks(text: str):
    i = 0
    n = len(text)
    while i < n:
        yield text[i:i + _CHUNK]
        i += _CHUNK - _OVERLAP


def _slot(folder: Path) -> Path:
    h = hashlib.sha1(str(folder.resolve()).encode("utf-8")).hexdigest()[:12]
    return RAG_DIR / h


class LocalRAG:
    def __init__(self, folder):
        self.folder = Path(folder).expanduser().resolve()
        self.slot = _slot(self.folder)
        self._vecs = None
        self._meta = None

    # -- build -----------------------------------------------------------
    def index(self, progress=None) -> int:
        from openjarvis.security.file_policy import is_sensitive_file
        texts, meta = [], []
        files = [p for p in self.folder.rglob("*")
                 if p.is_file() and p.suffix.lower() in TEXT_EXT
                 and ".git" not in p.parts]
        for p in files:
            try:
                if p.stat().st_size > _MAX_FILE or is_sensitive_file(p):
                    continue
                content = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            rel = str(p.relative_to(self.folder))
            for ci, ch in enumerate(_chunks(content)):
                if ch.strip():
                    texts.append(ch)
                    meta.append({"path": rel, "chunk": ci})
            if progress:
                progress(rel)
        if not texts:
            return 0
        vecs = _embed(texts)
        self.slot.mkdir(parents=True, exist_ok=True)
        np.save(self.slot / "vecs.npy", vecs)
        (self.slot / "meta.json").write_text(
            json.dumps({"folder": str(self.folder),
                        "items": [{**m, "text": t} for m, t in zip(meta, texts)]}),
            encoding="utf-8")
        self._vecs, self._meta = None, None
        return len(texts)

    # -- query -----------------------------------------------------------
    def _load(self) -> bool:
        if self._vecs is not None:
            return True
        vp, mp = self.slot / "vecs.npy", self.slot / "meta.json"
        if not vp.exists() or not mp.exists():
            return False
        self._vecs = np.load(vp)
        self._meta = json.loads(mp.read_text(encoding="utf-8"))["items"]
        return True

    def is_indexed(self) -> bool:
        return (self.slot / "vecs.npy").exists()

    def query(self, text: str, k: int = 5) -> list[dict]:
        if not self._load():
            return []
        q = _embed([text])[0]
        scores = self._vecs @ q
        top = np.argsort(-scores)[:k]
        return [{"path": self._meta[i]["path"], "text": self._meta[i]["text"],
                 "score": float(scores[i])} for i in top]
