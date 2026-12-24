"""
Replay recorded Binance streams through the live pipeline and count anomaly reports.

Usage: python scripts/replay_anomalies.py FOLDER, with one SYMBOL.jsonl per pair and lines of {"t": time, "m": frame}.
"""

import json
import sys
from collections import Counter
from pathlib import Path

from cryptointel.streams import PairStream
from cryptointel.symbols import parse_pair

for file in sorted(Path(sys.argv[1]).glob("*.jsonl")):
    stream, first, last = PairStream(parse_pair(file.stem), 0), None, 0.0
    found = []
    stream.anomalies = found  # keep all of them, not just the latest
    for line in file.open():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        first, last = first or row["t"], row["t"]
        stream.handle(row["m"], row["t"])
    minutes = (last - (first or last)) / 60
    print(f"{file.stem}: {minutes:.1f} min, {len(found)} reports {dict(Counter(a.kind for a in found))}")
    for a in found[:6]:
        print("   ", a.time.strftime("%H:%M:%S"), a.kind, a.message)
