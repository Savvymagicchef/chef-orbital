# CHEF Mac paper tools

The scanner, M15 sweep book and M1/M5 scalp book simulate independently. The same symbol can appear in different books. No book submits orders. The local entry switch has no authority over a broker or another service.

## Run on macOS

Keep the Python files together in a writable directory. From that folder, run the following commands in separate terminals after testing with `python3 -B -m unittest`. Each worker needs just one instance. Start with the switch paused.

```sh
python3 -IB chef_controls.py pause
python3 -IBu chef_autonomous_bot.py
python3 -IBu chef_autonomous_bot.py --sweep-paper
python3 -IBu chef_learner.py
python3 -IBu chef_scalper.py --paper
```

Use `python3 -IB chef_controls.py resume` to enable new simulated positions and `python3 -IB chef_controls.py status` to inspect the switch. Missing, invalid or unreadable switch state pauses new entries. Pause keeps existing simulations under observation. Previously recorded decisions stay recorded. Context collection including WAIT probes continues. No web request changes the switch.

The dashboard at http://127.0.0.1:8787/#brain reads a limited summary. Links from the public static copy point to the hosted dashboard. The private signed relay adapter is optional and deliberately omitted. The local logs and model files belong on the Mac only.

## Reading the results

* The continuous learner retains its per-symbol, per-venue three-minute comparisons and the separate M15 sweep totals in learned_weights.json. It starts as the default learner command. The experimental closed-trade fit writes shadow_weights.json. No learned score promotes itself into sizing or entry rules.
* The scalp worker uses public Coinbase USD data. It retains the original UTC hours 12 through 22 inclusive, twelve prior M1 bars, 1.8× volume, rejection wick, strong close, completed M5 EMA alignment and 2R target with a four-spread minimum. It requires a close strictly inside the prior range. Decisions use a 30-second window and a book snapshot at most five seconds old. Missing candles and unusable prices cannot open a position.
* BUY uses ask in and bid out. SELL uses bid in and ask out. The stop sits one spread beyond the wick. Favorable target fills are capped at 2R and adverse stop overshoot is included. Scores are sampled after spread, before fees. Three-second polling can miss crossings. Gaps above 15 seconds or regressing quotes are excluded. Results do not establish broker fills.
* Review scalp_paper_journal.jsonl and run `python3 -IB brain_report.py` locally. The scalp worker restores prior decisions and positions, records exclusions separately and refreshes the experimental fit at startup and after closes. Keep incomplete journals intact for recovery.
