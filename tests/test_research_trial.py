"""The Claude shadow trial: same briefing, separate journal, paired comparison."""
from __future__ import annotations

import types

import pytest

from sandbox.research import commands, trial
from sandbox.research.journal import append_entry, read_entries
from tests.test_research_agent import COINS, D, NOW, FakeCaller, pred, reply, snap


class ClaudeLike(FakeCaller):
    """A shadow caller with usage accounting, like ClaudeCaller."""

    provider = "anthropic"

    def usage(self):
        return {"api_calls": 1, "input_tokens": 4500, "output_tokens": 2000, "est_cost_usd": 0.058}

    def reset(self):
        self.resets = getattr(self, "resets", 0) + 1


def args_for(tmp_path, **kw):
    return types.SimpleNamespace(
        coins=list(COINS), queries=[], hours=24, stocks=[],
        journal=str(tmp_path / "j.jsonl"), scorecard=str(tmp_path / "card.json"),
        shadow_provider="anthropic", shadow_model="claude-opus-5-5", shadow_effort="medium",
        shadow_journal=str(tmp_path / "shadow.jsonl"), shadow_scorecard=str(tmp_path / "shadow-card.json"),
        trial_report=str(tmp_path / "trial.json"), **kw)


@pytest.fixture
def quiet_scoring(monkeypatch):
    monkeypatch.setattr(commands, "update_scorecard", lambda entries, path: {"overall": {"n": 0}})
    monkeypatch.setattr(trial, "update_reports", lambda args, log: None)


# --- running the shadow -----------------------------------------------------------------------------

def test_shadow_reads_the_same_briefing_and_writes_only_its_own_journal(tmp_path, quiet_scoring):
    args = args_for(tmp_path)
    main, shadow = FakeCaller(reply([pred()])), ClaudeLike(reply([pred("ETH", "long", 6)]))
    ticks = iter([1_000, 2_000, 3_000])
    entry = commands.run_once(args, collect=lambda **kw: snap(), caller=main, shadow_caller=shadow,
                              clock=lambda: NOW + next(ticks), log=lambda *_: None)
    main_journal, shadow_journal = read_entries(args.journal), read_entries(args.shadow_journal)
    assert [e["predictions"][0]["asset"] for e in main_journal] == ["BTCUSDT"]  # untouched by the shadow
    s = shadow_journal[0]
    assert s["predictions"][0]["asset"] == "ETHUSDT" and s["time"] == entry["time"]
    assert s["trial"] == trial.TRIAL_ID and s["paired_with"] == {"time": entry["time"], "model": "fake-model"}
    assert s["usage"]["est_cost_usd"] == 0.058 and s["written"] == NOW + 3_000
    assert main_journal[0]["written"] == NOW + 2_000  # stamped before the shadow ran: the trader isn't delayed
    # Same market data and headlines; only each analyst's own open predictions could differ.
    assert main.prompts[0][1] == shadow.prompts[0][1] and main.prompts[0][0] == shadow.prompts[0][0]


def test_shadow_sees_its_own_open_predictions_not_the_baselines(tmp_path, quiet_scoring):
    args = args_for(tmp_path)
    append_entry(args.journal, {"time": NOW - D, "predictions": [{**pred(), "asset": "BTCUSDT", "price": 100.0}]})
    append_entry(args.shadow_journal, {"time": NOW - D, "predictions": [
        {**pred("HYPE", "long", 8), "asset": "HYPEUSDT", "price": 50.0}]})
    main, shadow = FakeCaller(reply([])), ClaudeLike(reply([]))
    commands.run_once(args, collect=lambda **kw: snap(), caller=main, shadow_caller=shadow, clock=lambda: NOW,
                      log=lambda *_: None)
    assert "short BTC conviction 7" in main.prompts[0][1] and "HYPE" not in main.prompts[0][1].split("open predictions")[1][:200]
    assert "long HYPE conviction 8" in shadow.prompts[0][1] and "short BTC conviction 7" not in shadow.prompts[0][1]


