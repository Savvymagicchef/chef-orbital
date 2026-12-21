"""CHEF sweep 1.1. Public USD data only. No account, listener, API keys or order methods."""
import argparse
import fcntl
import json
import math
import os
import time
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
import runpy as _runner
controls = _runner.run_path(str(ROOT / 'chef_controls.py'))
JOURNAL = ROOT / 'sweep_paper_journal.jsonl'
STATUS = ROOT / 'sweep_paper_status.json'
POLL = 15
ENTRY_GRACE = 45000
MAX_GAP = 35000
LIVE_TRADING = False

def now():
    return time.time_ns() // 1000000

def read_public(url):
    if not url.startswith(('https://api.exchange.coinbase.com/products/', 'https://api.kraken.com/0/public/')):
        raise ValueError('unexpected feed')
    req = urllib.request.Request(url, headers={'User-Agent':'CHEF/Shadow1', 'Cache-Control':'no-cache'})
    start = now()
    with urllib.request.urlopen(req,timeout=4) as res:
        data = json.load(res)
        server = int(parsedate_to_datetime(res.headers['Date']).timestamp()*1000)
    end = now()
    if end-start > 6000 or not -3000 <= end-server <= 9000:
        raise ValueError('stale HTTP response')
    return data

SYMBOLS = ("DOGEUSD","XRPUSD","XLMUSD")

KR_MAP = {"DOGEUSD":"XDGUSD","XRPUSD":"XXRPZUSD","XLMUSD":"XXLMZUSD"}

M = 900000

WINDOW = 400

CACHE = {}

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

def quote(symbol,venue):
    if venue=='Coinbase':
        data=read_public('https://api.exchange.coinbase.com/products/'+symbol[:-3]+'-USD/ticker')
        bid,ask=float(data['bid']),float(data['ask'])
    elif venue=='Kraken':
        data=read_public('https://api.kraken.com/0/public/Ticker?pair='+KR_MAP[symbol])
        (book,)=data['result'].values()
        bid,ask=float(book['b'][0]),float(book['a'][0])
    else:
        raise ValueError('unknown venue')
    if not 0 < bid < ask < math.inf:
        raise ValueError('invalid quote')
    return dict(bid=bid,ask=ask,received=now())

def setup(bars,slot):
    # The current, incomplete bar is discarded, including its open and volume.
    if len(bars)!=WINDOW or any(b['ts']!=slot-(WINDOW-1-i)*M for i,b in enumerate(bars)):
        raise ValueError('bad candle window')
    closed=bars[:-1]
    c=closed[-1]
    prev=closed[-11:-1]
    lo=min(b['low'] for b in prev)
    hi=max(b['high'] for b in prev)
    avg=sum(b['volume'] for b in prev)/10
    h,l,o,k=c['high'],c['low'],c['open'],c['close']
    width=h-l
    atr=calc_atr(closed)[-1]
    h1=htf_trend(closed,4*M,slot)
    h4=htf_trend(closed,16*M,slot)
    vol=c['volume']/avg if avg>0 else None
    info=dict(bar=slot,sweepBar=c,priorLow=lo,priorHigh=hi,meanVolume=avg,
              volumeRatio=vol,h1=h1,h4=h4,atr=atr,side=None)
    if width<=0 or not (0<atr<math.inf) or avg<=0:
        return dict(info,reason='UNUSABLE_RANGE_OR_VOLUME')
    eps=math.ulp(h)*4
    low_wick=min(o,k)-l
    high_wick=h-max(o,k)
    inside=lo<k<hi
    buy=l<lo and low_wick+eps>=.5*width and k-l+eps>=.6*width
    sell=h>hi and high_wick+eps>=.5*width and h-k+eps>=.6*width
    info.update(lowerWick=low_wick/width,upperWick=high_wick/width,closeLocation=(k-l)/width)
    if not (l<lo or h>hi): return dict(info,reason='NO_SWEEP')
    if not inside: return dict(info,reason='NO_RECLAIM')
    if vol<1.5: return dict(info,reason='LOW_VOLUME')
    if not (buy or sell): return dict(info,reason='WEAK_REJECTION')
    if ('BULL' if buy else 'BEAR') not in (h1,h4): return dict(info,reason='NO_ALIGNMENT')
    return dict(info,reason='SWEEP_BUY' if buy else 'SWEEP_SELL',side='BUY' if buy else 'SELL')

