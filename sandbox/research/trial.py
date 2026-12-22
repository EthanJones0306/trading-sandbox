"""The Claude shadow trial: does a stronger model make better research calls than the free one?

After every successful run of the normal (baseline) analyst, a second "shadow" analyst, Claude
by default, reads the same market data and headlines and answers the same question. Its answers
go to their own append-only journal. Nothing trades on them: the news traders only ever read the
baseline journal, so the trial cannot change any live result.

Both journals are graded by the same scorekeeper, and `compare` pairs them run by run. Pairing
matters: markets swing far more from week to week than two analysts differ, so the fair test is
"on the same runs, who did better?", not two hit rates from different periods. The rule for
calling a winner is fixed here, before any results exist (see `verdict` and docs/claude-trial.md).
"""
from __future__ import annotations

import json
import math
import os
from collections import Counter
from pathlib import Path
from typing import Callable, Sequence

from sandbox.research.analyst import analyze
from sandbox.research.journal import append_entry, predictions, read_entries
from sandbox.research.score import BUCKETS, ROUND_TRIP_COST, update_scorecard

TRIAL_ID = "claude-shadow-v1"
SHADOW_MAX_TOKENS = 16_000  # thinking counts against max_tokens; 4,000 would cut Claude off mid-thought
MIN_FINISHED_RUNS = 120  # about a month of 6-hourly runs: see docs/claude-trial.md for why
KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY"}


def shadow_caller(args, log: Callable[[str], None] = print):
    """The shadow analyst's LLM caller, or None when the trial is off or has no API key yet."""
    provider = getattr(args, "shadow_provider", None)
    if not provider:
        return None
    from sandbox.llm import PROVIDERS, make_caller

    key_env = KEY_ENV.get(provider) or getattr(PROVIDERS.get(provider), "key_env", None)
    if key_env and not os.environ.get(key_env):
        log(f"  shadow trial: waiting for {key_env} in .env; skipped this run")
        return None
    extra = {} if provider == "anthropic" else {"json_mode": "schema"}
    # Server-side refusal fallback on: a declined request is re-run on another Claude model inside
    # the same call. The entry records which model answered, so the report can flag such runs.
    return make_caller(provider, model=getattr(args, "shadow_model", None), effort=args.shadow_effort,
                       max_tokens=SHADOW_MAX_TOKENS, use_fallbacks=provider == "anthropic", cache_dir=None, **extra)


def run_shadow(args, snap: dict, *, tradable: Sequence[str], baseline: dict, caller=None,
               clock: Callable[[], int], now: int | None = None,
               log: Callable[[str], None] = print) -> dict | None:
    """Ask the shadow analyst about the same snapshot and append its entry to the shadow journal.

    Called only after the baseline entry was written, so the news trader never waits for it.
    Returns the entry, or None when the trial is off, has no key, or the baseline failed.
    """
    if not getattr(args, "shadow_provider", None) or baseline.get("error"):
        return None
    caller = caller or shadow_caller(args, log)
    if caller is None:
        return None
    if hasattr(caller, "reset"):
        caller.reset()
    # Each analyst is reminded of its own open calls, as the baseline is: same data, own history.
    now = snap["time"] if now is None else now
    open_preds = [p for p in predictions(read_entries(args.shadow_journal)) if p["made"] <= now < p["expires"]]
    entry = analyze(snap, caller, tradable=tradable, open_predictions=open_preds)
    entry = {**entry, "trial": TRIAL_ID,
             "paired_with": {"time": baseline["time"], "model": baseline.get("model")}}
    if hasattr(caller, "usage"):
        entry["usage"] = caller.usage()
    entry["written"] = clock()
    append_entry(args.shadow_journal, entry)
    if entry.get("error"):
        log(f"  shadow ({TRIAL_ID}): failed ({entry['error']})")
    else:
        cost = (entry.get("usage") or {}).get("est_cost_usd")
        log(f"  shadow ({entry.get('model')}): {entry['regime']}; {len(entry['predictions'])} prediction(s)"
            + (f", ~${cost:.3f}" if cost is not None else ""))
    return entry