def test_shadow_is_skipped_when_the_baseline_fails_or_no_key_is_set(tmp_path, quiet_scoring, monkeypatch):
    args = args_for(tmp_path)
    shadow = ClaudeLike(reply([pred()]))
    commands.run_once(args, collect=lambda **kw: snap(), caller=FakeCaller(error=RuntimeError("down")),
                      shadow_caller=shadow, log=lambda *_: None)
    assert shadow.prompts == [] and read_entries(args.shadow_journal) == []  # nothing to pair with: no spend

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    logs = []
    commands.run_once(args, collect=lambda **kw: snap(), caller=FakeCaller(reply([pred()])), log=logs.append)
    assert read_entries(args.shadow_journal) == [] and any("ANTHROPIC_API_KEY" in line for line in logs)

    args.shadow_provider = None  # trial off: no mention at all
    logs.clear()
    commands.run_once(args, collect=lambda **kw: snap(), caller=FakeCaller(reply([pred()])), log=logs.append)
    assert not any("shadow" in line.lower() for line in logs)


def test_a_failing_shadow_is_recorded_and_never_breaks_the_baseline(tmp_path, quiet_scoring):
    args = args_for(tmp_path)
    entry = commands.run_once(args, collect=lambda **kw: snap(), caller=FakeCaller(reply([pred()])),
                              shadow_caller=ClaudeLike(error=RuntimeError("overloaded")), log=lambda *_: None)
    assert "error" not in entry and len(read_entries(args.journal)) == 1
    assert read_entries(args.shadow_journal)[0]["error"] == "RuntimeError: overloaded"

    class Exploding:
        def ask(self, *a):
            raise AssertionError("never reached")

    def broken_analyze(*a, **kw):
        raise KeyError("bug in the shadow path")

    import sandbox.research.trial as t
    original = t.analyze
    t.analyze = broken_analyze
    try:
        ok = commands.run_once(args, collect=lambda **kw: snap(), caller=FakeCaller(reply([pred()])),
                               shadow_caller=Exploding(), log=lambda *_: None)
    finally:
        t.analyze = original
    assert "error" not in ok and len(read_entries(args.journal)) == 2