def enter(symbol,venue,signal,q):
    if not signal['side'] in ('BUY','SELL') or not 0<=q['received']-signal['bar']<=ENTRY_GRACE:
        raise ValueError('invalid entry')
    sign=1 if signal['side']=='BUY' else -1
    price=q['ask'] if sign==1 else q['bid']
    risk=1.5*signal['atr']
    level=lambda r:price+sign*r*risk
    if risk<=0 or min(level(-1),level(6))<=0 or q['ask']-q['bid']>=risk:
        raise ValueError('invalid stop geometry')
    return dict(id=symbol+'-'+str(signal['bar']),venue=venue,side=signal['side'],
                entry=price,entered=q['received'],risk=risk,stop=level(-1),beAt=level(1.5),
                coreAt=level(2.5),target=level(6),locked=False,core=False,bankedR=0.0,mfeR=0.0)

def manage(position,q):
    p=position.copy()
    sign=1 if p['side']=='BUY' else -1
    px=q['bid'] if sign==1 else q['ask']
    p['mfeR']=max(p.get('mfeR',0.0),sign*(px-p['entry'])/p['risk'])
    def closed(reason,price,r):
        return dict(event='CLOSE',reason=reason,exit=price,netR=round(r,10),
                    side=p['side'],entry=p['entry'],entered=p['entered'],venue=p['venue'],
                    risk=p['risk'],stop=p['stop'],bankedR=p['bankedR'],locked=p['locked'],
                    mfeR=round(p['mfeR'],10),closedAt=q['received'])
    passed=lambda level:sign*(px-level)>=0
    events=[]
    if sign*(px-p['stop'])<=0:
        r=p['bankedR']+(.5 if p['core'] else 1)*sign*(px-p['entry'])/p['risk']
        return None,[closed('BE_STOP' if p['locked'] else 'STOP',px,r)]
    if not p['locked'] and passed(p['beAt']):
        p.update(locked=True,stop=p['entry'])
        events.append(dict(event='BREAKEVEN',stop=p['stop']))
    if not p['core'] and passed(p['coreAt']):
        p.update(core=True,bankedR=1.25)
        events.append(dict(event='CORE',exit=p['coreAt'],fraction=.5,bankedR=1.25))
    if passed(p['target']):
        events.append(closed('RUNNER',p['target'],4.25))
        return None,events
    return p,events

def restore(path):
    rows={s:dict(bar=0,position=None,checked=0) for s in SYMBOLS}
    if path.exists():
        with path.open() as f:
            for line in f:
                if not line.endswith('\n'): raise ValueError('journal truncated')
                rec=json.loads(line)
                if rec['mode']!='SWEEP_PAPER_1' or rec['symbol'] not in rows:
                    raise ValueError('journal mismatch')
                rows[rec['symbol']]=rec['state']
    return rows

def store(path,symbol,state,events):
    record=dict(mode='SWEEP_PAPER_1',at=now(),symbol=symbol,events=events,state=state)
    with path.open('a') as f:
        f.write(json.dumps(record,allow_nan=False,separators=(',',':'))+'\n')
        f.flush()
        os.fsync(f.fileno())