# --- comparing ------------------------------------------------------------------------------------

def _stats(rows: list[dict]) -> dict:
    n = len(rows)
    return {"n": n, "hit_rate": sum(r["hit"] for r in rows) / n if n else None,
            "avg_result": sum(r["result"] for r in rows) / n if n else None}


def _arm(entries: dict[int, dict], rows: list[dict]) -> dict:
    scored = [r for r in rows if r.get("status") == "scored"]
    high = [r for r in scored if r["conviction"] >= 7]
    low = [r for r in scored if r["conviction"] <= 6]
    return {
        "models": dict(Counter(e.get("model") or "unknown" for e in entries.values())),
        "predictions": len(rows),
        "graded": len(scored),
        "hit_rate": _stats(scored)["hit_rate"],
        "avg_result": _stats(scored)["avg_result"],
        "by_conviction": {f"{lo}-{hi}": _stats([r for r in scored if lo <= r["conviction"] <= hi])
                          for lo, hi in BUCKETS},
        # Calibration: do its confident calls (7+) really do better than its hesitant ones?
        "high_minus_low_conviction": (_stats(high)["avg_result"] - _stats(low)["avg_result"]
                                      if high and low else None),
        "no_call_runs": sum(1 for t in entries if not any(r["made"] == t for r in rows)),
    }


def verdict(diffs: Sequence[float], min_runs: int = MIN_FINISHED_RUNS) -> dict:
    """The decision rule, fixed before the trial started.

    `diffs` holds, for each finished paired run, Claude's average result minus the baseline's
    (a run with no call scores 0, as cash). Claude is "ahead" only once at least `min_runs`
    runs have finished AND the 95% confidence interval of the mean difference is above zero.
    """
    n = len(diffs)
    mean = sum(diffs) / n if n else None
    ci = None
    if n >= 2:
        sd = math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1))
        half = 1.96 * sd / math.sqrt(n)
        ci = [mean - half, mean + half]
    if n < min_runs or ci is None:
        word = "in progress"
    elif ci[0] > 0:
        word = "claude ahead"
    elif ci[1] < 0:
        word = "baseline ahead"
    else:
        word = "no clear difference"
    return {"n": n, "mean_diff": mean, "ci95": ci, "min_runs": min_runs, "verdict": word}


def compare(main_entries: list[dict], main_card: dict, shadow_entries: list[dict], shadow_card: dict,
            *, now_ms: int) -> dict:
    """Paired comparison of the two analysts over the runs where both answered."""
    shadow_ok = {e["time"]: e for e in shadow_entries if not e.get("error")}
    main_ok = {e["time"]: e for e in main_entries if not e.get("error")}
    paired = sorted(set(shadow_ok) & set(main_ok))
    pset = set(paired)
    main_rows = [r for r in main_card.get("rows", []) if r["made"] in pset]
    shadow_rows = [r for r in shadow_card.get("rows", []) if r["made"] in pset]

    def by_run(rows):
        out: dict[int, list[dict]] = {t: [] for t in paired}
        for r in rows:
            out[r["made"]].append(r)
        return out

    m_runs, s_runs = by_run(main_rows), by_run(shadow_rows)
    diffs, finished = [], 0
    agreed = disagreed = claude_right = baseline_right = neither = 0
    for t in paired:
        m, s = m_runs[t], s_runs[t]
        if all(r.get("status") == "scored" for r in m + s):
            finished += 1
            mean = lambda rows: sum(r["result"] for r in rows) / len(rows) if rows else 0.0  # noqa: E731
            diffs.append(mean(s) - mean(m))
        s_by_asset = {r["asset"]: r for r in s}
        for r in m:
            other = s_by_asset.get(r["asset"])
            if other is None or r.get("status") != "scored" or other.get("status") != "scored":
                continue
            if r["direction"] == other["direction"]:
                agreed += 1
                continue
            disagreed += 1
            if other["result"] > ROUND_TRIP_COST:
                claude_right += 1
            elif r["result"] > ROUND_TRIP_COST:
                baseline_right += 1
            else:
                neither += 1

    attempts = [e for e in shadow_entries if e["time"] >= paired[0]] if paired else list(shadow_entries)
    usage = [e.get("usage") or {} for e in attempts]
    usd = sum(u.get("est_cost_usd") or 0 for u in usage)
    return {
        "trial": TRIAL_ID,
        "updated": now_ms,
        "runs": {"shadow_attempts": len(attempts), "shadow_failures": sum(1 for e in attempts if e.get("error")),
                 "paired": len(paired), "finished": finished, "started": paired[0] if paired else None},
        "arms": {"baseline": _arm({t: main_ok[t] for t in paired}, main_rows),
                 "claude": _arm({t: shadow_ok[t] for t in paired}, shadow_rows)},
        "paired": verdict(diffs),
        "head_to_head": {"both_called": agreed + disagreed, "agreed": agreed, "disagreed": disagreed,
                         "claude_right": claude_right, "baseline_right": baseline_right, "neither": neither},
        "cost": {"usd": usd, "input_tokens": sum(u.get("input_tokens") or 0 for u in usage),
                 "output_tokens": sum(u.get("output_tokens") or 0 for u in usage),
                 "usd_per_run": usd / len(attempts) if attempts else None},
    }


