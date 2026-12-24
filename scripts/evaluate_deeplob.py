"""
Release gate for DeepLOB: does it beat simple baselines on data it has never seen?

Usage: python scripts/evaluate_deeplob.py RECORDING.jsonl
Make a recording with scripts/record_books.py. Each line is [receive_time, update_id, bids, asks] with at least 10 levels.

The criteria were fixed before the evaluation was first run. A variant passes only if
  1. its accuracy beats always answering "neutral", with the 95% block-bootstrap interval above zero, and
  2. its macro F1 beats the microprice heuristic, whose threshold is tuned on the first 30% of the data.
Everything is scored on the last 70%.

The interval for the F1 lead over the heuristic was added after the first full run. It is reported, but is not part of
the gate.
"""

import json
import sys

import numpy as np

from cryptointel.ml.deeplob import WINDOW, DeepLOB

CADENCE, HORIZON, BLOCK, MAX_GAP = 0.25, 10, 240, 1.0  # a block is one minute


def load(path):
    """Resample to one row per 250 ms; rows after a feed gap start a new segment."""
    rows, segments, segment, due, last = [], [], 0, 0.0, None
    for line in open(path):
        try:
            t, _, bids, asks = json.loads(line)
        except ValueError:
            continue  # the last line of a recording that is still running
        if last is not None and t - last > MAX_GAP:
            segment, due = segment + 1, 0.0
        last = t
        if t < due or len(bids) < 10 or len(asks) < 10:
            continue
        due = max(due + CADENCE, t + CADENCE / 2)
        rows.append([float(v) for b, a in zip(bids[:10], asks[:10], strict=True) for v in (*b[:2], *a[:2])])
        segments.append(segment)
    return np.array(rows), np.array(segments)


def macro_f1(y, p):
    scores = []
    for c in range(3):
        tp = ((y == c) & (p == c)).sum()
        scores.append(2 * tp / max((y == c).sum() + (p == c).sum(), 1))
    return float(np.mean(scores))


def rank_correlation(a, b):
    ranks = [np.unique(x, return_inverse=True)[1] for x in (a, b)]
    return float(np.corrcoef(*ranks)[0, 1]) if all(np.ptp(r) for r in ranks) else 0.0


def main(path):
    x, segment = load(path)
    mid = (x[:, 0] + x[:, 2]) / 2
    change = np.zeros(len(mid))
    change[1:] = mid[1:] / mid[:-1] - 1
    # Same convention as training: window rows [i-100, i), label from the return between i and i+10
    ends = np.array([i for i in range(WINDOW, len(mid) - HORIZON) if segment[i - WINDOW] == segment[i + HORIZON]])
    noise = np.array([change[i - WINDOW + 1 : i + 1].std(ddof=1) for i in ends])
    future = mid[ends + HORIZON] / mid[ends] - 1
    y = np.where(future > noise, 2, np.where(future < -noise, 0, 1))
    tune, test = np.arange(len(ends)) < 0.3 * len(ends), np.arange(len(ends)) >= 0.3 * len(ends)

    model, outputs = DeepLOB(), {}
    for name, recentre in (("deeplob_raw", False), ("deeplob_recentred", True)):
        p = np.concatenate([model.probabilities(np.stack([x[i - WINDOW : i] for i in part]), recentre)
                            for part in np.array_split(ends, max(len(ends) // 512, 1))])  # fmt: skip
        outputs[name] = (p.argmax(1), p[:, 2] - p[:, 0])

    b, bq, a, aq = x[ends - 1, :4].T
    signal = (bq - aq) / (bq + aq)  # microprice gap in half-spreads; the last row the model sees too
    best = max(
        np.linspace(0, 0.99, 34),
        key=lambda t: macro_f1(y[tune], np.where(signal > t, 2, np.where(signal < -t, 0, 1))[tune]),
    )
    outputs["heuristic"] = (np.where(signal > best, 2, np.where(signal < -best, 0, 1)), signal)
    outputs["always_neutral"] = (np.ones(len(y), int), np.zeros(len(y)))

    rng = np.random.default_rng(0)
    neutral_ok, result = (y == 1), {}
    for name, (pred, score) in outputs.items():
        gain = ((pred == y).astype(float) - neutral_ok)[test]
        blocks = [gain[i : i + BLOCK] for i in range(0, len(gain), BLOCK)]
        means = [
            np.concatenate([blocks[j] for j in rng.integers(len(blocks), size=len(blocks))]).mean() for _ in range(2000)
        ]
        result[name] = {
            "accuracy": round(float((pred == y)[test].mean()), 4),
            "gain_over_neutral_95ci": [round(float(v), 4) for v in np.percentile(means, [2.5, 97.5])],
            "macro_f1": round(macro_f1(y[test], pred[test]), 4),
            "rank_correlation_with_return": round(rank_correlation(score[test], future[test]), 4),
            "predicted_shares": [round(float((pred[test] == c).mean()), 3) for c in range(3)],
        }
    for name in ("deeplob_raw", "deeplob_recentred"):
        r = result[name]
        r["passes_gate"] = r["gain_over_neutral_95ci"][0] > 0 and r["macro_f1"] > result["heuristic"]["macro_f1"]
        yt, pt, ht = y[test], outputs[name][0][test], outputs["heuristic"][0][test]
        starts, leads = np.arange(0, len(yt), BLOCK), []
        for _ in range(1000):
            pick = np.concatenate([np.arange(b, min(b + BLOCK, len(yt))) for b in rng.choice(starts, len(starts))])
            leads.append(macro_f1(yt[pick], pt[pick]) - macro_f1(yt[pick], ht[pick]))
        r["f1_lead_over_heuristic_95ci"] = [round(float(v), 4) for v in np.percentile(leads, [2.5, 97.5])]
    print(json.dumps({
        "rows": len(x), "feed_gaps": int(segment.max()), "test_windows": int(test.sum()),
        "label_shares": [round(float((y[test] == c).mean()), 3) for c in range(3)],
        "price_range": [float(mid.min()), float(mid.max())],
        "price_z_score": round(float((mid.mean() - model.mean[0]) / model.std[0]), 1), "results": result,
    }, indent=1))  # fmt: skip


if __name__ == "__main__":
    main(sys.argv[1])
