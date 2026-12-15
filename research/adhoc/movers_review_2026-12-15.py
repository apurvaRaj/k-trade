"""Movers review, 7 to 15 Dec 2026 (read-only analysis of exported data; no DB, no network).

Usage:  python movers_review.py <export_dir> <bhav_dir> <out_dir>
  export_dir: unpacked review-1215 folder (CSV.gz files from the server)
  bhav_dir:   NSE sec_bhavdata_full_DDMMYYYY.csv files
Writes CSVs and summary.txt into out_dir. Needs pandas and numpy only.

Approximates spec v1.2 section 3.1 (universe without compliance lists) and section 4 (ORB,
defaults N=15, k=2, stop or_mid, no target, top 20 by RVOL_OR, index filter, cost floor 3x
round trip, width cap 0.6 x ATR14d). VWAP is described, not replayed, except the engine's own
15 Dec signals, which are simulated from their stored entry, stop and target.
"""

from __future__ import annotations

import glob
import math
import os
import sys
from datetime import date, datetime, time

import numpy as np
import pandas as pd

IST = "Asia/Kolkata"
DAYS = [date(2026, 12, d) for d in (7, 8, 9, 10, 11, 14, 15)]
HOLDOUT_END = date(2026, 12, 11)
N_OR = 15
K_RVOL = float(os.environ.get("K_RVOL", "2.0"))
TOP_N = 20
MAX_GAP = 0.08
LATEST_SIGNAL = time(11, 0)  # bar close
RISK_RS = 500.0
NOTIONAL_CAP = 33_000.0
COST_FLOOR_X = 3.0
WIDTH_CAP_ATR = 0.6
CRORE = 1e7


# ------------------------------------------------------------------ cost model (spec 6)
def charges(value: float, buy: bool) -> float:
    brk = min(0.0003 * value, 20.0)
    txn = 0.0000307 * value
    sebi = 10.0 * value / CRORE
    ipft = 0.01 * value / CRORE
    stt = 0.0 if buy else 0.00025 * value
    stamp = 0.00003 * value if buy else 0.0
    return brk + txn + sebi + ipft + stt + stamp + 0.18 * (brk + txn + sebi)


BUCKETS = {"A": (0.0002, 0.0002, 0.0005), "B": (0.0004, 0.0004, 0.0010), "C": (0.0007, 0.0007, 0.0020)}


def bucket_for(mdtv: float) -> str | None:
    if mdtv >= 500 * CRORE:
        return "A"
    if mdtv >= 100 * CRORE:
        return "B"
    if mdtv >= 25 * CRORE:
        return "C"
    return None


def round_trip_pct(bucket: str, price: float, notional: float = NOTIONAL_CAP, tick: float = 0.05) -> float:
    hs, ms, ss = BUCKETS[bucket]
    half = max(hs * price, tick / 2)
    per_share = (half + ms * price) + (half + ss * price)
    return (charges(notional, True) + charges(notional, False)) / notional + per_share / price


def size(price: float, r: float) -> int:
    if r <= 0:
        return 0
    return int(min(RISK_RS / r, NOTIONAL_CAP / price))


# ------------------------------------------------------------------ loading
def rd(export: str, name: str) -> pd.DataFrame:
    for p in (os.path.join(export, f"{name}.csv.gz"), os.path.join(export, f"{name}.csv")):
        if os.path.exists(p):
            return pd.read_csv(p, low_memory=False)
    raise FileNotFoundError(name)


def load_candles(export: str) -> pd.DataFrame:
    c = rd(export, "candles")
    c["ts"] = pd.to_datetime(c["ts"], utc=True).dt.tz_convert(IST)
    # Prefer the historical source where both exist (14 Dec), else whatever is there.
    c["pref"] = (c["source"].astype(str) != "kite_hist").astype(int)
    c = c.sort_values(["instrument_token", "ts", "pref"]).drop_duplicates(["instrument_token", "ts"])
    c["day"] = c["ts"].dt.date
    c["tod"] = c["ts"].dt.time
    return c[["instrument_token", "source", "ts", "day", "tod", "open", "high", "low", "close", "volume"]]


