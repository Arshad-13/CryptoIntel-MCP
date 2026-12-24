"""
DeepLOB inference with ONNX Runtime.

The network was trained on BTC/USDT order books from January 2023, four snapshots per second, to predict
whether the mid price moves by more than its recent noise within the next 10 snapshots (about 2.5 s).
See docs/MODEL.md for how it performs on current data.
"""

import json
from collections.abc import Sequence
from functools import lru_cache
from importlib import resources
from typing import Any

import numpy as np
from numpy.typing import NDArray

from ..errors import CryptoIntelError
from ..models import Book

WINDOW = 100
LEVELS = 10


def features(book: Book) -> list[float]:
    """Bid price, bid size, ask price, ask size for each level, as in training."""
    return [v for b, a in zip(book.bids[:LEVELS], book.asks[:LEVELS], strict=True)
            for v in (b.price, b.quantity, a.price, a.quantity)]  # fmt: skip


class DeepLOB:
    def __init__(self) -> None:
        try:
            import onnxruntime
        except ImportError:
            raise CryptoIntelError("DeepLOB needs the 'ml' extra: install cryptointel-mcp[ml].") from None
        folder = resources.files(__package__)
        scaler = json.loads(folder.joinpath("deeplob_scaler.json").read_text())
        self.mean, self.std = np.array(scaler["mean"]), np.array(scaler["std"])
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1
        self._session: Any = onnxruntime.InferenceSession(
            folder.joinpath("deeplob_btcusdt.onnx").read_bytes(), options, providers=["CPUExecutionProvider"]
        )

    def logits(self, scaled: NDArray[np.floating]) -> NDArray[np.float32]:
        """`scaled` has shape (n, 1, 100, 40)."""
        result: NDArray[np.float32] = self._session.run(None, {"book": scaled.astype(np.float32)})[0]
        return result

    def probabilities(self, windows: NDArray[np.floating], recentre: bool = False) -> NDArray[np.float64]:
        """
        Raw windows of shape (n, 100, 40) to (n, 3) probabilities of down, neutral and up.

        `recentre` rescales prices so that each window sits at the training-time price level.
        """
        x = np.array(windows, dtype=np.float64)
        if recentre:
            level = (x[:, :, 0] + x[:, :, 2]).mean(axis=1) / 2
            x[:, :, 0::2] *= (self.mean[0] / level)[:, None, None]
        z = self.logits(((x - self.mean) / self.std)[:, None]).astype(np.float64)
        e = np.exp(z - z.max(axis=1, keepdims=True))
        return e / e.sum(axis=1, keepdims=True)

    def predict(self, books: Sequence[Book]) -> dict[str, float]:
        """Prices are re-centred: at today's price level the raw model answers "down" almost every time."""
        window = np.array([features(b) for b in books])[None]
        return dict(zip(("down", "neutral", "up"), self.probabilities(window, recentre=True)[0].tolist(), strict=True))


@lru_cache(maxsize=1)
def load() -> DeepLOB:
    return DeepLOB()
