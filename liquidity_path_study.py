import os, glob, json

OUT_JOURNAL = os.path.expanduser("~/chef_bridge/liquidity_path_research.jsonl")
PATH_PRIORS_FILE = os.path.expanduser("~/chef_bridge/liquidity_path_priors.json")
SPREAD_PIPS = 3.8  # Conservative spread deduction per trade

def load_merged_ohlc():
    files = sorted(glob.glob(os.path.expanduser("~/Downloads/CHEF_*M15_OHLC*.json")))
    by_ts = {}
    for fp in files:
        raw = json.load(open(fp, "r", encoding="utf-8"))
        d = raw.get("data", raw) if isinstance(raw, dict) else raw
        bars = d if isinstance(d, list) else (d.get("bars") or d.get("candles") or d.get("rows") or [])
        for b in bars:
            if isinstance(b, dict) and "ts" in b and "close" in b:
                by_ts[int(b["ts"])] = {
                    "ts": int(b["ts"]),
                    "open": float(b["open"]),
                    "high": float(b["high"]),
                    "low": float(b["low"]),
                    "close": float(b["close"]),
                    "volume": float(b.get("volume") or 0.0)
                }
    merged = [by_ts[k] for k in sorted(by_ts.keys())]
    return len(files), merged

def find_ohlc_pivots(window_bars, left=2, right=2):
    highs, lows = [], []
    for i in range(left, len(window_bars) - right):
        h = window_bars[i]["high"]
        l = window_bars[i]["low"]
        if all(h > window_bars[i - k]["high"] for k in range(1, left + 1)) and all(h >= window_bars[i + k]["high"] for k in range(1, right + 1)):
            highs.append((i, h))
        if all(l < window_bars[i - k]["low"] for k in range(1, left + 1)) and all(l <= window_bars[i + k]["low"] for k in range(1, right + 1)):
            lows.append((i, l))
    return highs, lows