def advance(symbol,old):
    state=old.copy()
    events=[]
    p=old['position']
    t=now()
    if t<old['checked'] or t<old['bar']: raise ValueError('clock regression')
    if p:
        if t-old['checked']<=MAX_GAP:
            q=quote(symbol,p['venue'])
            t=q['received']
        if t-old['checked']>MAX_GAP:
            events.append(dict(event='EXCLUDED',id=p['id'],reason='QUOTE_GAP',last=old['checked'],
                               gapMs=t-old['checked'],mfeR=p.get('mfeR'),bankedR=p['bankedR']))
            state.update(position=None,checked=t)
        else:
            after,changes=manage(p,q)
            events.extend(dict(ev,id=p['id'],quote=q) for ev in changes)
            state.update(position=after,checked=t,mark=q)
        # Preserve peak observations even across restarts or candle feed failures.
        if not events and state['position']['mfeR']>p.get('mfeR',0.0):
            events.append(dict(event='PEAK',id=p['id'],quote=q,mfeR=state['position']['mfeR']))
        # Persist any price-driven change independently of candle availability.
        if events:
            state['busyThrough']=t
            if state['bar']<t//M*M:
                try:
                    return scan_slot(symbol,state.copy(),list(events),t)
                except Exception:
                    # The position event takes precedence. Retry candle processing next cycle.
                    pass
            return state,events
    return scan_slot(symbol,state,events,t)