def load_bhav(bhav_dir: str) -> pd.DataFrame:
    frames = []
    for p in sorted(glob.glob(os.path.join(bhav_dir, "sec_bhavdata_full_*.csv"))):
        df = pd.read_csv(p)
        df.columns = [x.strip() for x in df.columns]
        for col in df.columns:
            if df[col].dtype == object:
                df[col] = df[col].astype(str).str.strip()
        df["day"] = pd.to_datetime(df["DATE1"], format="%d-%b-%Y").dt.date
        frames.append(df)
    b = pd.concat(frames, ignore_index=True)
    for col in ("PREV_CLOSE", "OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE", "TTL_TRD_QNTY", "TURNOVER_LACS", "DELIV_PER"):
        b[col] = pd.to_numeric(b[col], errors="coerce")
    b = b[b["SERIES"].isin(["EQ", "BE", "BZ", "SM", "ST"])].copy()
    b["chg"] = b["CLOSE_PRICE"] / b["PREV_CLOSE"] - 1
    b["close_loc"] = (b["CLOSE_PRICE"] - b["LOW_PRICE"]) / (b["HIGH_PRICE"] - b["LOW_PRICE"]).replace(0, np.nan)
    b["turnover_cr"] = b["TURNOVER_LACS"] / 100
    return b


# ------------------------------------------------------------------ per instrument-day features
def daily_bars(c: pd.DataFrame) -> pd.DataFrame:
    g = c.groupby(["instrument_token", "day"])
    d = g.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"), volume=("volume", "sum"), bars=("close", "size")).reset_index()
    return d.sort_values(["instrument_token", "day"])


def wilder_atr(d: pd.DataFrame, period: int = 14) -> float | None:
    if len(d) < period + 1:
        return None
    pc = d["close"].shift(1)
    tr = pd.concat([d["high"] - d["low"], (d["high"] - pc).abs(), (d["low"] - pc).abs()], axis=1).max(axis=1).iloc[1:].tolist()
    atr = sum(tr[:period]) / period
    for x in tr[period:]:
        atr = (atr * (period - 1) + x) / period
    return atr


