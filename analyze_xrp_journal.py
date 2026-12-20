import sys, json

if len(sys.argv) < 2:
    print("Usage: python3 ~/chef_bridge/analyze_xrp_journal.py /path/to/exported_journal.json")
    sys.exit(1)

raw = open(sys.argv[1], "r", encoding="utf-8").read().strip()
records = []
if raw.startswith("["):
    records = json.loads(raw)
elif raw.startswith("{"):
    obj = json.loads(raw)
    records = obj.get("trades") or obj.get("records") or obj.get("journal") or [obj]
else:
    for line in raw.splitlines():
        if line.strip():
            records.append(json.loads(line))

closed = [t for t in records if str(t.get("status", t.get("event", ""))).upper() in ("CLOSED", "CLOSE", "TP", "SL", "EXIT") or "rMultiple" in t or "pnlPips" in t]

def extract_r(t):
    if "rMultiple" in t and t["rMultiple"] is not None:
        return float(t["rMultiple"])
    entry = float(t.get("entryPrice") or t.get("openPrice") or 0)
    exit_px = float(t.get("exitPrice") or t.get("closePrice") or 0)
    sl = float(t.get("stopPrice") or t.get("sl") or 0)
    side = str(t.get("side") or "BUY").upper()
    risk = abs(entry - sl)
    if risk <= 0 or exit_px <= 0:
        return 0.0
    move = (exit_px - entry) if side == "BUY" else (entry - exit_px)
    return move / risk

def extract_mfe_r(t):
    # Max Favorable Excursion in R (if logged in journal)
    if "mfeR" in t and t["mfeR"] is not None:
        return float(t["mfeR"])
    return max(0.0, extract_r(t))

r_list = [extract_r(t) for t in closed]
mfe_list = [extract_mfe_r(t) for t in closed]

def summarize(name, returns):
    if not returns:
        return f"{name}: No closed trades found."
    n = len(returns)
    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r < 0]
    expectancy = sum(returns) / n
    win_rate = (len(wins) / n) * 100.0
    max_streak, cur_streak = 0, 0
    for r in returns:
        if r < 0:
            cur_streak += 1
            max_streak = max(max_streak, cur_streak)
        else:
            cur_streak = 0
    return (
        f"=== {name} (N={n} closed trades) ===\n"
        f"  Win Rate:            {win_rate:.1f}% ({len(wins)}W / {len(losses)}L)\n"
        f"  Net Total R:         {sum(returns):+.2f}R\n"
        f"  Expectancy / Trade:  {expectancy:+.3f}R\n"
        f"  Max Losing Streak:   {max_streak} consecutive losses\n"
    )

# 1. Original 8R / 6R All-or-Nothing Result
print(summarize("FULL 8R / 6R HOLD (ACTUAL)", r_list))

# 2. Simulated 50% Scale-Out at +2.5R + Breakeven Stop on 50% Runner
hybrid_r = []
for r, mfe in zip(r_list, mfe_list):
    if mfe >= 2.5:
        # 50% banks +2.5R (+1.25R); remaining 50% either hits full target or stops at 0R breakeven
        runner_r = r if r >= 2.5 else 0.0
        hybrid_r.append(0.5 * 2.5 + 0.5 * runner_r)
    else:
        hybrid_r.append(r)

print(summarize("HYBRID 50% @ 2.5R + BE RUNNER (SIMULATED)", hybrid_r))
