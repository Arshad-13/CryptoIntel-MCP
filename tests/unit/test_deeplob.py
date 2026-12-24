import json
from pathlib import Path

import numpy as np
import pytest
from test_live import book

pytest.importorskip("onnxruntime")
from cryptointel.ml.deeplob import WINDOW, features, load  # noqa: E402


def test_onnx_matches_pytorch():
    reference = json.loads((Path(__file__).parents[1] / "fixtures/deeplob_pytorch.json").read_text())
    x = np.random.default_rng(reference["seed"]).normal(size=(2, 1, 100, 40))
    np.testing.assert_allclose(load().logits(x), reference["logits"], atol=1e-4)


def test_predictions_are_probabilities_in_training_feature_order():
    b = book(levels=20)
    f = features(b)
    assert len(f) == 40 and f[:4] == [b.bids[0].price, 1.0, b.asks[0].price, 1.0]
    p = load().predict([b] * WINDOW)
    assert set(p) == {"down", "neutral", "up"} and sum(p.values()) == pytest.approx(1)


def test_recentring_removes_the_price_level():
    window = np.array([features(book(50_000.0, 1.0))] * WINDOW)[None]
    doubled = window.copy()
    doubled[:, :, 0::2] *= 2
    np.testing.assert_allclose(load().probabilities(window, True), load().probabilities(doubled, True), atol=1e-5)