def scan_slot(symbol,state,events,t):
    previous_bar=state['bar']
    slot=t//M*M
    if state['bar']<slot:
        bars,source=fetch_m15_bars(symbol,slot)
        sig=setup(bars,slot)
        decision=sig['reason']
        if sig['side']:
            if state['position'] or state.get('busyThrough',0)>=slot: decision='OCCUPIED'
            elif controls['stopped'](): decision='PAUSED'
            elif now()-slot>ENTRY_GRACE: decision='LATE_OBSERVATION'
            else:
                q=quote(symbol,source)
                if q['received']-slot>ENTRY_GRACE: decision='LATE_OBSERVATION'
                else:
                    try: pos=enter(symbol,source,sig,q)
                    except ValueError: decision='INVALID_LEVELS'
                    else:
                        state.update(position=pos,checked=q['received'],mark=q)
                        events.append(dict(event='OPEN',id=pos['id'],quote=q,position=pos))
                        decision='OPEN'
        if previous_bar and slot-previous_bar>M:
            events.insert(0,dict(event='SCAN_GAP',missed=(slot-previous_bar)//M-1))
        events.insert(0,dict(event='SCAN',venue=source,signal=sig,decision=decision))
        state.update(bar=slot,decision=decision,venue=source)
    return state,events

def commit_scan(path,symbol,row,events):
    with controls['guard']() as paused:
        if paused and any(e['event']=='OPEN' for e in events):
            # Pause may have arrived while waiting for a quote.
            events[:]=[e for e in events if e['event']!='OPEN']
            for e in events:
                if e['event']=='SCAN': e['decision']='PAUSED'
            row.pop('mark',None)
            row.update(decision='PAUSED',position=None)
        store(path,symbol,row,events)

def report(path):
    totals={s:dict(closed=0,wins=0,flat=0,excluded=0,totalR=0.0,signals=0,opened=0) for s in SYMBOLS}
    if path.exists():
        with path.open() as f:
            for line in f:
                rec=json.loads(line)
                d=totals[rec['symbol']]
                for ev in rec['events']:
                    if ev['event']=='SCAN' and ev['signal']['side']: d['signals']+=1
                    if ev['event']=='OPEN': d['opened']+=1
                    if ev['event']=='EXCLUDED': d['excluded']+=1
                    if ev['event']=='CLOSE':
                        d['closed']+=1
                        d['wins']+=int(ev['netR']>0)
                        d['flat']+=int(ev['netR']==0)
                        d['totalR']+=ev['netR']
    for d in totals.values():
        d.update(meanR=d['totalR']/d['closed'] if d['closed'] else None,
                 winRate=d['wins']/d['closed'] if d['closed'] else None)
    return totals

def scorecard():
    totals=report(JOURNAL)
    print('CHEF   |   LIQUIDITY SWEEP   |   PAPER ONLY')
    if STATUS.exists():
        s=json.loads(STATUS.read_text())
        age=(now()-s['updated'])/1000
        print('Last check %.0fs ago%s' % (age,'  STALE' if age>MAX_GAP/1000 or age<0 else ''))
        for sym,err in s['errors'].items():
            print(sym,'feed warning',err)
    print('Market     Signals   Open  Closed  W / L / Flat   Excl.   Win rate    Total R    Mean R')
    all_books={key:sum(d[key] for d in totals.values())
               for key in ('signals','opened','closed','excluded','wins','flat','totalR')}
    for sym,d in list(totals.items())+[('ALL',all_books)]:
        n=d['closed']
        active=d['opened']-n-d['excluded']
        outcomes=f"{d['wins']} / {n-d['wins']-d['flat']} / {d['flat']}"
        rate=f"{d['wins']/n:.1%}" if n else '—'
        mean=f"{d['totalR']/n:+.3f}" if n else '—'
        print(f"{sym:9}{d['signals']:9}{active:7}{n:8}{outcomes:>14}{d['excluded']:8}{rate:>11}{d['totalR']:+11.3f}{mean:>10}")
    print('Closed groups only. Sampled bid/ask spread included. Fees and additional slippage excluded.')

def announce(symbol,events):
    for ev in events:
        kind=ev['event']
        if kind in ('SCAN','PEAK'): continue
        if kind=='OPEN':
            p=ev['position']
            detail=f"{p['side']} entry {p['entry']:.9g} SL {p['stop']:.9g} core {p['coreAt']:.9g} runner {p['target']:.9g}"
        elif kind=='CLOSE':
            detail=f"{ev['reason']} {ev['netR']:+.3f}R  peak {ev['mfeR']:.3f}R"
        elif kind=='BREAKEVEN': detail='1.5R reached, stop moved to entry'
        elif kind=='CORE': detail='half at 2.5R, +1.25R banked'
        else: detail=ev.get('reason',str(ev.get('missed','')))
        print(time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'SHADOW',symbol,kind,ev.get('id',''),detail,flush=True)

def run():
    os.umask(0o077)
    lock=(ROOT/'.sweep.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    states=restore(JOURNAL)
    # A saved heartbeat may only advance the sample time of the identical open group.
    if STATUS.exists():
        status=json.loads(STATUS.read_text())
        for s,row in states.items():
            prior=status['books'][s]
            if row['position'] and prior['position']==row['position'] and prior['checked']>row['checked']:
                row.update(checked=prior['checked'],mark=prior['mark'])
            if prior['bar']>row['bar'] or (prior['position'] and prior['checked']>row['checked']):
                raise ValueError('journal behind heartbeat')
    totals=report(JOURNAL)
    print(time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'CHEF Sweep 1.1 | PAPER ONLY | 15s',flush=True)
    while True:
        start=time.monotonic()
        issues={}
        for s in SYMBOLS:
            try:
                row,events=advance(s,states[s])
            except Exception as err:
                issues[s]=type(err).__name__+' '+str(err)[:90]
                continue
            if events:
                commit_scan(JOURNAL,s,row,events)
                announce(s,events)
                if any(e['event'] not in ('SCAN','PEAK') or (e['event']=='SCAN' and e['signal']['side']) for e in events):
                    totals=report(JOURNAL)
            states[s]=row
        status=dict(mode='SWEEP_PAPER_1',version='1.1',live=False,updated=now(),pollSeconds=POLL,
                    books=states,errors=issues,summary=totals)
        tmp=STATUS.with_suffix('.tmp')
        tmp.write_text(json.dumps(status,allow_nan=False,indent=2)+'\n')
        tmp.replace(STATUS)
        time.sleep(max(.5,POLL-(time.monotonic()-start)))

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--run',action='store_true')
    if parser.parse_args().run: run()
    else: print(json.dumps(report(JOURNAL),indent=2))
