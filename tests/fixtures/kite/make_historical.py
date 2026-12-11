"""Generate historical/738561.json: two sessions of RELIANCE 1-minute candles in Kite's format.

Synthetic, deterministic, with deliberate defects the tests rely on (4 Dec 2026, IST):
10:00 missing; 11:00 a 15% jump (stored EXCLUDED); 12:00 high below low (rejected).
Run: uv run python tests/fixtures/kite/make_historical.py
"""

import json
import random
from datetime import datetime, timedelta
from pathlib import Path

rng = random.Random(7)  # noqa: S311 - deterministic fixture data
candles = []
for day in ("2026-12-03", "2026-12-04"):
    t = datetime.fromisoformat(f"{day}T09:15:00")
    price = 1300.0
    for _ in range(375):
        hhmm = t.strftime("%H:%M")
        o = price
        c = round(o + rng.uniform(-1.5, 1.5), 1)
        h, low = round(max(o, c) + 0.5, 1), round(min(o, c) - 0.5, 1)
        v = rng.randint(2_000, 40_000)
        if day == "2026-12-04" and hhmm == "10:00":
            t += timedelta(minutes=1)
            continue
        if day == "2026-12-04" and hhmm == "11:00":
            o, h, low, c = o, round(o * 1.16, 1), o, round(o * 1.15, 1)
        if day == "2026-12-04" and hhmm == "12:00":
            h, low = low, h
        candles.append([t.strftime("%Y-%m-%dT%H:%M:%S+0530"), o, h, low, c, v])
        if not (day == "2026-12-04" and hhmm in ("11:00", "12:00")):
            price = c
        t += timedelta(minutes=1)

body = {"status": "success", "data": {"candles": candles}}
out = Path(__file__).with_name("historical") / "738561.json"
out.write_text(json.dumps(body, separators=(",", ":")) + "\n")
