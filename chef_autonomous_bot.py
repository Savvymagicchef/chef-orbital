"""CHEF Mac dry run. No broker credentials, orders, account access or writable HTTP routes."""
import json, math, os, sqlite3, threading, time, urllib.request
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
import runpy as _runner
controls = _runner.run_path(str(ROOT / 'chef_controls.py'))
DB = ROOT / "dry_run.sqlite3"
SYMBOLS = ("DOGEUSD","XRPUSD","XLMUSD")
KR_MAP = {"DOGEUSD":"XDGUSD","XRPUSD":"XXRPZUSD","XLMUSD":"XXLMZUSD"}
MAX_POSITIONS = 3
M = 900000
WINDOW = 400
LIVE_TRADING_ENABLED = False
SCANS = {}
LOCK = threading.Lock()
CACHE = {}

def read_public(url):
    req = urllib.request.Request(url, headers={"User-Agent":"ChefOrbitalPaper/1.0"})
    with urllib.request.urlopen(req, timeout=6) as r:
        return json.load(r)

def normalize(raw, source, slot):
    by_time = {}
    for row in raw:
        ts = int(row[0])*1000
        if not slot-(WINDOW-1)*M <= ts <= slot:
            continue
        if source == 'Coinbase':
            lo, hi, op, cl, vol = map(float,row[1:6])
        else:
            op, hi, lo, cl, vol = map(float,(row[1],row[2],row[3],row[4],row[6]))
        if (ts % M or not all(map(math.isfinite,(lo,hi,op,cl,vol))) or
                not 0 < lo <= min(op,cl) <= max(op,cl) <= hi or vol < 0):
            raise ValueError("Invalid M15 bar")
        b = dict(ts=ts,low=lo,high=hi,open=op,close=cl,volume=vol)
        if ts in by_time and by_time[ts] != b:
            raise ValueError("Conflicting M15 bar")
        by_time[ts] = b
    if len(by_time) != WINDOW:
        raise ValueError("Incomplete M15 window")
    return [by_time[k] for k in sorted(by_time)]

def fetch_m15_bars(symbol, slot):
    cached = CACHE.get(symbol)
    if cached and cached[0] == slot:
        return cached[1:]
    end = slot//1000
    try:
        base = 'https://api.exchange.coinbase.com/products/'+symbol[:-3]+'-USD/candles?granularity=900'
        raw = []
        for start in (end-399*900,end-199*900):
            page = read_public(f'{base}&start={start}&end={start+200*900-1}')
            if not isinstance(page,list):
                raise ValueError("Missing page")
            raw.extend(page)
        source = "Coinbase"
        bars = normalize(raw,source,slot)
    except (OSError,ValueError,IndexError,KeyError,TypeError,OverflowError):
        result = read_public("https://api.kraken.com/0/public/OHLC?pair="+KR_MAP[symbol]+"&interval=15")
        if result.get('error'):
            raise ValueError("Kraken unavailable")
        (rows,) = [v for k,v in result['result'].items() if k!='last']
        source = "Kraken"
        bars = normalize(rows,source,slot)
    CACHE[symbol] = (slot,bars,source)
    return bars,source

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

def calc_adx(bars, period=14):
    if len(bars) < period * 2 + 1:
        return 0.0
    plus_dm, minus_dm, tr = [], [], []
    for i in range(1, len(bars)):
        up = bars[i]["high"] - bars[i - 1]["high"]
        dn = bars[i - 1]["low"] - bars[i]["low"]
        plus_dm.append(up if (up > dn and up > 0) else 0.0)
        minus_dm.append(dn if (dn > up and dn > 0) else 0.0)
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    def smooth(arr, p):
        s = sum(arr[:p])
        out = [s]
        for v in arr[p:]:
            s = s - (s / p) + v
            out.append(s)
        return out
    sm_tr, sm_p, sm_m = smooth(tr, period), smooth(plus_dm, period), smooth(minus_dm, period)
    dx = []
    for t_v, p_v, m_v in zip(sm_tr, sm_p, sm_m):
        if t_v <= 0:
            dx.append(0.0)
            continue
        p_di, m_di = 100.0 * (p_v / t_v), 100.0 * (m_v / t_v)
        den = p_di + m_di
        dx.append((100.0 * abs(p_di - m_di) / den) if den > 0 else 0.0)
    if len(dx) < period:
        return 0.0
    adx = sum(dx[:period]) / period
    for v in dx[period:]:
        adx = ((adx * (period - 1)) + v) / period
    return adx

