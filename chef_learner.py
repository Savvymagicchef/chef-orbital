import os, json, math
from datetime import datetime, timezone

DATASET_PATH = os.path.expanduser("~/chef_bridge/learning_dataset.jsonl")
SWEEP_PATH = os.path.expanduser("~/chef_bridge/sweep_paper_journal.jsonl")
SCALP_PATH = os.path.expanduser("~/chef_bridge/scalp_paper_journal.jsonl")
MODEL_PATH = os.path.expanduser("~/chef_bridge/learned_weights.json")

MIN_SAMPLES_TO_ACT = 25
KILL_SWITCH_PATH = os.path.expanduser("~/chef_bridge/brain_kill_switch.json")
DECISION_LOG_PATH = os.path.expanduser("~/chef_bridge/brain_decisions.jsonl")

def is_brain_killed():
    if os.path.exists(KILL_SWITCH_PATH):
        try:
            return bool(json.load(open(KILL_SWITCH_PATH, "r", encoding="utf-8")).get("killed", False))
        except Exception:
            pass
    return False

def set_brain_killed(killed):
    state = {"killed": bool(killed), "updatedAt": datetime.now(timezone.utc).isoformat()}
    with open(KILL_SWITCH_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    return state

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

def extract_features(snap):
    adx = float(snap.get("adx14") or 22.0)
    atr_ratio = float(snap.get("atrRatio") or 1.0)
    vol_mult = float(snap.get("volMult") or 1.5)
    body_pct = float(snap.get("bodyPct") or 55.0)
    entropy = float(snap.get("entropy") or 0.65)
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
    for path, strat in [(SWEEP_PATH, "SWEEP"), (SCALP_PATH, "SCALP"), (DATASET_PATH, "BREAKOUT")]:
        if not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    if rec.get("status") == "CLOSED" and rec.get("netR") is not None:
                        rec.setdefault("strategy", strat)
                        net_r = float(rec["netR"])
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
        "active": n >= MIN_SAMPLES_TO_ACT,
        "bayesWinRate": round(bayes_win_rate, 3),
        "payoffRatio": round(payoff_ratio, 2),
        "weights": [round(w, 5) for w in weights],
        "hourStats": hour_stats
    }
    try:
        with open(MODEL_PATH, "w", encoding="utf-8") as mf:
            json.dump(model, mf, indent=2)
    except Exception:
        pass
    return model

def score_setup(snap, open_positions_count=0):
    model = None
    if os.path.exists(MODEL_PATH):
        try:
            model = json.load(open(MODEL_PATH, "r", encoding="utf-8"))
        except Exception:
            model = None
    if not model:
        model = train_model()

    if is_brain_killed():
        res = {"mode": "KILL_SWITCH_FROZEN", "samples": int(model.get("sampleCount") or 0), "winProb": 0.5, "entropy": float(snap.get("entropy") or 0.65), "kalmanZ": float(snap.get("kalmanZ") or 0.0), "riskMult": 1.0, "allow": True, "reason": "Kill switch active — running pure 1.0x baseline rules"}
        log_brain_decision(dict(res, symbol=snap.get("symbol")))
        return res

    n = int(model.get("sampleCount") or 0)
    entropy = float(snap.get("entropy") or 0.65)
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
            "riskMult": 1.0 if open_positions_count < 2 else 0.75,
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
    print(json.dumps(train_model(), indent=2))
