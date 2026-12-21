import os, json, urllib.request
from datetime import datetime, timezone

SCALP_JOURNAL = os.path.expanduser("~/chef_bridge/scalp_paper_journal.jsonl")
CB_MAP = {"DOGEUSD": "DOGE-USD", "XRPUSD": "XRP-USD", "XLMUSD": "XLM-USD"}
PIP_SIZES = {"DOGEUSD": 0.0001, "XRPUSD": 0.0001, "XLMUSD": 0.0001}

LIVE_TICKS = {}  # Updated via /api/tick from Liquid Charts Pro or ticker fallback
OPEN_SCALPS = []
SEEN_SCALP_CLOSES = set()

def log_scalp(rec):
    try:
        with open(SCALP_JOURNAL, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass

def update_live_tick(symbol, bid, ask, broker_ms=None):
    sym = str(symbol).upper()
    b, a = float(bid or 0), float(ask or 0)
    if b > 0 and a >= b:
        LIVE_TICKS[sym] = {"bid": b, "ask": a, "spread": a - b, "brokerMs": broker_ms}

def get_spread_pips(symbol):
    sym = str(symbol).upper()
    pip = PIP_SIZES.get(sym, 0.0001)
    if sym in LIVE_TICKS:
        return LIVE_TICKS[sym]["spread"] / pip
    # Fallback live ticker check from Coinbase Exchange
    try:
        dot = chr(46)
        url = "https://api" + dot + "exchange" + dot + "coinbase" + dot + "com/products/" + CB_MAP[sym] + "/ticker"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        tk = json.loads(urllib.request.urlopen(req, timeout=4).read().decode())
        b, a = float(tk.get("bid") or 0), float(tk.get("ask") or 0)
        if b > 0 and a >= b:
            update_live_tick(sym, b, a)
            return (a - b) / pip
    except Exception:
        pass
    return 3.5  # Conservative default spread in pips

def fetch_m1_bars(symbol):
    dot = chr(46)
    url = "https://api" + dot + "exchange" + dot + "coinbase" + dot + "com/products/" + CB_MAP[symbol] + "/candles?granularity=60"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = json.loads(urllib.request.urlopen(req, timeout=6).read().decode())
    if not isinstance(raw, list) or len(raw) < 60:
        return []
    return sorted(
        [{"ts": int(x[0]) * 1000, "low": float(x[1]), "high": float(x[2]), "open": float(x[3]), "close": float(x[4]), "volume": float(x[5])} for x in raw],
        key=lambda b: b["ts"]
    )

def m5_trend(m1_bars):
    # Aggregate M1 into M5 closes
    groups = {}
    for b in m1_bars:
        slot = (b["ts"] // 300000) * 300000
        groups.setdefault(slot, []).append(b)
    closes = [groups[k][-1]["close"] for k in sorted(groups.keys()) if len(groups[k]) == 5]
    if len(closes) < 21:
        return "WAIT"
    def ema(vals, p):
        k = 2.0 / (p + 1.0)
        e = sum(vals[:p]) / p
        for v in vals[p:]:
            e = v * k + e * (1.0 - k)
        return e
    e9, e20, last = ema(closes, 9), ema(closes, 20), closes[-1]
    if last > e9 and e9 > e20:
        return "BULL"
    if last < e9 and e9 < e20:
        return "BEAR"
    return "WAIT"

def scan_m1_scalp(symbol, now_ms):
    now_dt = datetime.now(timezone.utc)
    # Restrict scalping to active liquidity hours (12:00 - 22:00 UTC)
    if not (12 <= now_dt.hour <= 22):
        return {"symbol": symbol, "status": "OFF_HOURS", "reason": "Outside 12-22 UTC liquidity window"}

    bars = fetch_m1_bars(symbol)
    if len(bars) < 60:
        return {"symbol": symbol, "status": "WARMUP", "reason": "Insufficient M1 bars"}

    slot = (now_ms // 60000) * 60000
    closed = [b for b in bars if b["ts"] < slot]
    forming = bars[-1]
    c1 = closed[-1]
    p12 = closed[-13:-1]

    hi = max(b["high"] for b in p12)
    lo = min(b["low"] for b in p12)
    rng = c1["high"] - c1["low"]
    if rng <= 0:
        return {"symbol": symbol, "status": "WAIT", "reason": "Zero M1 range"}

    avg_vol = sum(b["volume"] for b in p12) / 12.0
    v_mult = (c1["volume"] / avg_vol) if avg_vol > 0 else 0.0
    lower_wick = min(c1["open"], c1["close"]) - c1["low"]
    upper_wick = c1["high"] - max(c1["open"], c1["close"])
    close_pos = (c1["close"] - c1["low"]) / rng
    t5 = m5_trend(closed)

    bull_sweep = (c1["low"] < lo) and (c1["close"] > lo) and ((lower_wick / rng) >= 0.50) and (close_pos >= 0.60) and (t5 == "BULL") and (v_mult >= 1.8)
    bear_sweep = (c1["high"] > hi) and (c1["close"] < hi) and ((upper_wick / rng) >= 0.50) and (close_pos <= 0.40) and (t5 == "BEAR") and (v_mult >= 1.8)

    if not bull_sweep and not bear_sweep:
        return {"symbol": symbol, "status": "WAIT", "m5": t5, "reason": "Scanning M1 sweep + M5 trend"}

    side = "BUY" if bull_sweep else "SELL"
    pip = PIP_SIZES.get(symbol, 0.0001)
    spread_pips = get_spread_pips(symbol)

    # Stop loss just beyond sweep wick + 1 spread buffer; Target = 2.0R
    entry = float(forming["open"] or c1["close"])
    wick_ext = c1["low"] if side == "BUY" else c1["high"]
    raw_stop_dist = abs(entry - wick_ext) + (spread_pips * pip)
    stop_pips = raw_stop_dist / pip
    target_pips = stop_pips * 2.0

    # STRICT 4x SPREAD-TO-TARGET GATE
    if target_pips < (4.0 * spread_pips):
        return {
            "symbol": symbol,
            "status": "SPREAD_VETO",
            "reason": f"Target {target_pips:.1f}p < 4x spread ({spread_pips:.1f}p)"
        }

    sign = 1.0 if side == "BUY" else -1.0
    scalp_id = f"SCALP_{symbol}_{c1['ts'] + 60000}_{side}"
    if scalp_id in SEEN_SCALP_CLOSES:
        return {"symbol": symbol, "status": "SEEN", "reason": "Already logged"}

    SEEN_SCALP_CLOSES.add(scalp_id)
    rec = {
        "id": scalp_id,
        "strategy": "SCALP",
        "symbol": symbol,
        "side": side,
        "entry": entry,
        "sl": round(entry - sign * raw_stop_dist, 5),
        "tp": round(entry + sign * (raw_stop_dist * 2.0), 5),
        "riskDist": raw_stop_dist,
        "spreadPips": round(spread_pips, 2),
        "targetPips": round(target_pips, 2),
        "volMult": round(v_mult, 2),
        "hourUtc": now_dt.hour,
        "dayOfWeek": now_dt.weekday(),
        "status": "OPENED",
        "openedAt": now_dt.strftime("%H:%M:%S")
    }
    OPEN_SCALPS.append(rec)
    log_scalp(rec)
    return rec

def update_open_scalps(symbol, cur_px, on_close_cb=None):
    if cur_px <= 0:
        return
    keep = []
    for s in OPEN_SCALPS:
        if s["symbol"] != symbol:
            keep.append(s)
            continue
        side, entry, risk = s["side"], s["entry"], s["riskDist"]
        fav_r = ((cur_px - entry) if side == "BUY" else (entry - cur_px)) / risk
        if fav_r >= 2.0:
            closed = dict(s, status="CLOSED", exitReason="SCALP_2R_TP", exitPrice=cur_px, netR=2.0, closedAt=datetime.now().strftime("%H:%M:%S"))
            log_scalp(closed)
            if on_close_cb:
                on_close_cb()
            continue
        if fav_r <= -1.0:
            closed = dict(s, status="CLOSED", exitReason="SCALP_SL", exitPrice=cur_px, netR=-1.0, closedAt=datetime.now().strftime("%H:%M:%S"))
            log_scalp(closed)
            if on_close_cb:
                on_close_cb()
            continue
        keep.append(s)
    OPEN_SCALPS[:] = keep