def test_shadow_caller_is_claude_with_room_to_think(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    caller = trial.shadow_caller(types.SimpleNamespace(shadow_provider="anthropic", shadow_model=None,
                                                       shadow_effort="medium"))
    assert caller.model == "claude-opus-5-5" and caller.effort == "medium"
    assert caller.max_tokens >= 16_000 and caller.cache.directory is None


# --- comparing ------------------------------------------------------------------------------------

def row(time, i, asset, direction, conviction, result=None, status="scored"):
    r = {"id": f"{time}-{i}", "made": time, "asset": asset, "direction": direction, "conviction": conviction,
         "status": status}
    if status == "scored":
        r.update(result=result, hit=result > 0.003)
    return r


T1, T2, T3, T4 = NOW, NOW + 6 * 3_600_000, NOW + 12 * 3_600_000, NOW + 18 * 3_600_000


def trial_fixture():
    main_entries = [{"time": T1, "model": "gpt-oss"}, {"time": T2, "model": "gpt-oss"},
                    {"time": T3, "model": "gpt-oss"}, {"time": T4, "model": "gpt-oss"},
                    {"time": NOW - D, "model": "gpt-oss"}]  # before the trial: ignored
    shadow_entries = [{"time": T1, "model": "claude-opus-5-5", "usage": {"est_cost_usd": 0.05, "input_tokens": 4000,
                                                                        "output_tokens": 1500}},
                      {"time": T2, "model": "claude-opus-5-5", "usage": {"est_cost_usd": 0.07, "input_tokens": 4600,
                                                                        "output_tokens": 2500}},
                      {"time": T3, "model": "claude-opus-5-5", "error": "overloaded"},
                      {"time": T4, "model": "claude-opus-5-5"}]
    main_rows = [row(T1, 0, "BTCUSDT", "short", 7, 0.02),    # same call as Claude
                 row(T1, 1, "ETHUSDT", "long", 5, -0.04),    # disagrees with Claude, wrong
                 row(T2, 0, "BTCUSDT", "long", 6, 0.01),
                 row(T4, 0, "BTCUSDT", "long", 6, status="open"),
                 row(NOW - D, 0, "BTCUSDT", "long", 9, 0.5)]
    shadow_rows = [row(T1, 0, "BTCUSDT", "short", 8, 0.02),
                   row(T1, 1, "ETHUSDT", "short", 6, 0.04),
                   # T2: Claude made no call (stayed in cash)
                   row(T4, 0, "ETHUSDT", "long", 7, 0.03)]
    return main_entries, {"rows": main_rows}, shadow_entries, {"rows": shadow_rows}


def test_compare_pairs_runs_and_grades_both_analysts_on_the_same_runs():
    rep = trial.compare(*trial_fixture(), now_ms=T4 + D)
    assert rep["runs"] == {"shadow_attempts": 4, "shadow_failures": 1, "paired": 3, "finished": 2,
                           "started": T1}
    base, claude = rep["arms"]["baseline"], rep["arms"]["claude"]
    # Before-trial runs and Claude's failed run are excluded; open predictions aren't graded.
    assert base["predictions"] == 4 and base["graded"] == 3
    assert base["hit_rate"] == pytest.approx(2 / 3) and base["avg_result"] == pytest.approx(-0.01 / 3)
    assert claude["predictions"] == 3 and claude["graded"] == 3
    assert claude["hit_rate"] == 1.0 and claude["avg_result"] == pytest.approx(0.03)
    assert base["models"] == {"gpt-oss": 3} and claude["models"] == {"claude-opus-5-5": 3}
    assert claude["by_conviction"]["7-8"] == {"n": 2, "hit_rate": 1.0, "avg_result": pytest.approx(0.025)}


def test_compare_paired_difference_counts_no_call_as_cash_and_skips_unfinished_runs():
    rep = trial.compare(*trial_fixture(), now_ms=T4 + D)
    p = rep["paired"]
    # T1: Claude (0.02 + 0.04) / 2 = 0.03, baseline (0.02 - 0.04) / 2 = -0.01 -> +0.04
    # T2: Claude no call = 0.0, baseline 0.01 -> -0.01.  T4 still has an open prediction: skipped.
    assert p["n"] == 2 and p["mean_diff"] == pytest.approx(0.015)
    lo, hi = p["ci95"]
    assert lo < p["mean_diff"] < hi
    h = rep["head_to_head"]
    assert h == {"both_called": 2, "agreed": 1, "disagreed": 1, "claude_right": 1, "baseline_right": 0, "neither": 0}
    assert rep["cost"] == {"usd": pytest.approx(0.12), "input_tokens": 8600, "output_tokens": 4000,
                           "usd_per_run": pytest.approx(0.03)}


@pytest.mark.parametrize("diffs, verdict", [
    ([0.01] * 10, "in progress"),                              # too few finished runs
    ([0.01 + (0.001 if i % 2 else -0.001) for i in range(130)], "claude ahead"),
    ([-0.01 + (0.001 if i % 2 else -0.001) for i in range(130)], "baseline ahead"),
    ([0.05 if i % 2 else -0.05 for i in range(130)], "no clear difference"),
])
def test_verdict_follows_the_rule_written_down_before_the_trial(diffs, verdict):
    assert trial.verdict(diffs)["verdict"] == verdict


def test_trial_report_command_writes_json_and_prints_a_summary(tmp_path, monkeypatch, capsys):
    args = args_for(tmp_path)
    main_entries, main_card, shadow_entries, shadow_card = trial_fixture()
    for e in main_entries:
        append_entry(args.journal, e)
    for e in shadow_entries:
        append_entry(args.shadow_journal, e)
    cards = {args.scorecard: main_card, args.shadow_scorecard: shadow_card}
    monkeypatch.setattr(trial, "update_scorecard", lambda entries, path: cards[path])
    rep = trial.update_reports(args, log=print)
    assert rep["runs"]["paired"] == 3
    import json
    assert json.loads((tmp_path / "trial.json").read_text())["runs"]["paired"] == 3
    out = capsys.readouterr().out
    assert "trial" in out and "in progress" in out