def calc_true_atr(bars_slice):
    trs = []
    for i in range(1, len(bars_slice)):
        h, l, pc = bars_slice[i]["high"], bars_slice[i]["low"], bars_slice[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / len(trs) if trs else 0.0

def run_ohlc_study():
    fcount, bars = load_merged_ohlc()
    print(f"MERGED {fcount} OHLC FILES -> {len(bars)} UNIQUE CAUSAL M15 BARS")
    if len(bars) < 200:
        return

    pip_val = 0.0001
    events = []

    for t in range(100, len(bars) - 20, 2):
        cur_close = bars[t]["close"]
        spread_px = cur_close * 0.0005
        atr = calc_true_atr(bars[t - 15:t + 1])
        if atr <= 0:
            continue

        # Active dealing range: prior 20 closed bars [t-19 : t+1]
        r_slice = bars[t - 19:t + 1]
        r_hi = max(b["high"] for b in r_slice)
        r_lo = min(b["low"] for b in r_slice)

        # Internal swing highs/lows strictly inside (r_lo, r_hi)
        int_h, int_l = find_ohlc_pivots(r_slice, 2, 2)
        ext_h, ext_l = find_ohlc_pivots(bars[t - 100:t - 19], 3, 3)

        levels = {}
        ia = [p for _, p in int_h if cur_close < p < r_hi]
        ib = [p for _, p in int_l if r_lo < p < cur_close]
        ea = [p for _, p in ext_h if p > r_hi]
        eb = [p for _, p in ext_l if p < r_lo]

        if ia: levels["INT_HIGH"] = min(ia)
        if ib: levels["INT_LOW"] = max(ib)
        if ea: levels["EXT_HIGH"] = min(ea)
        if eb: levels["EXT_LOW"] = max(eb)
        if not levels:
            continue

        # Track first level touched on bars [t+1 : t+9] using real OHLC high/low/close
        first_lvl, first_px, reach_idx, interaction, trig_range = None, None, None, None, 0.0
        for k in range(t + 1, min(len(bars), t + 9)):
            b = bars[k]
            hit = None
            for lname, lpx in levels.items():
                if lname.endswith("HIGH") and b["high"] >= lpx:
                    inter = "SWEEP_RECLAIM" if b["close"] < lpx else "CLOSE_BEYOND"
                    hit = (lname, lpx, inter, b["high"] - b["low"])
                    break
                if lname.endswith("LOW") and b["low"] <= lpx:
                    inter = "SWEEP_RECLAIM" if b["close"] > lpx else "CLOSE_BEYOND"
                    hit = (lname, lpx, inter, b["high"] - b["low"])
                    break
            if hit:
                first_lvl, first_px, interaction, trig_range = hit
                reach_idx = k
                break

        if not first_lvl or reach_idx is None or (reach_idx + 12) >= len(bars):
            continue

        if first_lvl.endswith("HIGH"):
            trade_side = "SELL" if interaction == "SWEEP_RECLAIM" else "BUY"
        else:
            trade_side = "BUY" if interaction == "SWEEP_RECLAIM" else "SELL"

        entry_px = bars[reach_idx + 1]["open"]
        sl_dist = max(atr * 1.5, spread_px * 2.0)
        tp_dist = sl_dist * 2.5
        sign = 1.0 if trade_side == "BUY" else -1.0

        is_overextended = (trig_range > 2.0 * atr)
        room_ext = 999.0
        if trade_side == "SELL" and "EXT_LOW" in levels:
            room_ext = entry_px - levels["EXT_LOW"]
        elif trade_side == "BUY" and "EXT_HIGH" in levels:
            room_ext = levels["EXT_HIGH"] - entry_px
        blocked_ext_wall = (interaction == "CLOSE_BEYOND") and (room_ext < 1.2 * atr)

        spread_cost_r = spread_px / sl_dist
        outcome_r = -spread_cost_r
        for m in range(reach_idx + 1, min(len(bars), reach_idx + 13)):
            bm = bars[m]
            worst_fav = ((bm["low"] - entry_px) if sign > 0 else (entry_px - bm["high"]))
            best_fav = ((bm["high"] - entry_px) if sign > 0 else (entry_px - bm["low"]))
            if worst_fav <= -sl_dist:
                outcome_r = -1.0 - spread_cost_r
                break
            if best_fav >= tp_dist:
                outcome_r = 2.5 - spread_cost_r
                break

        events.append({
            "ts": bars[t]["ts"],
            "pathKey": f"{first_lvl}:{interaction}",
            "tradeSide": trade_side,
            "isOverextended": is_overextended,
            "blockedExtWall": blocked_ext_wall,
            "afterSpreadR": round(outcome_r, 3)
        })

    with open(OUT_JOURNAL, "w", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev) + "\n")

    split = int(len(events) * 0.60)
    disc, holdout = events[:split], events[split:]

    print(f"\nTOTAL M15 OHLC PATH EVENTS: {len(events)} (Discovery={len(disc)} | Untouched Holdout={len(holdout)})")
    disc_map = {}
    for e in disc:
        disc_map.setdefault(e["pathKey"], []).append(e["afterSpreadR"])

    priors = {}
    print("\n=== 1. DISCOVERY SET (FIRST 60%) — PATH EXPECTANCY ===")
    for pk, rs in sorted(disc_map.items(), key=lambda x: sum(x[1])/len(x[1]), reverse=True):
        avg_r = sum(rs) / len(rs)
        wr = sum(1 for r in rs if r > 0) / len(rs) * 100.0
        priors[pk] = {"n": len(rs), "winRate": round(wr, 1), "avgAfterSpreadR": round(avg_r, 3)}
        print(f"  {pk:26s} | N={len(rs):3d} | WinRate={wr:5.1f}% | AvgAfterSpread={avg_r:+.3f}R")

    json.dump(priors, open(PATH_PRIORS_FILE, "w", encoding="utf-8"), indent=2)

    def fmt(label, arr):
        if not arr:
            return f"  {label:40s} | N=  0 | No trades"
        wr = sum(1 for r in arr if r > 0) / len(arr) * 100.0
        return f"  {label:40s} | N={len(arr):3d} | WinRate={wr:5.1f}% | Net={sum(arr):+6.2f}R | Avg={sum(arr)/len(arr):+.3f}R"

    print("\n=== 2. UNTOUCHED LATER HOLDOUT (LAST 40%) ===")
    print(fmt("1. Unfiltered Baseline (All)", [e["afterSpreadR"] for e in holdout]))
    print(fmt("2. Filtered (No >2x ATR Chase / ExtWall)", [e["afterSpreadR"] for e in holdout if not e["isOverextended"] and not e["blockedExtWall"]]))
    print(fmt("3. Vetoed Traps (Chase / ExtWall)", [e["afterSpreadR"] for e in holdout if e["isOverextended"] or e["blockedExtWall"]]))
    print(fmt("4. All BUY Setups (Filtered)", [e["afterSpreadR"] for e in holdout if e["tradeSide"] == "BUY" and not e["isOverextended"] and not e["blockedExtWall"]]))
    print(fmt("5. All SELL Setups (Filtered)", [e["afterSpreadR"] for e in holdout if e["tradeSide"] == "SELL" and not e["isOverextended"] and not e["blockedExtWall"]]))
    print(fmt("6. EXT_HIGH:SWEEP_RECLAIM Only", [e["afterSpreadR"] for e in holdout if e["pathKey"] == "EXT_HIGH:SWEEP_RECLAIM"]))
    print(fmt("7. All SWEEP_RECLAIM Setups", [e["afterSpreadR"] for e in holdout if e["pathKey"].endswith("SWEEP_RECLAIM")]))

if __name__ == "__main__":
    run_ohlc_study()
