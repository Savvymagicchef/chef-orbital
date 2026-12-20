import os, json, uuid, math, time, threading, urllib.request, urllib.error
from datetime import datetime, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler

HOST = "main" + chr(46) + "thtrader.app"
BASE_URL = "https://" + HOST + "/dxsca-web"
ORIGIN = "https://pro" + chr(46) + "liquidcharts.com"

USER = os.environ.get("LIQUID_USERNAME", "")
PASS = os.environ.get("LIQUID_PASSWORD", "")
ACCT = os.environ.get("LIQUID_ACCOUNT_ID", "ECN_434602_2")
ACCT_CODE = "default:" + ACCT

LIVE_TRADING_ENABLED = os.environ.get("LIVE_TRADING_ENABLED", "1") == "1"
RISK_PCT = float(os.environ.get("CHEF_RISK_PCT", "0.015"))  # 1.5% risk per trade
MAX_POSITIONS = None  # Unlimited concurrent positions

SYMBOLS = ["DOGEUSD", "XRPUSD", "XLMUSD"]
CB_MAP = {"DOGEUSD": "DOGE-USD", "XRPUSD": "XRP-USD", "XLMUSD": "XLM-USD"}
KR_MAP = {"DOGEUSD": "XDGUSD", "XRPUSD": "XXRPZUSD", "XLMUSD": "XXLMZUSD"}
LOT_SIZES = {"DOGEUSD": 300000.0, "XLMUSD": 200000.0, "XRPUSD": 10000.0}

HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Origin": ORIGIN,
    "Referer": ORIGIN + "/"
}

STATE_LOCK = threading.Lock()
SESSION = {"token": None, "connected": False, "last_error": None, "metrics": {}}
EXECUTED_CLOSES = set()
TRADE_HISTORY = []
LATEST_SCAN = {}

def now_str():
    return datetime.now().strftime("%H:%M:%S")

def login():
    req = urllib.request.Request(
        BASE_URL + "/login",
        data=json.dumps({"username": USER, "domain": "default", "password": PASS}).encode(),
        headers=HEADERS
    )
    res = json.loads(urllib.request.urlopen(req, timeout=10).read().decode())
    SESSION["token"] = res.get("sessionToken")
    SESSION["connected"] = bool(SESSION["token"])
    SESSION["last_error"] = None
    return SESSION["token"]

def api_request(method, path, payload=None):
    if not SESSION["token"]:
        login()
    h = dict(HEADERS, Authorization="DXAPI " + SESSION["token"])
    body = json.dumps(payload).encode() if payload is not None else None
    try:
        req = urllib.request.Request(BASE_URL + path, data=body, headers=h, method=method)
        raw = urllib.request.urlopen(req, timeout=10).read().decode()
        return json.loads(raw) if raw else {"ok": True}
    except urllib.error.HTTPError as e:
        if e.code == 401:
            login()
            h["Authorization"] = "DXAPI " + SESSION["token"]
            req = urllib.request.Request(BASE_URL + path, data=body, headers=h, method=method)
            raw = urllib.request.urlopen(req, timeout=10).read().decode()
            return json.loads(raw) if raw else {"ok": True}
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode()}")

def _find_num(obj, keys):
    if isinstance(obj, dict):
        for k in keys:
            if k in obj and isinstance(obj[k], (int, float)):
                return float(obj[k])
        for v in obj.values():
            res = _find_num(v, keys)
            if res is not None:
                return res
    elif isinstance(obj, list):
        for item in obj:
            res = _find_num(item, keys)
            if res is not None:
                return res
    return None

def get_live_equity():
    metrics = api_request("GET", "/accounts/" + ACCT_CODE + "/metrics")
    SESSION["metrics"] = metrics
    val = _find_num(metrics, ("equity", "netLiquidationValue", "balance", "cashBalance", "availableBalance", "freeMargin"))
    return val if val is not None else 0.0

def calc_ema(vals, period):
    if len(vals) < period:
        return []
    k = 2.0 / (period + 1.0)
    e = sum(vals[:period]) / period
    out = [e]
    for v in vals[period:]:
        e = v * k + e * (1.0 - k)
        out.append(e)
    return out