def evaluate_symbol(symbol, bars, now_ms):
    slot = (now_ms // 900000) * 900000
    closed = [b for b in bars if b["ts"] < slot]
    forming = bars[-1]
    if (len(closed) < 336 + (slot // M) % 16 or forming["ts"] != slot or
            any(b["ts"] != slot-(len(closed)-i)*M for i,b in enumerate(closed))):
        return {"symbol": symbol, "status": "WAIT", "reason": "H4 history incomplete", "price": forming["close"]}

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

    adx14 = calc_adx(closed, 14)
    base_info = {
        "adx14": round(adx14, 2), "adxMinimum": 22.0, "adxPass": adx14 >= 22.0,
        "symbol": symbol,
        "price": c1["close"],
        "ema": "BULL" if e_bull else "BEAR" if e_bear else "MIX",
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
    if not atr_ok or adx14 < 22.0:
        return dict(base_info, status="WAIT", side=side, reason=f"{side} BO — Regime chop (ADX {adx14:.1f})")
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

# One atomic decision per symbol and M15 close. Simulated slots only.
def init(db):
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS attempts(
          symbol TEXT, bar INTEGER, side TEXT, source TEXT, stop REAL, target REAL,
          outcome TEXT, last_bar INTEGER, PRIMARY KEY(symbol,bar));
        CREATE UNIQUE INDEX IF NOT EXISTS one_active_per_symbol ON attempts(symbol)
          WHERE outcome IN ('OPEN','PENDING','REVIEW');
        """)

def process(db, symbol, bars, source, now):
    slot = now//M*M
    if symbol not in SYMBOLS or len(bars)!=WINDOW or bars[-1]['ts']!=slot:
        raise ValueError('Invalid history')
    ev = evaluate_symbol(symbol,bars,now)
    ev.update(source=source,observed=now,bar=slot,
              completeH4=(len(bars)-1-(slot//M)%16)//16)
    active = "outcome IN ('OPEN','PENDING','REVIEW')"
    with controls['guard']() as paused, closing(sqlite3.connect(db,timeout=5)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        current = con.execute("SELECT side,source,stop,target,last_bar,outcome FROM attempts WHERE symbol=? AND "+active,(symbol,)).fetchone()
        if current and current[5]=='OPEN':
            side,venue,sl,tp,last,_ = current
            if venue != source or last > slot or last < bars[0]['ts']:
                con.execute("UPDATE attempts SET outcome='REVIEW' WHERE symbol=? AND outcome='OPEN'",(symbol,))
            else:
                for bar in bars[:-1]:
                    if bar['ts'] < last:
                        continue
                    hit_sl = bar['low']<=sl if side=="BUY" else bar['high']>=sl
                    hit_tp = bar['high']>=tp if side=="BUY" else bar['low']<=tp
                    result = "AMBIGUOUS" if hit_sl and hit_tp else "STOP" if hit_sl else "TARGET" if hit_tp else "OPEN"
                    con.execute("UPDATE attempts SET outcome=?,last_bar=? WHERE symbol=? AND outcome='OPEN'",(result,bar['ts']+M,symbol))
                    if result!='OPEN':
                        break
        if ev['status']=='CONFIRMED':
            prev = con.execute("SELECT outcome FROM attempts WHERE symbol=? AND bar=?",(symbol,slot)).fetchone()
            if prev:
                ev['decision']=prev[0]
            else:
                used = [r[0] for r in con.execute("SELECT symbol FROM attempts WHERE "+active)]
                decision = "LIMIT" if len(used)>=MAX_POSITIONS else "OCCUPIED" if symbol in used else "OPEN"
                if paused:
                    decision = 'PAUSED'
                sl,tp,entry=ev['stopPrice'],ev['targetPrice'],ev['entryPrice']
                if not (0 < sl < entry < tp if ev['side']=='BUY' else 0 < tp < entry < sl):
                    decision="INVALID_LEVELS"
                con.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?)",
                            (symbol,slot,ev['side'],source,sl,tp,decision,slot))
                ev['decision']=decision
        else:
            ev['decision']='WAIT'
    return ev

_brain_capture=None
def record_scan(ev,bars):
    global _brain_capture
    try:
        if _brain_capture is None:
            import runpy
            _brain_capture=runpy.run_path(str(ROOT/'chef_learner.py'))['capture']
        _brain_capture(ev,bars,calc_atr)
    except Exception as exc:
        print('Observation unavailable',type(exc).__name__,flush=True)

def scan_once():
    for sym in SYMBOLS:
        now = int(time.time()*1000)
        slot = now//M*M
        try:
            bars,venue = fetch_m15_bars(sym,slot)
            now = int(time.time()*1000)
            ev = process(DB,sym,bars,venue,now)
            record_scan(ev,bars)
            # Surface the active rule in the existing read-only Orbital reason line.
            if "adx14" in ev:
                comparison = "pass" if ev["adxPass"] else "below minimum"
                reason = ev["reason"].partition(" (ADX ")[0]
                ev["reason"] = f"{reason} · ADX {ev['adx14']:g} ({comparison}, min 22)"
        except Exception as err:
            print(sym,type(err).__name__,flush=True)
            ev = dict(symbol=sym,status='WAIT',side='WAIT',reason='History or ledger unavailable',observed=now)
        with LOCK:
            SCANS[sym]=ev


def scalp_summary():
    try:
        data=json.loads((ROOT/'scalp_paper_status.json').read_bytes())
        if data['live'] is not False or data['mode']!='SCALP_PAPER_2':return None
        fields='updated open closed excluded faults scans samples'
        out={k:data[k] for k in fields.split()}
        if all(type(n) is int and n>=0 for n in out.values()) and out['open']<=len(SYMBOLS):
            return out
    except (OSError,ValueError,TypeError,KeyError):
        pass
    return None

def autonomous_loop():
    while True:
        scan_once()
        time.sleep(15)

def get_status_payload():
    with LOCK:
        scans=dict(SCANS)
    with closing(sqlite3.connect(DB)) as con:
        slots = dict(con.execute("SELECT symbol,outcome FROM attempts WHERE outcome IN ('OPEN','PENDING','REVIEW')"))
    return dict(mode="CHEF_DRY_1",brokerConnected=False,liveTradingEnabled=False,
                killed=controls['stopped'](),maxPositions=MAX_POSITIONS,maxPerSymbol=1,latestScan=scans,paperSlots=slots)

def sweep_scorecard():
    """Public projection. Never send the raw worker status, errors, positions or ledger."""
    with (ROOT/'sweep_paper_status.json').open('rb') as source:
        raw=source.read(65537)
    if len(raw)>65536:
        raise ValueError()
    src=json.loads(raw)
    at=src['updated']
    now=int(time.time()*1000)
    if (src['mode']!='SWEEP_PAPER_1' or src['live'] is not False or
        type(at) is not int or not 0<at<=now+2000 or type(src['errors']) is not dict):
        raise ValueError()
    summary={}
    for sym in SYMBOLS:
        row=src['summary'][sym]
        n,w,f,opened,excluded=(row[k] for k in ('closed','wins','flat','opened','excluded'))
        net=row['totalR']
        if (any(type(i) is not int or not 0<=i<=10**8 for i in (n,w,f,opened,excluded)) or
            type(net) not in (int,float) or not math.isfinite(net) or (not n and net!=0) or
            w+f>n or opened-n-excluded not in (0,1)):
            raise ValueError()
        book=src['books'][sym]
        bar=book['bar']
        if (type(bar) is not int or bar%M or bar>at or
                (book['position'] is not None) != bool(opened-n-excluded)):
            raise ValueError()
        summary[sym]=dict(closed=n,wins=w,flat=f,open=opened-n-excluded,excluded=excluded,
                          totalR=round(net,10),current=sym not in src['errors'] and bar==now//M*M)
    return dict(mode='SWEEP_PAPER_1',live=False,updated=at,summary=summary)


def rapid_scorecard():
    """Read a bounded snapshot of the Coinbase paper trial. Never return raw rows."""
    with (ROOT / 'scalp_paper_status.json').open('rb') as src:
        data = json.loads(src.read(65536))
    mode, stream = 'SCALP_PAPER_2', 'CB_L2_30_10_5_V1'
    stamp = data['updated']
    now = int(time.time()*1000)
    if (data['live'] is not False or data['mode'] != mode or data['stream'] != stream or
            data['profile'] != 'M1_M5_30_10_V1' or data['lots'] != .26 or
            data['tpPips'] != 30 or data['slPips'] != 10 or
            type(stamp) is not int or not 0 <= now-stamp <= 15000 or
            data['timing']['connected'] is not True or data['faults'] != 0):
        raise ValueError('No fresh paper stream')

    def number(value):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError('Bad paper value')
        return value

    c = data['comparison']
    summary = {k: c[k] for k in ('paired','excluded','spreadIneligible','fiveWins','tenWins')}
    if (any(type(n) is not int or n < 0 for n in (*summary.values(),data['open'])) or
            max(summary['fiveWins'],summary['tenWins']) > summary['paired']):
        raise ValueError('Invalid counts')
    for k in ('fivePips','tenPips'):
        summary[k] = number(c[k])

    # Status is atomically published every two seconds. Ignore later events
    # until the next snapshot, especially when a close races this read.
    with (ROOT / 'scalp_rapid_3010.jsonl').open('rb') as src:
        start = max(0, src.seek(0,2)-131072)
        src.seek(start)
        lines = src.read(131072).split(b'\n')[int(start > 0):-1]
    markets = {}
    for line in reversed(lines):
        row = json.loads(line)
        if row.get('stream') != stream or row['at'] > stamp:
            continue
        sym, state = row['symbol'], row['status']
        if sym in markets or state == 'OCCUPIED':
            continue
        if sym not in SYMBOLS or row['mode'] != mode or type(row['at']) is not int:
            raise ValueError('Invalid paper record')
        if state not in ('OPENED','MARK','CLOSED'):
            label = state if state in ('WAIT','PAUSED','NO_USABLE_QUOTE','LATE_OR_MISSING_CANDLES',
                                         'SPREAD_VETO','EXCLUDED') else 'UNAVAILABLE'
            markets[sym] = dict(state=label,at=row['at'])
            continue
        side = row['side']
        q = row['mark']
        if (side not in ('BUY','SELL') or row['profile'] != data['profile'] or
                row['pipSize'] != .0001 or row['lots'] != .26 or q['symbol'] != sym or
                not 0 < number(q['bid']) < number(q['ask']) or
                type(q['received']) is not int or not 0 < q['received'] <= stamp):
            raise ValueError('Wrong price source')
        entry, sl, tp = (number(row[k]) for k in ('entry','sl','tp'))
        sign = 1 if side == 'BUY' else -1
        if (entry <= 0 or abs(sign*(entry-sl)-.001)>1e-9 or abs(sign*(tp-entry)-.003)>1e-9):
            raise ValueError('Unexpected levels')
        five = row['five']
        alt = five['status']
        if alt not in ('OPEN','CLOSED','SPREAD_INELIGIBLE'):
            raise ValueError('Unknown stop')
        if alt != 'SPREAD_INELIGIBLE' and abs(sign*(entry-number(five['sl']))-.0005)>1e-9:
            raise ValueError('Unexpected five-pip stop')
        if state == 'CLOSED':
            if alt == 'OPEN':
                raise ValueError('Incomplete comparison')
            price, pips = number(row['exitPrice']), number(row['netPips'])
        else:
            if now-q['received'] > 15000:
                raise ValueError('Old mark')
            price = q['bid'] if sign == 1 else q['ask']
            pips = round(sign*(price-entry)*10000, 4)
        markets[sym] = dict(state='CLOSED' if state=='CLOSED' else 'OPEN',
                            side=side, at=q['received'], entry=entry, price=price,
                            sl=sl, tp=tp, pips=pips, five=alt,
                            fiveSL=None if alt=='SPREAD_INELIGIBLE' else number(five['sl']),
                            fivePips=number(five['netPips']) if alt=='CLOSED' else None)
    if sum(m['state']=='OPEN' for m in markets.values()) != data['open']:
        raise ValueError('Inconsistent snapshot')
    return dict(mode='RAPID_PAPER_1',live=False,updated=stamp,paused=controls['stopped'](),
                markets=markets,comparison=summary)


class BridgeHandler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def reply(self,status,body=b'',mime='text/plain'):
        self.send_response(status)
        self.send_header('Cache-Control','no-store, no-cache, must-revalidate')
        self.send_header('Content-Type',mime)
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Allow','GET')
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        path = self.path.partition('?')[0]
        if path == '/api/brain':
            try:
                data=json.loads((ROOT/'brain_status.json').read_bytes())
                if data.get('mode')!='CHEF_BRAIN_1' or data.get('liveOrders') is not False:raise ValueError()
                with LOCK:
                    stamp=min(SCANS.get(k,{}).get('observed',0) if 'adx14' in SCANS.get(k,{}) else 0 for k in SYMBOLS)
                top='updated captured scored excluded quotes sweepAt sweepScans sweepCloses faults nativeAt forwardAt bidAt traceAt volAt'
                out={k:data[k] for k in top.split()}
                if any(type(v)!=int or v<0 for v in out.values()):raise ValueError()
                out.update(mode='CHEF_BRAIN_1',liveOrders=False,scannerAt=stamp,forwardActive=data['forwardActive'] is True,markets={})
                out.update(killed=controls['stopped'](),scalp=scalp_summary())
                cor=data['correlation']
                out['correlation']=cor if type(cor) in (int,float) and -1<=cor<=1 else None
                for symbol in SYMBOLS:
                    r=data['markets'].get(symbol)
                    if not r:continue
                    cell={k:r[k] for k in 'bar entropy z count quarterKelly posterior prediction trainedOn score baseline pips'.split()}
                    if any(v is not None and type(v) not in (int,float) for v in cell.values()) or r['venue'] not in ('Coinbase','Kraken'):raise ValueError()
                    out['markets'][symbol]=dict(cell,venue=r['venue'])
                body=json.dumps(out,allow_nan=False).encode()
            except Exception:
                return self.reply(503)
            return self.reply(200,body,'application/json')
        if path == '/api/rapid':
            try:
                body=json.dumps(rapid_scorecard(),allow_nan=False).encode()
            except Exception:
                return self.reply(503)
            return self.reply(200,body,'application/json')
        if path == '/api/sweep':
            try:
                body=json.dumps(sweep_scorecard(),allow_nan=False).encode()
            except Exception:
                return self.reply(503)
            return self.reply(200,body,'application/json')
        if path == '/api/status':
            try:
                data = json.dumps(get_status_payload(),allow_nan=False).encode()
            except Exception:
                return self.reply(503)
            return self.reply(200,data,'application/json')
        if path == '/dry-run':
            return self.reply(200,(ROOT/'dry_run.html').read_bytes(),'text/html; charset=utf-8')
        if path in ('/','/index.html'):
            return self.reply(200,(ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
        self.reply(404)
    def do_POST(self):
        self.reply(405)
    do_OPTIONS = do_PUT = do_DELETE = do_PATCH = do_POST

if __name__=='__main__':
    os.umask(0o077)
    if os.getenv("LIVE_TRADING_ENABLED","0")!="0":
        raise SystemExit("Dry-run build requires LIVE_TRADING_ENABLED=0")
    # The dedicated login job runs the sweep role. The ordinary scanner
    # never spawns another writer, reuses sweep decisions or reads its slots.
    import sys
    if sys.argv[1:] in (['--sweep-paper'], ['--sweep-scorecard']):
        import runpy
        sweep = runpy.run_path(str(ROOT / 'chef_sweep_paper.py'))
        if sweep['LIVE_TRADING'] is not False or LIVE_TRADING_ENABLED is not False:
            raise SystemExit('Paper only')
        sweep['run' if sys.argv[1]=='--sweep-paper' else 'scorecard']()
        raise SystemExit(0)
    if any(arg.startswith('--sweep') for arg in sys.argv[1:]):
        raise SystemExit('Use --sweep-paper or --sweep-scorecard')
    with ThreadingHTTPServer(("127.0.0.1",8787),BridgeHandler) as server:
        init(DB)
        threading.Thread(target=autonomous_loop,daemon=True).start()
        server.serve_forever()
