"""Meaning search: finds a passage that says the same thing in other words.

A small text model (multilingual-e5-small, 8-bit, about 135 MB with its word list) turns each
passage into 384 numbers; passages about the same thing get similar numbers. It runs on the
processor, on one thread, so it takes no graphics memory from the chat model.

The numbers sit in index/meaning.db and are a copy: deleting it is always safe. There is no
vector library. A vault has thousands of passages, not millions, and comparing a question with
all of them takes a few milliseconds.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

MAX_TOKENS = 384
MODEL_NAMES = ("model_quantized.onnx", "model.onnx")


class MeaningError(Exception):
    """The text model can't be used; words-only search is not affected."""


class Embedder:
    """The text model in one folder: an .onnx file and its tokenizer.json."""

    def __init__(self, folder: Path) -> None:
        model = next((folder / name for name in MODEL_NAMES if (folder / name).is_file()), None)
        if model is None or not (folder / "tokenizer.json").is_file():
            raise MeaningError("The meaning model folder needs model_quantized.onnx and tokenizer.json.")
        try:
            import numpy
            import onnxruntime
            from tokenizers import Tokenizer
        except Exception as error:  # noqa: BLE001
            raise MeaningError('Meaning search needs: pip install "axiom-ai-engine[meaning]"') from error
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        try:
            self._tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
            self._session = onnxruntime.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        except Exception as error:  # noqa: BLE001 - a damaged or wrong file
            raise MeaningError("The meaning model could not be opened.") from error
        self._np = numpy
        self._inputs = {item.name for item in self._session.get_inputs()}
        stat = model.stat()
        self.name = f"{model.name}:{stat.st_size}"  # vectors from another model are never compared with these

    def _vectors(self, texts: list[str]) -> Any:
        np = self._np
        ids = []
        for text in texts:
            tokens = list(self._tokenizer.encode(text).ids)
            ids.append(tokens if len(tokens) <= MAX_TOKENS else tokens[: MAX_TOKENS - 1] + tokens[-1:])  # keep the end mark
        width = max(len(tokens) for tokens in ids)
        words = np.ones((len(ids), width), dtype=np.int64)  # 1 is the model's filler
        mask = np.zeros_like(words)
        for row, tokens in enumerate(ids):
            words[row, : len(tokens)] = tokens
            mask[row, : len(tokens)] = 1
        feed = {"input_ids": words, "attention_mask": mask, "token_type_ids": np.zeros_like(words)}
        hidden = self._session.run(None, {name: feed[name] for name in self._inputs})[0]
        mean = (hidden * mask[..., None]).sum(1) / mask.sum(1, keepdims=True)
        return (mean / np.linalg.norm(mean, axis=1, keepdims=True)).astype(np.float32)

    def passages(self, texts: list[str]) -> Any:
        return self._vectors(["passage: " + text for text in texts])

    def question(self, text: str) -> Any:
        return self._vectors(["query: " + text])[0]


class MeaningIndex:
    """One vector per unit of the brain record."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "meaning.db"
        self._lock = threading.Lock()
        folder.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS vector (unit_id TEXT PRIMARY KEY, text_sha256 TEXT NOT NULL, model TEXT NOT NULL, v BLOB NOT NULL)")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def missing(self, units: list[dict[str, Any]], model: str | None) -> list[dict[str, Any]]:
        """Units with no vector for their present words. Vectors of anything else are deleted,
        so a passage from a folder the person took away leaves nothing behind. model None (not
        loaded now): only that clearing."""
        with self._lock, self._connect() as db:
            have = {row[0]: (row[1], row[2]) for row in db.execute("SELECT unit_id, text_sha256, model FROM vector")}
            want = {unit["id"]: (unit["text_sha256"], model if model is not None else have.get(unit["id"], ("", ""))[1]) for unit in units}
            db.executemany("DELETE FROM vector WHERE unit_id = ?", [(key,) for key, value in have.items() if want.get(key) != value])
        return [unit for unit in units if have.get(unit["id"]) != want[unit["id"]]]

    def count(self) -> int:
        with self._connect() as db:
            return db.execute("SELECT count(*) FROM vector").fetchone()[0]

    def add(self, units: list[dict[str, Any]], vectors: Any, model: str) -> None:
        with self._lock, self._connect() as db:
            db.executemany("INSERT OR REPLACE INTO vector VALUES (?, ?, ?, ?)",
                           [(unit["id"], unit["text_sha256"], model, vector.tobytes()) for unit, vector in zip(units, vectors)])

    def search(self, question: Any, units: list[dict[str, Any]], model: str, limit: int) -> list[tuple[str, float]]:
        """The closest units, best first. Only the units given are compared: what a chat may not
        see is never scored."""
        import numpy as np

        with self._connect() as db:
            stored = {row[0]: (row[1], row[2]) for row in db.execute("SELECT unit_id, text_sha256, v FROM vector WHERE model = ?", (model,))}
        usable = [unit["id"] for unit in units if unit["id"] in stored and stored[unit["id"]][0] == unit["text_sha256"]]
        if not usable:
            return []
        scores = np.frombuffer(b"".join(stored[key][1] for key in usable), dtype=np.float32).reshape(len(usable), -1) @ question
        return [(usable[i], float(scores[i])) for i in np.argsort(-scores, kind="stable")[:limit]]
