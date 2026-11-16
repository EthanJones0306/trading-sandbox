"""The independent audit agrees with the engine, and catches a result that has been tampered with."""
import copy
import json

from sandbox.agents import make_agent
from sandbox.audit import audit, curve_metrics
from sandbox.data import generate_gbm
from sandbox.replay import run_backtest
from sandbox.types import CostModel


def run():
    candles = generate_gbm(["AAA", "BBB", "CCC"], 500, "1d", seed=7, annual_vol=0.5)
    agents = [make_agent(k) for k in ("buy_and_hold", "dual_momentum", "sma_trend", "risk_parity", "levered_trend")]
    result = run_backtest(candles, agents, bars_per_year=365, cost=CostModel(fee_bps=10, slippage_bps=5),
                          start_index=120, benchmark="AAA")
    return json.loads(json.dumps(result.to_dict())), candles


def test_engine_results_pass_the_audit():
    result, candles = run()
    report = audit(result, candles)
    assert report["ok"], report
    replayed = [a["name"] for a in report["agents"] if a["ledger"]]
    assert len(replayed) == 4  # the leveraged agent's ledger is not replayed
    assert report["worst"]["equity_vs_ledger_usd"] < 1e-6 and report["worst"]["fill_price"] < 1e-12
    assert report["benchmark"]["symbol"] == "AAA"


def test_audit_catches_tampering():
    result, candles = run()
    cheaper = copy.deepcopy(result)
    fill = next(f for a in cheaper["agents"] for f in a["fills"] if f["kind"] == "spot_buy")
    fill["price"] *= 0.99  # a fill better than the market gave
    assert "fill_price" in audit(cheaper, candles)["failed"]
    richer = copy.deepcopy(result)
    richer["agents"][0]["equity_curve"][-1][1] *= 1.05  # equity the trades don't explain
    failed = audit(richer, candles)["failed"]
    assert "equity_vs_ledger_usd" in failed and "total_return" in failed


def test_curve_metrics_by_hand():
    day = 86_400_000
    m = curve_metrics([(0, 100.0), (day, 110.0), (2 * day, 99.0), (int(365.25 * day), 121.0)])
    assert abs(m["total_return"] - 0.21) < 1e-12 and abs(m["cagr"] - 0.21) < 1e-9
    assert abs(m["max_drawdown"] - 0.1) < 1e-12