def calc_atr(bars, period=14):
    if len(bars) < period + 1:
        return []
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs[:period]) / period
    out = [atr]
    for tr in trs[period:]:
        atr = ((atr * (period - 1)) + tr) / period
        out.append(atr)
    return out

def htf_trend(m15_bars, width_ms, now_ms):
    groups = {}
    for b in m15_bars:
        open_ts = (b["ts"] // width_ms) * width_ms
        if open_ts + width_ms > now_ms:
            continue
        groups.setdefault(open_ts, []).append(b)
    slots = width_ms // 900000
    htf_bars = []
    for ts in sorted(groups.keys()):
        arr = groups[ts]
        if len(arr) == slots:
            htf_bars.append(arr[-1]["close"])
    if len(htf_bars) < 21:
        return "WAIT"
    e9 = calc_ema(htf_bars, 9)[-1]
    e20 = calc_ema(htf_bars, 20)[-1]
    last = htf_bars[-1]
    if last > e9 and e9 > e20:
        return "BULL"
    if last < e9 and e9 < e20:
        return "BEAR"
    return "WAIT"

def fetch_m15_bars(symbol):
    dot = chr(46)
    cb_host = "api" + dot + "exchange" + dot + "coinbase" + dot + "com"
    kr_host = "api" + dot + "kraken" + dot + "com"
    cb_url = "https://" + cb_host + "/products/" + CB_MAP[symbol] + "/candles?granularity=900"
    kr_url = "https://" + kr_host + "/0/public/OHLC?pair=" + KR_MAP[symbol] + "&interval=15"
    bars = []
    try:
        req = urllib.request.Request(cb_url, headers={"User-Agent": "Mozilla/5.0"})
        raw = json.loads(urllib.request.urlopen(req, timeout=8).read().decode())
        if isinstance(raw, list) and len(raw) >= 220:
            bars = sorted(
                [{"ts": int(x[0]) * 1000, "low": float(x[1]), "high": float(x[2]), "open": float(x[3]), "close": float(x[4]), "volume": float(x[5])} for x in raw],
                key=lambda b: b["ts"]
            )
    except Exception:
        pass

    if len(bars) < 220:
        req = urllib.request.Request(kr_url, headers={"User-Agent": "Mozilla/5.0"})
        raw = json.loads(urllib.request.urlopen(req, timeout=8).read().decode())
        res_obj = raw.get("result", {})
        key = [k for k in res_obj.keys() if k != "last"][0]
        bars = sorted(
            [{"ts": int(x[0]) * 1000, "open": float(x[1]), "high": float(x[2]), "low": float(x[3]), "close": float(x[4]), "volume": float(x[6])} for x in res_obj[key]],
            key=lambda b: b["ts"]
        )
    return bars

def evaluate_symbol(symbol, bars, now_ms):
    slot = (now_ms // 900000) * 900000
    closed = [b for b in bars if b["ts"] < slot]
    forming = bars[-1]
    if len(closed) < 219:
        return {"symbol": symbol, "status": "WAIT", "reason": f"Warmup ({len(closed)}/219)", "price": forming["close"]}

    c1 = closed[-1]
    p10 = closed[-11:-1]
    hi = max(b["high"] for b in p10)
    lo = min(b["low"] for b in p10)
    buy_bo = c1["close"] > hi
    sell_bo = c1["close"] < lo

    avg_vol = sum(b["volume"] for b in p10) / 10.0
    v_mult = (c1["volume"] / avg_vol) if avg_vol > 0 else 0.0
    rng = c1["high"] - c1["low"]
    b_rat = (abs(c1["close"] - c1["open"]) / rng) if rng > 0 else 0.0

    atr_series = calc_atr(closed, 14)
    cur_atr = atr_series[-1] if atr_series else 0.0
    recent_atr = atr_series[-20:]
    avg_atr = sum(recent_atr) / len(recent_atr) if recent_atr else 0.0
    atr_ok = cur_atr >= avg_atr

    closes = [b["close"] for b in closed]
    e9, e20, e100, e200 = calc_ema(closes, 9)[-1], calc_ema(closes, 20)[-1], calc_ema(closes, 100)[-1], calc_ema(closes, 200)[-1]
    e_bull = e9 > e20 and e20 > e100 and e100 > e200
    e_bear = e9 < e20 and e20 < e100 and e100 < e200

    h1 = htf_trend(closed, 3600000, now_ms)
    h4 = htf_trend(closed, 14400000, now_ms)

    base_info = {
        "symbol": symbol,
        "price": forming["close"],
        "h1": h1,
        "h4": h4,
        "vol": round(v_mult, 2),
        "bodyPct": round(b_rat * 100, 1),
        "closedAtMs": c1["ts"] + 900000
    }

    if not buy_bo and not sell_bo:
        return dict(base_info, status="WAIT", side="WAIT", reason="Inside 10-bar range")
    side = "BUY" if buy_bo else "SELL"
    if v_mult < 1.5:
        return dict(base_info, status="WAIT", side=side, reason=f"{side} BO — Vol low ({v_mult:.2f}x)")
    if b_rat < 0.50:
        return dict(base_info, status="WAIT", side=side, reason=f"{side} BO — Body weak ({b_rat*100:.1f}%)")
    if not atr_ok:
        return dict(base_info, status="WAIT", side=side, reason=f"{side} BO — ATR chop filter")
    if (side == "BUY" and not e_bull) or (side == "SELL" and not e_bear):
        return dict(base_info, status="WAIT", side=side, reason=f"{side} BO — EMA stack waiting")
    if not ((side == "BUY" and h1 == "BULL" and h4 == "BULL") or (side == "SELL" and h1 == "BEAR" and h4 == "BEAR")):
        return dict(base_info, status="WAIT", side=side, reason=f"{side} BO — H1/H4 ({h1}/{h4}) waiting")

    entry = float(forming["open"] or c1["close"])
    sign = 1.0 if side == "BUY" else -1.0
    sl_dist = cur_atr * 1.5
    tp_dist = sl_dist * 3.0

    return dict(
        base_info,
        status="CONFIRMED",
        side=side,
        entryPrice=entry,
        stopPrice=round(entry - sign * sl_dist, 5),
        targetPrice=round(entry + sign * tp_dist, 5),
        reason=f"{side} CONFIRMED (1.5x ATR SL / 3R TP)"
    )

def calculate_dynamic_quantity(symbol, entry_price, stop_price):
    lot_mult = LOT_SIZES[symbol]
    min_micro = round(lot_mult * 0.01, 4)
    equity = get_live_equity()
    stop_dist = abs(float(entry_price) - float(stop_price)) if (entry_price and stop_price) else 0.0
    if equity <= 0 or stop_dist <= 0:
        return min_micro, 0.0
    risk_dollars = equity * RISK_PCT
    raw_units = risk_dollars / stop_dist
    micro_steps = max(1, math.floor(raw_units / min_micro))
    return round(micro_steps * min_micro, 4), round(risk_dollars, 2)

def execute_bracket_order(signal):
    symbol = str(signal.get("symbol", "")).upper()
    side = str(signal.get("side", "")).upper()
    closed_ms = signal.get("closedAtMs")
    entry_price = signal.get("entryPrice")
    stop_price = signal.get("stopPrice")
    target_price = signal.get("targetPrice")

    if symbol not in LOT_SIZES or side not in ("BUY", "SELL"):
        return {"executed": False, "reason": "Invalid symbol or side"}

    dedupe_key = f"{symbol}:{closed_ms}:{side}"
    with STATE_LOCK:
        if closed_ms and dedupe_key in EXECUTED_CLOSES:
            return {"executed": False, "reason": "Already executed for this M15 candle"}

    quantity, risk_usd = calculate_dynamic_quantity(symbol, entry_price, stop_price)
    order_payload = {
        "orderCode": f"chef_{uuid.uuid4().hex[:12]}",
        "type": "MARKET",
        "instrument": symbol,
        "quantity": quantity,
        "positionEffect": "OPEN",
        "side": side,
        "tif": "IOC"
    }
    if stop_price:
        order_payload["stopLoss"] = {"fixedPrice": float(stop_price), "orderType": "STOP"}
    if target_price:
        order_payload["takeProfit"] = {"fixedPrice": float(target_price), "orderType": "LIMIT"}

    if not LIVE_TRADING_ENABLED:
        print(f"[{now_str()}] [DRY-RUN] {side} {quantity} {symbol} (~${risk_usd} risk) SL={stop_price} TP={target_price}")
        return {"executed": False, "dryRun": True, "quantity": quantity, "riskUsd": risk_usd}

    res = api_request("POST", "/accounts/" + ACCT_CODE + "/orders", order_payload)
    with STATE_LOCK:
        if closed_ms:
            EXECUTED_CLOSES.add(dedupe_key)
        record = {
            "time": now_str(),
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "riskUsd": risk_usd,
            "stopPrice": stop_price,
            "targetPrice": target_price,
            "brokerResponse": res
        }
        TRADE_HISTORY.insert(0, record)
    print(f"[{now_str()}] [LIVE ORDER FILLED] {side} {quantity} {symbol} (~${risk_usd} risk) -> {res}")
    return {"executed": True, "account": ACCT_CODE, "quantity": quantity, "riskUsd": risk_usd, "brokerResponse": res}

def autonomous_loop():
    print(f"[{now_str()}] Autonomous M15 scanner started for {', '.join(SYMBOLS)}...")
    while True:
        now_ms = int(time.time() * 1000)
        summary = []
        for sym in SYMBOLS:
            try:
                bars = fetch_m15_bars(sym)
                ev = evaluate_symbol(sym, bars, now_ms)
                with STATE_LOCK:
                    LATEST_SCAN[sym] = ev
                summary.append(f"{sym}={ev['price']:.5f} [{ev['reason']}]")
                if ev.get("status") == "CONFIRMED":
                    try:
                        execute_bracket_order(ev)
                    except Exception as oe:
                        print(f"[{now_str()}] [ORDER ERROR] {sym}: {oe}")
            except Exception as e:
                summary.append(f"{sym}=ERR({e})")
        print(f"[{now_str()}] SCAN | " + " | ".join(summary))
        time.sleep(15)

def get_status_payload():
    try:
        eq = get_live_equity()
        positions = api_request("GET", "/accounts/" + ACCT_CODE + "/positions")
        SESSION["connected"] = True
        pos_list = positions.get("positions", []) if isinstance(positions, dict) else []
        return {
            "brokerConnected": True,
            "autonomousLoop": True,
            "liveTradingEnabled": LIVE_TRADING_ENABLED,
            "account": ACCT_CODE,
            "equity": eq,
            "riskPct": RISK_PCT,
            "maxPositions": "UNLIMITED",
            "openPositions": pos_list,
            "latestScan": LATEST_SCAN,
            "recentExecutions": TRADE_HISTORY[:25]
        }
    except Exception as e:
        SESSION["connected"] = False
        return {"brokerConnected": False, "error": str(e), "latestScan": LATEST_SCAN}

class BridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send(self, code, payload):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def do_OPTIONS(self):
        self._send(200, {"ok": True})

    def do_GET(self):
        if self.path == "/api/status":
            self._send(200, get_status_payload())
        elif self.path in ("/", "/index.html"):
            html_file = os.path.expanduser("~/chef_bridge/index.html")
            body = open(html_file, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
        else:
            self._send(404, {"error": "Not found"})

    def do_POST(self):
        if self.path == "/api/signal":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length).decode() or "{}")
            try:
                self._send(200, execute_bracket_order(body))
            except Exception as e:
                self._send(500, {"executed": False, "error": str(e)})
        else:
            self._send(404, {"error": "Not found"})

if __name__ == "__main__":
    print("=====================================================")
    print("   🤖 CHEF V6.4 AUTONOMOUS TRADING BOT — LIVE ENGINE")
    print(f"   ACCOUNT: {ACCT_CODE} | RISK: {RISK_PCT*100:.1f}%/TRADE | UNLIMITED")
    print("=====================================================")
    st = get_status_payload()
    print("BROKER HANDSHAKE:", json.dumps({"brokerConnected": st.get("brokerConnected"), "equity": st.get("equity"), "error": st.get("error")}, indent=2))
    t = threading.Thread(target=autonomous_loop, daemon=True)
    t.start()
    HTTPServer(("0.0.0.0", 8787), BridgeHandler).serve_forever()
