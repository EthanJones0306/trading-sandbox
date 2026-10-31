import json

from sandbox.agents import REGISTRY
from sandbox.cli import main
from sandbox.data import CandleStore, generate_gbm, parse_date


def test_demo_runs_and_writes_json(tmp_path, capsys):
    out = tmp_path / "demo.json"
    assert main(["demo", "--bars", "300", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "benchmark" in printed and "BuyAndHold" in printed
    result = json.loads(out.read_text())
    assert result["n_bars"] == 300 and len(result["agents"]) == len(REGISTRY)


def test_run_reads_from_store(tmp_path, capsys):
    db = tmp_path / "m.db"
    start = parse_date("2024-01-01")
    candles = generate_gbm(["BTCUSDT", "ETHUSDT"], 200, "1h", start_ms=start)
    with CandleStore(db) as store:
        for series in candles.values():
            store.upsert("1h", series)
    code = main([
        "run", "--symbols", "btcusdt", "ETHUSDT", "--start", "2024-01-01", "--end", "2024-01-05",
        "--db", str(db), "--agents", "buy_and_hold", "sma_crossover:fast=5,slow=20",
    ])
    assert code == 0
    printed = capsys.readouterr().out
    assert "96 bars" in printed and "SMACrossover(fast=5,slow=20)" in printed


def test_bad_input_returns_error_code(tmp_path, capsys):
    assert main(["demo", "--bars", "50", "--agents", "nope"]) == 2
    assert "error:" in capsys.readouterr().err
    assert main(["run", "--symbols", "X", "--start", "2024-02-01", "--end", "2024-01-01",
                 "--db", str(tmp_path / "x.db")]) == 2


def test_agents_command_lists_registry(capsys):
    assert main(["agents"]) == 0
    assert "buy_and_hold" in capsys.readouterr().out
