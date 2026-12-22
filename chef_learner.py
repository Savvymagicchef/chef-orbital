"""CHEF Brain 1. Continuous market study. No execution callbacks or account credentials."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from statistics import mean,pstdev
from collections import Counter
import json,math,time,os,sqlite3,fcntl,runpy,subprocess,traceback
ROOT=Path(__file__).resolve().parent
M=900000
SYMS=('XRPUSD','DOGEUSD','XLMUSD')
def now():return time.time_ns()//1000000
def enc(x):return json.dumps(x,allow_nan=False,separators=(',',':'))
def atomic(file,obj):
    tmp=file.with_suffix('.part')
    with tmp.open('w') as f:
        f.write(enc(obj));f.flush();os.fsync(f.fileno())
    os.replace(tmp,file)
def db_open(path):
    db=sqlite3.connect(path,timeout=3)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('CREATE TABLE IF NOT EXISTS events(kind TEXT,k TEXT,at INTEGER,data TEXT,PRIMARY KEY(kind,k))')
    return db
def put(db,kind,key,data):
    with db:
        return db.execute('INSERT OR IGNORE INTO events VALUES(?,?,?,?)',(kind,key,now(),enc(data))).rowcount==1
def rows(db,kind):
    return {k:json.loads(d) for k,d in db.execute('SELECT k,data FROM events WHERE kind=? ORDER BY rowid',(kind,))}
def get(db,kind,key):
    r=db.execute('SELECT data FROM events WHERE kind=? AND k=?',(kind,key)).fetchone()
    return json.loads(r[0]) if r else None
def indicators(prices):
    # Innovations standardized on previous returns only. All input bars are closed.
    if len(prices)<61 or any(not math.isfinite(p) or p<=0 for p in prices):raise ValueError('bad closes')
    logs=[math.log(p) for p in prices[-61:]]
    rets=[b-a for a,b in zip(logs,logs[1:])]
    sigma=max(1e-9,pstdev(rets[:-1]))
    freq=Counter(sum(r>sigma*z for z in (-1,-.25,.25,1)) for r in rets[-30:])
    h=-sum(n/30*math.log(n/30) for n in freq.values())/math.log(5)
    x=logs[0];p=sigma**2
    for y in logs[1:]:
        p+=.5*sigma**2
        innovation=y-x
        z=innovation/math.sqrt(p+sigma**2)
        gain=p/(p+sigma**2)
        x+=gain*innovation;p*=1-gain
    return dict(entropy=round(h,4),kalmanZ=round(z,3),trendPrice=round(math.exp(x),8),returns=rets)
def correlation(a,b):
    if len(a)!=len(b) or not a or not pstdev(a) or not pstdev(b):return None
    ma,mb=mean(a),mean(b)
    return round(mean((x-ma)*(y-mb) for x,y in zip(a,b))/(pstdev(a)*pstdev(b)),3)
def snapshot(ev,bars,atr):
    if ev['bar']!=ev['closedAtMs'] or bars[-1]['ts']+M!=ev['bar']:raise ValueError('bar mismatch')
    b=bars[-1];side=ev.get('side')
    if side not in ('BUY','SELL'):
        side='BUY' if b['close']>b['open'] else 'SELL' if b['close']<b['open'] else 'FLAT'
    fields={k:ev[k] for k in ('symbol','bar','source','observed','status','decision','reason','adx14','bodyPct','vol','h1','h4','ema','price')}
    fields.update(indicators([x['close'] for x in bars]))
    fields.update(side=side,directionSource='SCANNER' if ev.get('side') in ('BUY','SELL') else 'CANDLE_BODY',
         confirmedAt=ev['observed'] if ev['status']=='CONFIRMED' else None,
         atrRatio=round(atr[-1]/mean(atr[-20:]),5) if mean(atr[-20:]) else 0,
         atr=atr[-1],captured=now())
    return fields
def vector(a):
    sign=1 if a['side']=='BUY' else -1
    def aligned(v):return sign*({'BULL':1,'BEAR':-1}.get(v,0))
    hour=2*math.pi*((a['bar']//3600000)%24)/24
    v=[1,(a['adx14']-22)/15,a['atrRatio']-1,a['vol']-1.5,a['bodyPct']/50-1,
       a['entropy']-.75,sign*a['kalmanZ']/2,aligned(a['h1']),aligned(a['h4']),math.sin(hour),math.cos(hour),sign]
    if not all(math.isfinite(x) for x in v):raise ValueError('non-finite vector')
    return [min(3,max(-3,x)) for x in v]
def fit(samples):
    # Per symbol and venue. One update per unique timed outcome, in commit order.
    w=[0.0]*12;rs=[];errors=[];prior_errors=[]
    for s in samples:
        y=int(s['pips']>0);rs.append(s['pips'])
        pred=prob(w,s['x'])
        w=[v+.08*((y-pred)*x-.02*v) for v,x in zip(w,s['x'])]
        errors.append((s['pred']-y)**2);prior_errors.append((s['base']-y)**2)
    wins=[r for r in rs if r>0];loss=[-r for r in rs if r<0]
    b=(2+len(wins))/(4+len(rs))
    # Binary payoff approximation for display only. No risk input to the bot.
    k=None
    if len(rs)>=25 and wins and loss:
        p=(2+len(wins))/(4+len(wins)+len(loss))
        k=round(.25*max(0,p-(1-p)*mean(loss)/mean(wins)),5)
    return dict(n=len(rs),weights=w,posterior=b,quarterKelly=k,pips=round(sum(rs),4),
                brier=round(mean(errors),5) if errors else None,baselineBrier=round(mean(prior_errors),5) if errors else None)
def prob(w,x):return 1/(1+math.exp(-max(-20,min(20,sum(v*y for v,y in zip(w,x))))))
def predict(model,a):
    x=vector(a)
    return dict(x=x,pred=round(.65*prob(model['weights'],x)+.35*model['posterior'],6),
                base=model['posterior'],trainedOn=model['n'],at=now())
def valid(q):
    return q and 0<q['bid']<q['ask']<math.inf and type(q['received']) is int
def settle(a,p,q,e):
    # Timed OPEN benchmark, distinct from scanner brackets and Liquid results.
    if not valid(q) or not valid(e) or not a['observed']<=p['at']<=q['received']<a['bar']+M or not 0<=q['received']-a['observed']<=15000 or not 180000<=e['received']-q['received']<=190000:
        raise ValueError('unobserved window')
    if a['side'] not in ('BUY','SELL'):raise ValueError('direction')
    sign=1 if a['side']=='BUY' else -1
    entry=q['ask' if sign==1 else 'bid'];exit=e['bid' if sign==1 else 'ask']
    return dict(symbol=a['symbol'],source=a['source'],decision=a['decision'],exit=e,entry=q,
           pips=round(sign*(exit-entry)*10000,5),directionPips=round(sign*((e['ask']+e['bid'])/2-a['price'])*10000,5),
           entryCost=round(sign*(entry-a['price'])*10000,5),delay=q['received']-a['observed'],**p)
def models(db):
    pool=list(rows(db,'timed').values())
    return {(s,v):fit([r for r in pool if (r['symbol'],r['source'])==(s,v)]) for s in SYMS for v in ('Coinbase','Kraken')}
def step(db,key,a,model,fetch):
    if get(db,'timed',key) or get(db,'exclude',key):return
    def exclude(reason):put(db,'exclude',key,dict(reason=reason))
    if a['side']=='FLAT':return exclude('NO_DIRECTION')
    p=get(db,'prediction',key)
    if not p:
        p=predict(model,a);put(db,'prediction',key,p)
    q=get(db,'entry',key);t=now()
    if not q:
        if t-a['observed']>15000 or t>=a['bar']+M:return exclude('NO_USABLE_ENTRY')
        if t<p['at']:return exclude('CLOCK')
        q=fetch(a['symbol'],a['source'])
        if valid(q) and p['at']<=q['received']<=a['observed']+15000 and q['received']<a['bar']+M:
            put(db,'entry',key,q)
        return
    if t<q['received']+180000:return
    if t>q['received']+190000:return exclude('MISSED_EXIT')
    e=fetch(a['symbol'],a['source'])
    if valid(e) and e['received']<=q['received']+190000:
        result=settle(a,p,q,e)
        if a['observed']-a['bar']>45000:
            # Save the paired record for inspection but keep late starts out of training.
            put(db,'exclude',key,dict(reason='LATE_START',benchmark=result))
        else:
            put(db,'timed',key,result)

# Called only after the scanner commits its own immutable decision.
_saved={}
def capture(ev,bars,atr_fn):
    sym=ev['symbol'];bar=ev['bar']
    if _saved.get(sym)==bar or 'adx14' not in ev:return
    doc=snapshot(ev,bars[:-1],atr_fn(bars[:-1]))
    db=db_open(ROOT/'brain.sqlite3')
    try:
        put(db,'setup',sym+'-'+str(bar),doc)
        _saved[sym]=bar
    finally:db.close()
def public_rows(db,model):
    out={}
    current={}
    for sym in SYMS:
        row=db.execute("select k,data from events where kind='setup' and k like ? order by rowid desc limit 1",(sym+'-%',)).fetchone()
        if not row:continue
        k,doc=row;a=json.loads(doc);current[sym]=a
        bucket=model[sym,a['source']];p=get(db,'prediction',k)
        out[sym]=dict(bar=a['bar'],venue=a['source'],entropy=a['entropy'],z=a['kalmanZ'],
            count=bucket['n'],trainedOn=p['trainedOn'] if p else 0,quarterKelly=bucket['quarterKelly'],posterior=bucket['posterior'] if bucket['n'] else None,
            prediction=p['pred'] if p and p['trainedOn'] else None,
            score=bucket['brier'],baseline=bucket['baselineBrier'],pips=bucket['pips'])
    pairs=[correlation(x['returns'],y['returns']) for i,x in current.items() for j,y in current.items() if i<j and x['bar']==y['bar'] and x['source']==y['source']]
    return out,max((p for p in pairs if p is not None),default=None)
def sweep_sync(db,offset):
    path=ROOT/'sweep_paper_journal.jsonl'
    with path.open('rb') as fp:
        if path.stat().st_size<offset:raise ValueError('sweep truncated')
        fp.seek(offset)
        for line in fp:
            if not line.endswith(b'\n'):break
            r=json.loads(line)
            if r['mode']!='SWEEP_PAPER_1' or r['symbol'] not in SYMS:raise ValueError('foreign record')
            for ev in r['events']:
                name=ev['event']
                if name=='SCAN':key=r['symbol']+'-'+str(ev['signal']['bar'])
                elif name in ('OPEN','CLOSE','EXCLUDED'):key=ev['id']
                else:continue
                put(db,'sweep_'+name,key,dict(symbol=r['symbol'],observed=r['at'],**ev))
            offset+=len(line)
    return offset
def sweep_models(db):
    groups={}
    for k,e in rows(db,'sweep_CLOSE').items():
        op=get(db,'sweep_OPEN',k);scan=get(db,'sweep_SCAN',k)
        if not op or not scan or get(db,'sweep_EXCLUDED',k) or scan['decision']!='OPEN':continue
        if not (e['entered']==op['position']['entered']<e['closedAt'] and e['venue']==scan['venue'] and math.isfinite(e['netR'])):continue
        groups.setdefault(e['symbol']+'-'+e['venue'],[]).append(e['netR'])
    return {k:dict(n=len(v),totalR=round(sum(v),5),posterior=(2+sum(r>0 for r in v))/(4+len(v))) for k,v in groups.items()}
def relay():
    if not all((ROOT/n).is_file() for n in ("brain_link.cjs","brain_pin.json")):return {}
    node='/Applications/ChatGPT.app/Contents/Resources/node'
    return json.loads(subprocess.check_output([node,str(ROOT/'brain_link.cjs')],timeout=9))
def scanner_sync(db):
    from contextlib import closing
    with closing(sqlite3.connect((ROOT/'dry_run.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=1)) as src:
        for sym,bar,side,source,sl,tp,state,end in src.execute('SELECT * FROM attempts'):
            key=sym+'-'+str(bar)
            put(db,'scanner_'+state,key,dict(symbol=sym,bar=bar,side=side,source=source,stop=sl,target=tp,lastBar=end))
def run():
    os.umask(0o077)
    lock=(ROOT/'.brain.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    db=db_open(ROOT/'brain.sqlite3')
    sweep=runpy.run_path(str(ROOT/'chef_sweep_paper.py'))
    if sweep['LIVE_TRADING'] is not False:raise RuntimeError('wrong source')
    offset=0;links={};future=None;due=0;publish=0;last_model=None
    workers=ThreadPoolExecutor(max_workers=4)
    pending={}
    while True:
        try:
            if future and future.done():
                try:
                    packet=future.result()
                    for k in ['native','forward','bid']:
                        if k in packet and packet[k]['at']>links.get(k,{}).get('at',0):
                            links[k]=packet[k]
                    for r in packet.get('records',[]):
                        put(db,'v64_observed',r['symbol']+'-'+str(r['start']),r)
                except Exception:traceback.print_exc()
                future=None
            if not future and time.monotonic()>=due:
                future=workers.submit(relay);due=time.monotonic()+8
            for k,job in list(pending.items()):
                if job.done():
                    del pending[k]
                    try:job.result()
                    except Exception:traceback.print_exc()
            for k,raw in db.execute("""SELECT k,data FROM events AS a WHERE kind='setup'
                AND NOT EXISTS(SELECT 1 FROM events WHERE kind='exclude' AND k=a.k)
                AND NOT EXISTS(SELECT 1 FROM events WHERE kind='timed' AND k=a.k)""").fetchall():
                if k in pending:continue
                entry=get(db,'entry',k)
                if entry and now()<entry['received']+180000:continue
                def job(key,a):
                    local=db_open(ROOT/'brain.sqlite3')
                    try:step(local,key,a,models(local)[a['symbol'],a['source']],sweep['quote'])
                    finally:local.close()
                pending[k]=workers.submit(job,k,json.loads(raw))
            if time.monotonic()>=publish:
                publish=time.monotonic()+4;faults=0
                try:
                    offset=sweep_sync(db,offset)
                    sr=json.loads((ROOT/'sweep_paper_status.json').read_bytes())
                    if sr['live'] is not False:raise ValueError('sweep mode')
                    sweep_at=sr['updated']
                except Exception:traceback.print_exc();sweep_at=0;faults+=1
                try:scanner_sync(db)
                except Exception:traceback.print_exc();faults+=1
                m=models(db);sm=sweep_models(db)
                version=(sum(x['n'] for x in m.values()),sum(x['n'] for x in sm.values()))
                if version!=last_model:
                    atomic(ROOT/'learned_weights.json',dict(updated=now(),timed={s+'-'+v:t for (s,v),t in m.items()},sweep=sm))
                    last_model=version
                markets,corr=public_rows(db,m)
                count=dict(db.execute('select kind,count(*) from events group by kind'))
                summary=dict(mode='CHEF_BRAIN_1',liveOrders=False,updated=now(),markets=markets,correlation=corr,
                     captured=count.get('setup',0),scored=version[0],excluded=count.get('exclude',0),quotes=count.get('entry',0),
                     sweepAt=sweep_at,sweepScans=count.get('sweep_SCAN',0),sweepCloses=version[1],faults=faults,
                     nativeAt=links.get('native',{}).get('at',0),forwardAt=links.get('forward',{}).get('at',0),
                     forwardActive=links.get('forward',{}).get('active',False),bidAt=links.get('bid',{}).get('at',0),
                     traceAt=links.get('native',{}).get('trace',0),volAt=links.get('native',{}).get('vol',0))
                atomic(ROOT/'brain_status.json',summary)
        except Exception:traceback.print_exc();time.sleep(1)
        time.sleep(.35)

# Separate experimental closed-trade model. Never overwrite the timed series.
import os, json, math
from datetime import datetime, timezone

DATASET_PATH = os.path.expanduser("~/chef_bridge/learning_dataset.jsonl")
SWEEP_PATH = os.path.expanduser("~/chef_bridge/sweep_paper_journal.jsonl")
SCALP_PATH = os.path.expanduser("~/chef_bridge/scalp_paper_journal.jsonl")
MODEL_PATH = os.path.expanduser("~/chef_bridge/shadow_weights.json")

MIN_SAMPLES_TO_ACT = 25
KILL_SWITCH_PATH = os.path.expanduser("~/chef_bridge/brain_kill_switch.json")
DECISION_LOG_PATH = os.path.expanduser("~/chef_bridge/brain_decisions.jsonl")

def control():
    return runpy.run_path(str(ROOT/'chef_controls.py'))

def is_brain_killed():
    return control()['stopped'](KILL_SWITCH_PATH)

def set_brain_killed(killed):
    return control()['set_paused'](killed,KILL_SWITCH_PATH)

def log_brain_decision(entry):
    try:
        with open(DECISION_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(entry, ts=datetime.now(timezone.utc).isoformat())) + "\n")
    except Exception:
        pass

AUTO_PROMOTE_RULES = False  # Mike Poarch / Trinity Gillens rule: log & propose, never silently rewrite live rules
LOG_CONTEXT_ONLY = True     # Log entropy/Kalman context first; prove value before blocking valid entries

def _sigmoid(z):
    z = max(-20.0, min(20.0, z))
    return 1.0 / (1.0 + math.exp(-z))

def kalman_surprise(closes, process_var=1e-5, meas_var=1e-4):
    """1D Kalman Filter returning (filtered_price, z_score_surprise)."""
    if not closes or len(closes) < 5:
        return (closes[-1] if closes else 0.0), 0.0
    x = float(closes[0])
    p = 1.0
    residuals = []
    for z in closes[1:]:
        z = float(z)
        # Predict
        p = p + process_var
        err = z - x
        residuals.append(err)
        # Update
        k = p / (p + meas_var)
        x = x + k * err
        p = (1.0 - k) * p
    recent = residuals[-20:]
    std = math.sqrt(sum(r * r for r in recent) / max(1, len(recent)))
    z_surprise = (residuals[-1] / std) if std > 0 else 0.0
    return round(x, 6), round(z_surprise, 3)

def shannon_entropy(closes, bins=5):
    """Normalized Shannon Entropy [0.0 = ordered trend, 1.0 = random chop]."""
    if not closes or len(closes) < 12:
        return 0.5
    rets = [(closes[i] - closes[i - 1]) / closes[i - 1] for i in range(1, len(closes)) if closes[i - 1] > 0]
    if len(rets) < 10:
        return 0.5
    lo, hi = min(rets), max(rets)
    if hi - lo <= 1e-12:
        return 1.0
    width = (hi - lo) / bins
    counts = [0] * bins
    for r in rets[-30:]:
        idx = min(bins - 1, int((r - lo) / width))
        counts[idx] += 1
    total = sum(counts)
    ent = 0.0
    for c in counts:
        if c > 0:
            p = c / total
            ent -= p * math.log(p, 2)
    max_ent = math.log(bins, 2)
    return round(ent / max_ent, 3) if max_ent > 0 else 0.5

def classify_liquidity_path(bars):
    if not bars or len(bars) < 40:
        return "UNKNOWN"
    r_slice = bars[-21:-1]
    c1 = bars[-1]
    r_hi = max(b["high"] for b in r_slice)
    r_lo = min(b["low"] for b in r_slice)
    if c1["high"] > r_hi:
        return "EXT_HIGH:SWEEP_RECLAIM" if c1["close"] < r_hi else "EXT_HIGH:CLOSE_BEYOND"
    if c1["low"] < r_lo:
        return "EXT_LOW:SWEEP_RECLAIM" if c1["close"] > r_lo else "EXT_LOW:CLOSE_BEYOND"
    mid = (r_hi + r_lo) / 2.0
    return "INT_HIGH:INSIDE" if c1["close"] >= mid else "INT_LOW:INSIDE"

def extract_features(snap):
    adx = float(snap.get("adx14", 22.0))
    atr_ratio = float(snap.get("atrRatio", 1.0))
    vol_mult = float(snap.get("volMult", 1.5))
    body_pct = float(snap.get("bodyPct", 55.0))
    entropy = float(snap.get("entropy", 0.65))
    surprise = abs(float(snap.get("kalmanZ") or 0.0))
    hour_utc = int(snap.get("hourUtc") if snap.get("hourUtc") is not None else datetime.now(timezone.utc).hour)
    dow = int(snap.get("dayOfWeek") if snap.get("dayOfWeek") is not None else datetime.now(timezone.utc).weekday())
    is_weekend = 1.0 if dow >= 5 else 0.0
    is_us = 1.0 if 13 <= hour_utc <= 21 else 0.0

    return [
        1.0,
        (adx - 22.0) / 15.0,
        min(2.0, max(-1.0, atr_ratio - 1.0)),
        min(3.0, (vol_mult - 1.5) / 1.5),
        (body_pct - 50.0) / 50.0,
        (0.75 - entropy) * 2.0,               # Lower entropy = higher order
        min(2.5, surprise / 2.0),             # Kalman breakout surprise
        is_us - (0.5 * is_weekend)            # Session liquidity bias
    ]

def load_training_samples():
    samples = []
    seen=set()
    for path, strat in [(SWEEP_PATH, "SWEEP"), (SCALP_PATH, "SCALP"), (DATASET_PATH, "BREAKOUT")]:
        if not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    if rec.get("status") == "CLOSED" and rec.get("netR") is not None and not rec.get("excluded"):
                        rec.setdefault("strategy", strat)
                        net_r = float(rec["netR"])
                        if not math.isfinite(net_r): continue
                        if strat=="SCALP" and (rec.get("mode")!="SCALP_PAPER_2" or not rec.get("id")): continue
                        if rec.get("id"):
                            if rec["id"] in seen: continue
                            seen.add(rec["id"])
                        y = 1.0 if net_r > 0 else 0.0
                        samples.append((extract_features(rec), y, net_r, rec))
                except Exception:
                    pass
    return samples

def train_model():
    samples = load_training_samples()
    n = len(samples)
    weights = [0.0] * 8
    hour_stats = {}
    win_rs, loss_rs = [], []

    for _, y, net_r, snap in samples:
        if net_r > 0:
            win_rs.append(net_r)
        elif net_r < 0:
            loss_rs.append(abs(net_r))
        h = str(snap.get("hourUtc", 0))
        st = hour_stats.setdefault(h, {"count": 0, "sumR": 0.0})
        st["count"] += 1
        st["sumR"] += net_r

    # Bayesian Beta(alpha, beta) posterior with weak prior Beta(2, 2)
    alpha = 2.0 + len(win_rs)
    beta = 2.0 + len(loss_rs)
    bayes_win_rate = alpha / (alpha + beta)
    avg_win_r = (sum(win_rs) / len(win_rs)) if win_rs else 2.5
    avg_loss_r = (sum(loss_rs) / len(loss_rs)) if loss_rs else 1.0
    payoff_ratio = avg_win_r / max(0.25, avg_loss_r)

    if n >= 5:
        lr, l2 = 0.08, 0.05
        for _ in range(250):
            grads = [0.0] * 8
            for x, y, _, _ in samples:
                pred = _sigmoid(sum(w * xi for w, xi in zip(weights, x)))
                err = pred - y
                for j in range(8):
                    grads[j] += err * x[j]
            for j in range(8):
                weights[j] -= lr * ((grads[j] / n) + l2 * weights[j])

    model = {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "sampleCount": n,
        "active": AUTO_PROMOTE_RULES and n >= MIN_SAMPLES_TO_ACT and not is_brain_killed(),
        "bayesWinRate": round(bayes_win_rate, 3),
        "payoffRatio": round(payoff_ratio, 2),
        "weights": [round(w, 5) for w in weights],
        "hourStats": hour_stats
    }
    from tempfile import NamedTemporaryFile
    with NamedTemporaryFile("w", dir=Path(MODEL_PATH).parent, delete=False) as output:
        json.dump(model, output, allow_nan=False)
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, MODEL_PATH)
    return model

def score_setup(snap, open_positions_count=0):
    if is_brain_killed():
        result = dict(mode="KILL_SWITCH_FROZEN", allow=False, riskMult=0.0,
                      winProb=None, reason="New paper entries paused")
        log_brain_decision(dict(result, symbol=snap.get("symbol")))
        return result
    model = None
    if os.path.exists(MODEL_PATH):
        try:
            model = json.loads(Path(MODEL_PATH).read_text(encoding="utf-8"))
        except Exception:
            model = None
    if not model:
        model = train_model()

    n = int(model.get("sampleCount") or 0)
    entropy = float(snap.get("entropy", 0.65))
    kalman_z = float(snap.get("kalmanZ") or 0.0)
    x = extract_features(snap)
    weights = model.get("weights") or [0.0] * 8
    ml_prob = _sigmoid(sum(w * xi for w, xi in zip(weights, x)))

    # Blend ML probability with Bayesian posterior
    bayes_p = float(model.get("bayesWinRate") or 0.5)
    blended_p = (0.65 * ml_prob + 0.35 * bayes_p) if n >= MIN_SAMPLES_TO_ACT else 0.50

    # Immediate Information-Theory Chop Gate (always active)
    if entropy > 0.90 and not LOG_CONTEXT_ONLY:
        return {
            "mode": "ENTROPY_VETO",
            "samples": n,
            "winProb": round(blended_p, 3),
            "entropy": entropy,
            "kalmanZ": kalman_z,
            "riskMult": 0.0,
            "allow": False,
            "reason": f"High Shannon Entropy ({entropy:.2f} > 0.90 random noise)"
        }

    # Fractional Kelly Criterion: f* = p - (1 - p)/b
    b = float(model.get("payoffRatio") or 2.5)
    full_kelly = blended_p - ((1.0 - blended_p) / max(0.5, b))
    quarter_kelly_mult = max(0.50, min(1.35, 1.0 + full_kelly))

    # Correlation crowd penalty if multiple correlated crypto positions are already open
    if open_positions_count >= 2:
        quarter_kelly_mult = round(quarter_kelly_mult * 0.75, 2)

    if n < MIN_SAMPLES_TO_ACT or not AUTO_PROMOTE_RULES:
        return {
            "mode": "BRAIN_OBSERVING",
            "samples": n,
            "winProb": round(blended_p, 3),
            "entropy": entropy,
            "kalmanZ": kalman_z,
            "riskMult": 1.0,
            "allow": True,
            "reason": f"Observing ({n}/{MIN_SAMPLES_TO_ACT}) | Entropy={entropy:.2f} | KalmanZ={kalman_z:+.2f}"
        }

    if blended_p < 0.28:
        return {
            "mode": "BAYESIAN_VETO",
            "samples": n,
            "winProb": round(blended_p, 3),
            "entropy": entropy,
            "kalmanZ": kalman_z,
            "riskMult": 0.0,
            "allow": False,
            "reason": f"Low Bayesian edge (prob={blended_p*100:.0f}%, Kelly={full_kelly:+.2f})"
        }

    out_res = {
        "mode": "MATHEMATICIAN_ACTIVE",
        "samples": n,
        "winProb": round(blended_p, 3),
        "entropy": entropy,
        "kalmanZ": kalman_z,
        "riskMult": round(quarter_kelly_mult, 2),
        "allow": True,
        "reason": f"Prob={blended_p*100:.0f}% | KellyMult={quarter_kelly_mult:.2f}x | Entropy={entropy:.2f}"
    }
    log_brain_decision(dict(out_res, symbol=snap.get("symbol")))
    return out_res


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--train-shadow"]:
        print(json.dumps(train_model(), indent=2))
    elif not sys.argv[1:]:
        run()
    else:
        raise SystemExit("Use --train-shadow for a one-off closed-trade fit")
