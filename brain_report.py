from pathlib import Path
import os, json

MODEL_PATH = os.path.expanduser("~/chef_bridge/shadow_weights.json")
KILL_PATH = os.path.expanduser("~/chef_bridge/brain_kill_switch.json")
SWEEP_PATH = os.path.expanduser("~/chef_bridge/sweep_paper_journal.jsonl")
SCALP_PATH = os.path.expanduser("~/chef_bridge/scalp_paper_journal.jsonl")
DECISIONS_PATH = os.path.expanduser("~/chef_bridge/brain_decisions.jsonl")
LIVE_PATH = os.path.expanduser("~/chef_bridge/live_trades.jsonl")

def read_jsonl(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out

def summarize_r(title, records):
    closed = [r for r in records if r.get("status") == "CLOSED" and r.get("netR") is not None and not r.get("excluded")]
    opened = [r for r in records if r.get("status") == "OPENED"]
    print(f"=== {title} ===")
    print(f"  Signals Logged: {len(opened)} | Closed Trades: {len(closed)}")
    if not closed:
        print("  -> Waiting for first closed trades to compute R-multiples.\n")
        return
    rs = [float(r["netR"]) for r in closed]
    wins = [x for x in rs if x > 0]
    losses = [x for x in rs if x < 0]
    bes = [x for x in rs if x == 0]
    print(f"  Win / BE / Loss: {len(wins)}W / {len(bes)}BE / {len(losses)}L ({len(wins)/len(rs)*100:.1f}% win rate)")
    print(f"  Net Total R:     {sum(rs):+.2f}R | Avg Expectancy: {sum(rs)/len(rs):+.3f}R/trade\n")

print("\n========================================================")
print("   🧠 CHEF MATHEMATICIAN BRAIN & SHADOW SCORECARD")
print("========================================================\n")

import runpy
killed = runpy.run_path(str(Path(__file__).with_name('chef_controls.py')))['stopped'](KILL_PATH)

model = {}
if os.path.exists(MODEL_PATH):
    try:
        model = json.loads(Path(MODEL_PATH).read_text(encoding="utf-8"))
    except Exception:
        pass

print("=== 1. MATHEMATICIAN BRAIN STATUS ===")
import time
try:
    with open(os.path.expanduser("~/chef_bridge/brain_status.json")) as stream:
        timed = json.load(stream)
    if timed.get("mode") != "CHEF_BRAIN_1" or timed.get("liveOrders") is not False:
        raise ValueError("unexpected data source")
    age = time.time() - timed["updated"]/1000
    freshness = ("STALE" if not 0 <= age <= 30 else "PARTIAL" if timed["faults"] else "ONLINE")
    print(f"  {freshness} · 3-minute paper comparisons including WAITs · after spread, before fees")
    print(f"  {timed['captured']} captured | {timed['scored']} scored | {timed['excluded']} excluded")
    for symbol,row in timed["markets"].items():
        print(f"  {symbol} {row['venue']} · {row['count']} scored · {row['pips']:+.2f} pips")
    print(f"  Matched sweep outcomes: {timed['sweepCloses']} from {timed['sweepScans']} scans")
except (OSError,ValueError,KeyError,TypeError):
    print("  Continuous collector status unavailable")
print("  New Mac paper entries · " + ("PAUSED" if killed else "ENABLED"))
print(f"  Closed-trade samples in last shadow fit: {model.get('sampleCount', 0)}")
if model.get("sampleCount",0)>0:
    print(f"  Smoothed win estimate: {model['bayesWinRate']*100:.1f}%")
if model.get("weights"):
    labels = ["Bias", "ADX", "ATR_Exp", "VolSurge", "Body%", "LowEntropy", "KalmanZ", "Session"]
    w_str = ", ".join(f"{k}={v:+.2f}" for k, v in zip(labels, model["weights"]))
    print(f"  Learned Weights:   {w_str}")
print("")

sweeps = read_jsonl(SWEEP_PATH)
events = [ev for row in sweeps if row.get("mode") == "SWEEP_PAPER_1" for ev in row.get("events", [])]
if events:
    print("=== 2. LIQUIDITY SWEEP JOURNAL (M15) ===")
    for kind in ("SCAN", "OPEN", "CLOSE", "EXCLUDED"):
        print(f"  {kind}: {sum(ev.get('event') == kind for ev in events)} raw events")
else:
    summarize_r("2. LIQUIDITY SWEEP SHADOW JOURNAL (M15)", sweeps)
scalps = [r for r in read_jsonl(SCALP_PATH) if r.get('mode') == 'SCALP_PAPER_2']
summarize_r("3. SCALPER (M1-M5, sampled after spread, before fees)", scalps)
print("  Excluded due to coverage:", sum(r['status']=='EXCLUDED' for r in scalps))

live_recs = read_jsonl(LIVE_PATH)
print("=== 4. LOCAL EXECUTION JOURNAL ===")
print(f"  {len(live_recs)} local records. Broker fills unverified.")
decisions = read_jsonl(DECISIONS_PATH)
print(f"=== 5. LAST 5 BRAIN DECISIONS (Total={len(decisions)}) ===")
if not decisions:
    print("  -> No brain decisions logged yet.")
else:
    for d in decisions[-5:]:
        print(f"  [{d.get('ts', '')[:19]}] {d.get('symbol', '?')} | {d.get('mode')} | RiskMult={d.get('riskMult')}x | {d.get('reason')}")
print("\n========================================================\n")
