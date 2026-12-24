# DeepLOB: what it is and how well it works

DeepLOB is a neural network that reads the last 100 order book snapshots (25 seconds) and predicts whether the BTC/USDT mid
price will rise, fall or stay flat over the next 2.5 seconds. The weights come from the `genesis2025` project (fold 5),
trained on Binance data from 9 to 20 January 2023. They are exported to ONNX, and a test checks that the output matches PyTorch.

**It is off by default, because it has not been shown to be better than a one-line formula.**

## Measurement

30 minutes of live BTC/USDT books, recorded on 24 December 2026: 4,960 scored predictions, after using the first 30% to tune
the formula's threshold.

| Method | Accuracy | Gain over "always flat", 95% interval | Macro F1 |
|---|---|---|---|
| DeepLOB, as trained | 30.6% | -3.6 to +6.6 points | 0.158 |
| DeepLOB, prices re-centred | 35.2% | +2.2 to +9.2 points | 0.341 |
| Heuristic (size imbalance at the best quotes) | 34.4% | +2.1 to +7.8 points | 0.333 |
| Always "flat" | 29.5% | - | 0.152 |

- **As trained, the model is unusable today.** BTC traded near $19,650 in the training data and near $49,400 here, 18.8
  standard deviations away. The model answered "down" 99.8% of the time.
- **Re-centring prices to the training level repairs it**, so this is what the server uses when the model is enabled.
- **The re-centred model passed the gate as it was written before the test**: better than "always flat" with the interval above
  zero, and a higher macro F1 than the heuristic.
- **That is not enough to turn it on.** The recording was planned to last two hours and stopped after 30 minutes when the
  computer ran low on memory. The F1 lead of 0.008 has a 95% interval of -0.013 to +0.028, so it may be chance. That interval
  was added after seeing the result. On the first 10 minutes of the same recording, the model had lost to the heuristic.

Neither method is a trading strategy. The predicted moves last seconds and are far smaller than fees.

## Repeat it

```bash
uv run python scripts/record_books.py 120 btc.jsonl
uv run python scripts/evaluate_deeplob.py btc.jsonl
```

If a new two-hour recording puts `f1_lead_over_heuristic_95ci` above zero, turning the model on by default is justified.

To try it anyway, install the `ml` extra, set `CRYPTOINTEL_ENABLE_DEEPLOB=true`, and use `watch_market` followed by
`short_term_signal`.

# Anomaly detection: false alarms

The rules were tuned on 15 minutes of BTC, ETH, SOL and DOGE data, which now produce no reports. They were then tested on a later
14-minute recording of ten coins, about 109 coin-minutes after the learning period:

| Kind | Reports |
|---|---|
| Spread shock, depth collapse, vanishing orders | 0 |
| Volume burst | 7 |

Every burst was real trading at 15 to 90 times the normal pace, and some hit two or three coins within about a second.
The 1.x version reported a spread shock on all 21 of the books it was tried on. This test shows few false alarms in a calm
market; it does not show how many real events are missed.

Repeat it on your own recordings with `scripts/replay_anomalies.py`.