def summary(rep: dict) -> list[str]:
    """Plain-English lines for the log and the `compare` command."""
    r, p = rep["runs"], rep["paired"]
    pct = lambda x: "n/a" if x is None else f"{x * 100:+.2f}%"  # noqa: E731
    rate = lambda x: "n/a" if x is None else f"{x:.0%}"  # noqa: E731
    lines = [f"trial {rep['trial']}: {r['paired']} paired runs, {r['finished']} finished; "
             f"Claude failed {r['shadow_failures']} of {r['shadow_attempts']}"]
    for name in ("baseline", "claude"):
        a = rep["arms"][name]
        lines.append(f"  {name}: {a['graded']} graded of {a['predictions']}, hit rate {rate(a['hit_rate'])}, "
                     f"average {pct(a['avg_result'])}")
    ci = p["ci95"]
    lines.append(f"  paired difference (Claude minus baseline, per run): {pct(p['mean_diff'])}"
                 + (f", 95% interval {pct(ci[0])} to {pct(ci[1])}" if ci else "")
                 + f"; verdict: {p['verdict']} (needs {p['min_runs']} finished runs)")
    h = rep["head_to_head"]
    lines.append(f"  same asset, same run: agreed {h['agreed']}, disagreed {h['disagreed']} "
                 f"(Claude right {h['claude_right']}, baseline right {h['baseline_right']}, neither {h['neither']})")
    c = rep["cost"]
    lines.append(f"  Claude spend so far: ${c['usd']:.2f}"
                 + (f" (${c['usd_per_run']:.3f} per run)" if c["usd_per_run"] is not None else ""))
    return lines


def update_reports(args, log: Callable[[str], None] = print) -> dict | None:
    """Grade the shadow journal, compare it with the baseline and write the trial report."""
    import time

    shadow_entries = read_entries(args.shadow_journal)
    if not shadow_entries:
        return None
    main_entries = read_entries(args.journal)
    main_card = update_scorecard(main_entries, args.scorecard)
    shadow_card = update_scorecard(shadow_entries, args.shadow_scorecard)
    rep = compare(main_entries, main_card, shadow_entries, shadow_card, now_ms=int(time.time() * 1000))
    path = Path(args.trial_report)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rep, allow_nan=False, indent=1))
    os.replace(tmp, path)
    for line in summary(rep):
        log(line)
    return rep


__all__ = ["TRIAL_ID", "compare", "run_shadow", "shadow_caller", "summary", "update_reports", "verdict"]