def main(export: str, bhav_dir: str, out: str) -> None:
    os.makedirs(out, exist_ok=True)
    lines: list[str] = []

    def say(s: str = "") -> None:
        print(s)
        lines.append(s)

    ins = rd(export, "instruments")
    sym = ins.drop_duplicates("instrument_token").set_index("instrument_token")["tradingsymbol"].to_dict()
    nifty_tokens = ins.loc[ins["tradingsymbol"].isin(["NIFTY 50"]), "instrument_token"].tolist()
    fo = rd(export, "fo_membership")
    fo["from_date"] = pd.to_datetime(fo["from_date"])
    fo["to_date"] = pd.to_datetime(fo["to_date"], errors="coerce")

    c = load_candles(export)
    all_days = sorted(c["day"].unique())
    nifty = nifty_tokens[0] if nifty_tokens else None
    if nifty is None or nifty not in set(c["instrument_token"]):
        cand = [t for t in c["instrument_token"].unique() if str(sym.get(t, "")).upper().startswith("NIFTY")]
        nifty = cand[0] if cand else None
    say(f"Candles: {len(c):,} rows, {c['instrument_token'].nunique()} tokens, days {all_days[0]}..{all_days[-1]}; Nifty token {nifty}")
    d = daily_bars(c)

    um = rd(export, "universe_members")
    us = rd(export, "universe_snapshots")
    us["trade_date"] = pd.to_datetime(us["trade_date"]).dt.date
    um = um.merge(us[["id", "trade_date"]], left_on="snapshot_id", right_on="id")
    engine_universe = {day: set(g["instrument_token"]) for day, g in um.groupby("trade_date")}

    def prev_session(day: date) -> date | None:
        earlier = [x for x in all_days if x < day]
        return earlier[-1] if earlier else None

    def fo_member(token: int, day: date) -> bool:
        p = prev_session(day)
        if p is None:
            return False
        s = sym.get(token)
        rows = fo[(fo["instrument_token"] == token) | (fo["tradingsymbol"] == s)]
        pt = pd.Timestamp(p)
        return bool(((rows["from_date"] <= pt) & (rows["to_date"].isna() | (rows["to_date"] >= pt))).any())

    # Index open and per-minute index closes per day.
    idx = c[c["instrument_token"] == nifty].set_index(["day", "tod"])["close"] if nifty else pd.Series(dtype=float)
    idx_open = c[c["instrument_token"] == nifty].groupby("day")["open"].first().to_dict() if nifty else {}

    # ---------------- per instrument-day ORB / VWAP diagnostics for every stock with candles
    rows = []
    by_tok = {t: g for t, g in c.groupby("instrument_token")}
    for tok, g in by_tok.items():
        if tok == nifty:
            continue
        dd = d[d["instrument_token"] == tok].reset_index(drop=True)
        gday = {day: x.sort_values("ts") for day, x in g.groupby("day")}
        # OR-window volume and cumulative volume to 10:00 per day, for RVOL baselines
        orvol = {day: x[x["tod"] < time(9, 15 + N_OR)]["volume"].sum() if len(x[x["tod"] < time(9, 15 + N_OR)]) == N_OR else np.nan for day, x in gday.items()}
        cum10 = {day: x[x["tod"] < time(10, 0)]["volume"].sum() for day, x in gday.items()}
        for day in DAYS:
            if day not in gday:
                continue
            x = gday[day]
            prior = [p for p in all_days if p < day]
            hist = dd[dd["day"] < day]
            if hist.empty:
                continue
            prev_close = float(hist["close"].iloc[-1])
            mdtv = float((hist["close"] * hist["volume"]).tail(20).median())
            atr = wilder_atr(hist)
            bkt = bucket_for(mdtv)
            in_fo = fo_member(tok, day)
            approx_uni = in_fo and 100 <= prev_close <= 6000 and bkt is not None and atr is not None
            base_days = [p for p in prior[-14:] if not math.isnan(orvol.get(p, np.nan))]
            base = np.mean([orvol[p] for p in base_days]) if len(base_days) >= 12 else np.nan
            base10 = [cum10[p] for p in prior[-14:] if p in cum10]
            orb = x[x["tod"] < time(9, 15 + N_OR)]
            row = dict(day=day, token=tok, symbol=sym.get(tok, str(tok)), prev_close=prev_close, mdtv_cr=mdtv / CRORE, bucket=bkt, atr=atr, fo_prev_session=in_fo, approx_universe=approx_uni, engine_universe=(tok in engine_universe[day]) if day in engine_universe else None)
            day_open, day_close = float(x["open"].iloc[0]), float(x["close"].iloc[-1])
            row.update(gap=day_open / prev_close - 1, day_chg=day_close / prev_close - 1, day_high=float(x["high"].max()), day_low=float(x["low"].min()))
            # How much of the day's move was done by 09:30 and by 11:00 (in % of prev close)
            for label, t in (("chg_0930", time(9, 30)), ("chg_1100", time(11, 0))):
                y = x[x["tod"] < t]
                row[label] = float(y["close"].iloc[-1]) / prev_close - 1 if len(y) else np.nan
            vw = (x["close"] * x["volume"]).cumsum() / x["volume"].cumsum().replace(0, np.nan)
            row["close_vs_vwap"] = day_close / float(vw.iloc[-1]) - 1 if not math.isnan(vw.iloc[-1]) else np.nan
            row["rvol_cum_1000"] = cum10[day] / np.mean(base10) if len(base10) >= 12 and np.mean(base10) > 0 else np.nan
            if len(orb) == N_OR and not math.isnan(base) and base > 0:
                o, cl = float(orb["open"].iloc[0]), float(orb["close"].iloc[-1])
                row.update(rvol_or=orb["volume"].sum() / base, or_high=float(orb["high"].max()), or_low=float(orb["low"].min()), or_dir="LONG" if cl > o else "SHORT" if cl < o else "FLAT")
            else:
                row.update(rvol_or=np.nan, or_high=np.nan, or_low=np.nan, or_dir=None)
            rows.append(row)
    f = pd.DataFrame(rows)

    # ---------------- ORB ranking and trigger per day (universe = engine snapshot if any, else approx)
    out_rows = []
    for day in DAYS:
        fd = f[f["day"] == day].copy()
        if fd.empty:
            continue
        uni_col = "engine_universe" if day in engine_universe else "approx_universe"
        fd["in_universe"] = fd[uni_col].fillna(False).astype(bool)
        elig = fd[fd["in_universe"] & fd["rvol_or"].notna() & (fd["or_dir"] != "FLAT") & (fd["gap"].abs() <= MAX_GAP) & (fd["rvol_or"] >= K_RVOL)]
        ranked = elig.sort_values(["rvol_or", "token"], ascending=[False, True]).head(TOP_N)
        top = set(ranked["token"])
        fd["rvol_rank"] = fd["rvol_or"].where(fd["in_universe"]).rank(ascending=False, method="min")
        fd["orb_candidate"] = fd["token"].isin(top)
        for i, r in fd.iterrows():
            res = dict(trigger_time=None, trigger_close=np.nan, index_ok=None, r_pct=np.nan, cost_floor_pct=np.nan, width_ok=None, orb_verdict=None, sim_exit=None, sim_r=np.nan, sim_pnl=np.nan)
            if not r["in_universe"]:
                res["orb_verdict"] = "not in universe"
            elif pd.isna(r["rvol_or"]):
                res["orb_verdict"] = "no RVOL (data)"
            elif r["or_dir"] == "FLAT":
                res["orb_verdict"] = "flat opening range"
            elif abs(r["gap"]) > MAX_GAP:
                res["orb_verdict"] = "gap over 8%"
            elif r["rvol_or"] < K_RVOL:
                res["orb_verdict"] = f"RVOL_OR {r['rvol_or']:.2f} < {K_RVOL}"
            elif not r["orb_candidate"]:
                res["orb_verdict"] = "RVOL ok but outside top 20"
            else:
                long = r["or_dir"] == "LONG"
                x = by_tok[r["token"]]
                x = x[(x["day"] == day) & (x["tod"] >= time(9, 15 + N_OR))].sort_values("ts")
                trig = None
                for _, b in x.iterrows():
                    close_t = (b["ts"] + pd.Timedelta(minutes=1)).time()
                    if close_t > LATEST_SIGNAL:
                        break
                    if (long and b["close"] > r["or_high"]) or (not long and b["close"] < r["or_low"]):
                        trig = b
                        break
                if trig is None:
                    res["orb_verdict"] = "candidate, no breakout by 11:00 in OR direction"
                else:
                    res["trigger_time"] = trig["ts"].strftime("%H:%M")
                    res["trigger_close"] = float(trig["close"])
                    io = idx_open.get(day)
                    ic = idx.get((day, trig["tod"]), np.nan) if nifty else np.nan
                    index_ok = None if (io is None or math.isnan(ic)) else ((ic > io) if long else (ic < io))
                    res["index_ok"] = index_ok
                    ref = float(trig["close"])
                    stop = (r["or_high"] + r["or_low"]) / 2 + (-0.05 if long else 0.05)
                    rr = abs(ref - stop)
                    res["r_pct"] = rr / ref
                    res["cost_floor_pct"] = COST_FLOOR_X * round_trip_pct(r["bucket"], ref)
                    res["width_ok"] = rr <= WIDTH_CAP_ATR * r["atr"]
                    if index_ok is False:
                        res["orb_verdict"] = "blocked: Nifty on the other side of its open"
                    elif index_ok is None:
                        res["orb_verdict"] = "index data missing"
                    elif res["r_pct"] < res["cost_floor_pct"]:
                        res["orb_verdict"] = "blocked: cost floor (stop too tight)"
                    elif not res["width_ok"]:
                        res["orb_verdict"] = "blocked: width cap (stop too wide)"
                    else:
                        res["orb_verdict"] = "SIGNAL"
                    # Outcome simulation only outside the holdout (spec 9), for signal or blocked
                    if day > HOLDOUT_END:
                        after = x[x["ts"] > trig["ts"]]
                        tex = time(15, 0) if long else time(14, 50)
                        exit_px, how = None, "time"
                        for _, b in after.iterrows():
                            if (long and b["low"] <= stop) or (not long and b["high"] >= stop):
                                exit_px, how = stop, "stop"
                                break
                            if (b["ts"] + pd.Timedelta(minutes=1)).time() >= tex:
                                exit_px = float(b["close"])
                                break
                        if exit_px is None and len(after):
                            exit_px = float(after["close"].iloc[-1])
                        if exit_px is not None:
                            move = (exit_px - ref) if long else (ref - exit_px)
                            q = size(ref, rr)
                            cost = round_trip_pct(r["bucket"], ref) * q * ref
                            res.update(sim_exit=how, sim_r=move / rr, sim_pnl=move * q - cost)
            out_rows.append({**r.to_dict(), **res})
    diag = pd.DataFrame(out_rows)
    diag.to_csv(os.path.join(out, "instrument_day_diagnostics.csv"), index=False)

    # ---------------- movers: whole market (bhavcopy) and our candle set
    b = load_bhav(bhav_dir)
    b = b[b["day"].isin(DAYS)]
    tok_by_sym = {v: k for k, v in sym.items()}
    mk = []
    for day in DAYS:
        bd = b[b["day"] == day]
        if bd.empty:
            continue
        for side, asc in (("gainer", False), ("loser", True)):
            top = bd.sort_values("chg", ascending=asc).head(10)
            for rank, (_, r) in enumerate(top.iterrows(), 1):
                tok = tok_by_sym.get(r["SYMBOL"])
                dr = diag[(diag["day"] == day) & (diag["token"] == tok)] if tok is not None else pd.DataFrame()
                why = None
                if dr.empty:
                    fo_flag = tok is not None and fo_member(tok, day)
                    if not fo_flag:
                        why = "not F&O (outside our universe by design)"
                    else:
                        why = "F&O but no candles in our set"
                    if r["PREV_CLOSE"] < 100:
                        why += "; price under Rs 100"
                    if r["turnover_cr"] < 25:
                        why += f"; turnover Rs {r['turnover_cr']:.1f} cr"
                else:
                    why = dr["orb_verdict"].iloc[0]
                mk.append(dict(day=day, list="market", side=side, rank=rank, symbol=r["SYMBOL"], series=r["SERIES"], chg=r["chg"], prev_close=r["PREV_CLOSE"], turnover_cr=r["turnover_cr"], deliv_pct=r["DELIV_PER"], close_loc=r["close_loc"], orb_verdict=why))
        # Movers inside our candle set (F&O names)
        fd = diag[(diag["day"] == day)]
        for side, asc in (("gainer", False), ("loser", True)):
            top = fd.sort_values("day_chg", ascending=asc).head(10)
            for rank, (_, r) in enumerate(top.iterrows(), 1):
                mk.append(dict(day=day, list="ours", side=side, rank=rank, symbol=r["symbol"], chg=r["day_chg"], gap=r["gap"], chg_0930=r["chg_0930"], chg_1100=r["chg_1100"], rvol_or=r["rvol_or"], rvol_rank=r["rvol_rank"], or_dir=r["or_dir"], in_universe=r["in_universe"], orb_verdict=r["orb_verdict"], trigger_time=r["trigger_time"], r_pct=r["r_pct"], cost_floor_pct=r["cost_floor_pct"], rvol_cum_1000=r["rvol_cum_1000"], close_vs_vwap=r["close_vs_vwap"], sim_r=r["sim_r"], sim_pnl=r["sim_pnl"]))
    movers = pd.DataFrame(mk)
    movers.to_csv(os.path.join(out, "movers.csv"), index=False)

    # ---------------- summaries
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 30)
    pd.set_option("display.max_rows", 400)
    m = movers[movers["list"] == "market"]
    say("\n== Whole-market top 10 gainers/losers: why not tradable ==")
    m2 = m.copy()
    m2["why_short"] = m2["orb_verdict"].str.split(";").str[0].str.replace(r"RVOL_OR [0-9.]+ <", "RVOL_OR <", regex=True)
    say(m2.groupby("why_short").size().sort_values(ascending=False).to_string())
    say("\n== Market movers per day (symbol chg prevclose turnover_cr verdict) ==")
    for (day, side), g in m.groupby(["day", "side"]):
        say(f"{day} {side}: " + "; ".join(f"{r.symbol} {r.chg:+.1%} p{r.prev_close:.0f} t{r.turnover_cr:.0f}cr [{r.orb_verdict}]" for r in g.itertuples()))

    o = movers[movers["list"] == "ours"]
    say("\n== Our-universe top 10 gainers/losers per day: ORB verdicts ==")
    say(o.assign(v=o["orb_verdict"].str.replace(r"RVOL_OR [0-9.]+ <", "RVOL_OR <", regex=True)).groupby(["v"]).size().sort_values(ascending=False).to_string())
    cols = ["day", "side", "rank", "symbol", "chg", "gap", "chg_0930", "chg_1100", "rvol_or", "rvol_rank", "or_dir", "orb_verdict", "trigger_time", "r_pct", "cost_floor_pct", "rvol_cum_1000", "sim_r", "sim_pnl"]
    fmt = o[cols].copy()
    for col in ("chg", "gap", "chg_0930", "chg_1100", "r_pct", "cost_floor_pct"):
        fmt[col] = (fmt[col] * 100).round(2)
    for col in ("rvol_or", "rvol_cum_1000", "sim_r"):
        fmt[col] = fmt[col].round(2)
    fmt["sim_pnl"] = fmt["sim_pnl"].round(0)
    say(fmt.to_string(index=False))

    # Share of the day's move already done by 09:30 / 11:00 for our top movers
    o2 = o.dropna(subset=["chg", "chg_0930", "chg_1100"])
    o2 = o2[o2["chg"].abs() > 0]
    say("\n== How much of our top movers' close-to-close move was already done (median) ==")
    say(f"by 09:30: {np.median(o2['chg_0930'] / o2['chg']):.0%}; by 11:00: {np.median(o2['chg_1100'] / o2['chg']):.0%}; n={len(o2)}")

    # Predictability: of ORB's top-20 at 09:30, how many ended in the day's top 10 movers (by abs)?
    say("\n== Was the opening RVOL ranking a good predictor? (per day) ==")
    for day in DAYS:
        dd = diag[(diag["day"] == day) & diag["in_universe"]]
        if dd.empty:
            continue
        top_abs = set(dd.reindex(dd["day_chg"].abs().sort_values(ascending=False).index).head(20)["token"])
        cand = set(dd[dd["orb_candidate"]]["token"])
        r20 = set(dd.sort_values("rvol_or", ascending=False).head(20)["token"])
        say(f"{day}: universe {len(dd)}; ORB candidates {len(cand)}; of the 20 biggest |moves|, {len(top_abs & r20)} were in the RVOL_OR top 20 and {len(top_abs & cand)} were ORB candidates")
    # Universe-wide relation between RVOL_OR and |day move|
    u = diag[diag["in_universe"] & diag["rvol_or"].notna()].copy()
    u["abs_rest"] = (u["day_chg"] - u["chg_0930"]).abs()
    u["q"] = pd.qcut(u["rvol_or"], 5, labels=False, duplicates="drop")
    say("\n== RVOL_OR quintile vs move AFTER 09:30 (|close - 09:30 price| as % of prev close), all universe stock-days ==")
    say(u.groupby("q").agg(rvol_lo=("rvol_or", "min"), rvol_hi=("rvol_or", "max"), n=("token", "size"), mean_abs_rest=("abs_rest", "mean"), median_abs_rest=("abs_rest", "median")).to_string())

    say("\n== ORB funnel per day (universe -> candidates -> triggers -> verdicts) ==")
    say(diag[diag["in_universe"]].assign(v=lambda z: z["orb_verdict"].str.replace(r"RVOL_OR [0-9.]+ <", "RVOL_OR <", regex=True)).groupby(["day", "v"]).size().unstack(fill_value=0).T.to_string())

    sims = diag[diag["sim_r"].notna()]
    if not sims.empty:
        say("\n== ORB replay outcomes, 14-15 Dec only (estimate; entry at signal close, or_mid stop, time exit) ==")
        say(sims[["day", "symbol", "or_dir", "trigger_time", "orb_verdict", "r_pct", "cost_floor_pct", "sim_exit", "sim_r", "sim_pnl"]].to_string(index=False))

    # ---------------- engine signals (15 Dec) replay of skipped ones
    try:
        sig = rd(export, "signals")
        rdc = rd(export, "risk_decisions")
        s = sig.merge(rdc, left_on="id", right_on="signal_id", suffixes=("", "_rd"))
        s["bar_ts"] = pd.to_datetime(s["bar_ts"], utc=True).dt.tz_convert(IST)
        res = []
        for _, r in s.iterrows():
            tok, day = r["instrument_token"], r["bar_ts"].date()
            long = str(r["side"]).upper() in ("LONG", "BUY")
            x = by_tok.get(tok)
            if x is None:
                continue
            x = x[(x["day"] == day) & (x["ts"] > r["bar_ts"])].sort_values("ts")
            entry, stop = float(r["entry"]), float(r["stop"])
            tgt = float(r["target"]) if not pd.isna(r["target"]) else None
            tex = time(15, 0) if long else time(14, 50)
            exit_px, how = None, "time"
            for _, b in x.iterrows():
                if (long and b["low"] <= stop) or (not long and b["high"] >= stop):
                    exit_px, how = stop, "stop"
                    break
                if tgt is not None and ((long and b["close"] >= tgt) or (not long and b["close"] <= tgt)):
                    exit_px, how = float(b["close"]), "target"
                    break
                if (b["ts"] + pd.Timedelta(minutes=1)).time() >= tex:
                    exit_px = float(b["close"])
                    break
            rr = abs(entry - stop)
            row = diag[(diag["day"] == day) & (diag["token"] == tok)]
            bkt = row["bucket"].iloc[0] if len(row) else "B"
            q = size(entry, rr)
            move = ((exit_px - entry) if long else (entry - exit_px)) if exit_px is not None else np.nan
            cost = round_trip_pct(bkt or "B", entry) * q * entry
            res.append(dict(time=r["bar_ts"].strftime("%m-%d %H:%M"), symbol=sym.get(tok, tok), strategy=r["strategy_version"], side=r["side"], decision=r["decision"], reason=r["reason"], entry=entry, stop=stop, target=tgt, r_pct=round(rr / entry * 100, 2), cost_floor_pct=round(COST_FLOOR_X * round_trip_pct(bkt or "B", entry) * 100, 2), exit=how, r_mult=round(move / rr, 2) if rr else np.nan, pnl_est=round(move * q - cost, 0) if q else np.nan))
        er = pd.DataFrame(res)
        er.to_csv(os.path.join(out, "engine_signals_replay.csv"), index=False)
        say("\n== Engine signals (14-15 Dec) and what each would have made (estimate, Rs 500 risk sizing) ==")
        say(er.to_string(index=False))
        say(er.groupby(["strategy", "decision"]).agg(n=("pnl_est", "size"), pnl=("pnl_est", "sum"), avg_r=("r_mult", "mean")).to_string())
    except FileNotFoundError as e:
        say(f"(no engine signals: {e})")

    with open(os.path.join(out, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
