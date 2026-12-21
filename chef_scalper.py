"""Continuous M1/M5 paper sweeps. Coinbase public data only. No order interface."""
import fcntl
import json
import math
import os
import runpy
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JOURNAL = ROOT / 'scalp_paper_journal.jsonl'
STATUS = ROOT / 'scalp_paper_status.json'
LIVE_TRADING = False
MODE = 'SCALP_PAPER_2'
MINUTE = 60000
GRACE = 30000
MAX_GAP = 15000
POLL = 3
feed = runpy.run_path(str(ROOT / 'chef_sweep_paper.py'))
brain = runpy.run_path(str(ROOT / 'chef_learner.py'))
scanner = runpy.run_path(str(ROOT / 'chef_autonomous_bot.py'))
controls = feed['controls']
now = feed['now']
SYMBOLS = feed['SYMBOLS']


def market(symbol, path):
    if symbol not in SYMBOLS:
        raise ValueError('symbol')
    return feed['read_public']('https://api.exchange.coinbase.com/products/' + symbol[:-3] + '-USD/' + path)


def candles(symbol, slot):
    history = {}
    end = slot // 1000
    for row in market(symbol, f'candles?granularity=60&start={end-299*60}&end={end}'):
        ts = int(row[0]) * 1000
        if ts >= slot:
            continue
        low, high, op, close, volume = map(float, row[1:6])
        if (ts % MINUTE or ts in history or not (0 < low <= op <= high < math.inf
                and low <= close <= high and 0 <= volume < math.inf)):
            raise ValueError('invalid candle')
        history[ts] = dict(ts=ts, low=low, high=high, open=op, close=close, volume=volume)
    # Only contiguous bars going backwards from the immediately preceding minute.
    bars = []
    t = slot - MINUTE
    while t in history:
        bars.append(history[t])
        t -= MINUTE
    if len(bars) < 105 + (slot // MINUTE) % 5:
        raise ValueError('incomplete candle window')
    return bars[::-1]


def quote(symbol):
    book = market(symbol, 'book?level=1')
    if book.get('auction_mode') is not False:
        raise ValueError('auction or unknown state')
    if not book['time'].endswith('Z'):
        raise ValueError('book time')
    # Python 3.9 needs exactly six digits for a fraction.
    whole, _, frac = book['time'][:-1].partition('.')
    if frac and not frac.isdigit():
        raise ValueError('book time')
    stamp = datetime.fromisoformat(whole+'.'+(frac+'000000')[:6]+'+00:00')
    exchange = int(stamp.timestamp()*1000)
    bid, ask = float(book['bids'][0][0]), float(book['asks'][0][0])
    t = now()
    if not (0 < bid < ask < math.inf and 0 <= t - exchange <= 5000):
        raise ValueError('stale or invalid book')
    return dict(bid=bid, ask=ask, received=t, exchange=exchange, sequence=int(book['sequence']))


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


def setup(symbol, bars, slot):
    t5 = m5_trend(bars)
    c = bars[-1]
    prior = bars[-13:-1]
    lo, hi = min(b['low'] for b in prior), max(b['high'] for b in prior)
    avg = sum(b['volume'] for b in prior)/12
    h, l, k, o = c['high'], c['low'], c['close'], c['open']
    width = h - l
    if width <= 0 or avg <= 0 or not lo < k < hi or c['volume'] < 1.8*avg:
        return None
    eps = 4 * math.ulp(h)
    if t5 == 'BULL' and l < lo and min(o,k)-l+eps >= .5*width and k-l+eps >= .6*width:
        side, wick = 'BUY', l
    elif t5 == 'BEAR' and h > hi and h-max(o,k)+eps >= .5*width and h-k+eps >= .6*width:
        side, wick = 'SELL', h
    else:
        return None
    ind = brain['indicators']([b['close'] for b in bars])
    atr = feed['calc_atr'](bars)
    dt = time.gmtime(slot/1000)
    return dict(side=side, wick=wick, strategy='SCALP', m5=t5, volMult=c['volume']/avg,
                bodyPct=100*abs(o-k)/width, adx14=scanner['calc_adx'](bars),
                atrRatio=atr[-1]*20/sum(atr[-20:]), entropy=ind['entropy'], kalmanZ=ind['kalmanZ'],
                hourUtc=dt.tm_hour, dayOfWeek=dt.tm_wday)


def enter(signal, q, slot):
    if not slot <= q['exchange'] <= q['received'] <= slot + GRACE:
        return dict(status='NO_USABLE_QUOTE')
    buy = signal['side'] == 'BUY'
    sign = 1 if buy else -1
    entry = q['ask'] if buy else q['bid']
    spread = q['ask'] - q['bid']
    stop = signal['wick'] - sign*spread
    risk = sign*(entry-stop)
    target = entry + sign*2*risk
    if min(stop,target) <= 0 or risk <= spread:
        return dict(status='INVALID_LEVELS')
    if 2*risk + 4*math.ulp(entry) < 4*spread:
        return dict(status='SPREAD_VETO')
    return dict(status='OPENED', entry=entry, sl=stop, tp=target, riskDist=risk,
                spread=spread, entryQuote=q, mark=q, mfeR=0.0)


def manage(p, q):
    prev = p['mark']
    if (not 0 < q['received'] - prev['received'] <= MAX_GAP or
            q['exchange'] < prev['exchange'] or q['sequence'] < prev['sequence']):
        return dict(p, status='EXCLUDED', reason='QUOTE_COVERAGE')
    buy = p['side'] == 'BUY'
    px = q['bid'] if buy else q['ask']
    sign = 1 if buy else -1
    r = sign*(px-p['entry'])/p['riskDist']
    row = dict(p, status='MARK', mark=q, mfeR=max(p['mfeR'],r))
    if sign*(px-p['tp']) >= 0:
        row.update(status='CLOSED', exitReason='TP', exitPrice=p['tp'], netR=2.0)
    elif sign*(px-p['sl']) <= 0:
        row.update(status='CLOSED', exitReason='SL', exitPrice=px, netR=r)
    return row


class Journal:
    def __init__(self, path):
        self.path = path
        self.open = {}
        self.slot = {}
        self.totals = dict(scans=0, closed=0, excluded=0)
        if path.exists():
            with path.open() as f:
                for line in f:
                    if not line.endswith('\n'):
                        raise ValueError('incomplete journal')
                    self.apply(json.loads(line))

    def apply(self, row):
        symbol, state = row['symbol'], row['status']
        if row['mode'] != MODE or symbol not in SYMBOLS or row['id'] != f"{symbol}-{row['slot']}":
            raise ValueError('journal mismatch')
        if state in ('CLOSED','EXCLUDED','MARK'):
            if self.open[symbol]['id'] != row['id']:
                raise ValueError('orphan event')
            if state == 'MARK':
                self.open[symbol] = row
            else:
                del self.open[symbol]
                self.totals[state.lower()] += 1
        else:
            if row['slot'] <= self.slot.get(symbol,0) or (state=='OPENED' and symbol in self.open):
                raise ValueError('duplicate decision')
            self.slot[symbol] = row['slot']
            self.totals['scans'] += 1
            if state == 'OPENED':
                self.open[symbol] = row

    def save(self, row):
        # Single writer. Journal errors stop the worker before another decision.
        row = dict(row, at=now())
        with self.path.open('a') as f:
            f.write(json.dumps(row,allow_nan=False,separators=(',',':'))+'\n')
            f.flush()
            os.fsync(f.fileno())
        self.apply(row)


FEED_ERRORS = (OSError, ValueError, TypeError, IndexError, KeyError, OverflowError, TimeoutError)


def observe(book, symbol):
    t = now()
    slot = t // MINUTE * MINUTE
    if symbol in book.open:
        p = book.open[symbol]
        if not 0 <= t-p['mark']['received'] <= MAX_GAP:
            change = dict(p, status='EXCLUDED', reason='QUOTE_GAP')
        else:
            try:
                change = manage(p, quote(symbol))
            except FEED_ERRORS:
                return False
        book.save(change)
        if slot <= book.slot[symbol]:
            return True
        decision = 'OCCUPIED'
    elif slot <= book.slot.get(symbol,0):
        return True
    elif not 12 <= time.gmtime(slot/1000).tm_hour <= 22:
        decision = 'OFF_HOURS'
    elif controls['stopped']():
        decision = 'PAUSED'
    elif t-slot > GRACE:
        decision = 'LATE_OR_MISSING_CANDLES'
    else:
        try:
            sig = setup(symbol,candles(symbol,slot),slot)
        except FEED_ERRORS:
            return False
        if sig:
            row = dict(sig, symbol=symbol, slot=slot, mode=MODE, id=f'{symbol}-{slot}')
            try:
                row.update(enter(sig,quote(symbol),slot))
            except FEED_ERRORS:
                row.update(status='NO_USABLE_QUOTE')
            score = brain['score_setup'](row)
            row.update(score=score)
            with controls['guard']() as paused:
                if row['status']=='OPENED' and now() - row['mark']['exchange'] > 5000:
                    row = dict(sig,symbol=symbol,slot=slot,mode=MODE,id=row['id'],status='NO_USABLE_QUOTE')
                if paused or not score['allow']:
                    row = dict(sig,symbol=symbol,slot=slot,mode=MODE,id=row['id'],status='PAUSED')
                book.save(row)
            brain['log_brain_decision'](dict(score, symbol=symbol, decision=row['status'], id=row['id']))
            return True
        decision = 'WAIT'
    book.save(dict(mode=MODE, symbol=symbol, id=f'{symbol}-{slot}', slot=slot, status=decision))
    return True


def run():
    os.umask(0o077)
    if LIVE_TRADING or feed['LIVE_TRADING'] or scanner['LIVE_TRADING_ENABLED']:
        raise SystemExit('paper only')
    lock = (ROOT/'.scalp.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    book = Journal(JOURNAL)
    trained = None
    while True:
        start = time.monotonic()
        faults = 0
        for symbol in sorted(SYMBOLS,key=lambda s:s not in book.open):
            if not observe(book,symbol):
                faults += 1
        if trained != book.totals['closed']:
            samples = brain['train_model']()['sampleCount']
            trained = book.totals['closed']
        brain['atomic'](STATUS,dict(book.totals,mode=MODE,live=False,updated=now(),
                                    faults=faults,open=len(book.open),samples=samples))
        time.sleep(max(.25,POLL-(time.monotonic()-start)))


if __name__ == '__main__':
    if sys.argv[1:] != ['--paper']:
        raise SystemExit('Use --paper')
    run()
