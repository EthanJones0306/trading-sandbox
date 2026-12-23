"""Dashboard server: API routes, downsampling, path safety, static files."""
import gzip
import json
import threading
import urllib.error
import urllib.request

import pytest

from sandbox.cli import main
from sandbox.server import ResultsStore, agent_kind, downsample, make_server


@pytest.fixture(scope="module")
def results_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("results")
    assert main(["demo", "--bars", "2500", "--agents", "buy_and_hold", "sma_crossover", "swarm",
                 "--swarm-specialists", "dual_momentum", "macd_trend", "--out", str(d / "demo-run.json")]) == 0
    (d / "not-results.json").write_text('{"hello": 1}')
    (d / "broken.json").write_text("{nope")
    old = json.loads((d / "demo-run.json").read_text())
    del old["benchmark_curve"], old["run"]  # a file from before these fields existed
    (d / "old-run.json").write_text(json.dumps(old))
    return d


@pytest.fixture(scope="module")
def server(results_dir, tmp_path_factory):
    dist = tmp_path_factory.mktemp("dist")
    (dist / "index.html").write_text("<html>app</html>")
    (dist / "assets").mkdir()
    (dist / "assets" / "app.js").write_text("console.log(1)")
    srv = make_server(results_dir, "127.0.0.1", 0, dist_dir=dist)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def get(url, gzip_ok=False):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"} if gzip_ok else {})
    try:
        with urllib.request.urlopen(req) as r:
            body = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return r.status, r.headers.get("Content-Type"), body
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read()


def test_list_runs_skips_non_results(server):
    status, ctype, body = get(f"{server}/api/runs")
    runs = json.loads(body)
    assert status == 200 and ctype == "application/json"
    assert sorted(r["id"] for r in runs) == ["demo-run", "old-run"]
    demo = next(r for r in runs if r["id"] == "demo-run")
    assert demo["n_agents"] == 3 and demo["run"]["command"] == "demo" and demo["best"]["name"]


def test_run_summary_has_downsampled_curves(server, results_dir):
    full = json.loads((results_dir / "demo-run.json").read_text())
    status, _, body = get(f"{server}/api/runs/demo-run", gzip_ok=True)
    run = json.loads(body)
    assert status == 200 and len(run["agents"]) == 3
    for summary, original in zip(run["agents"], full["agents"]):
        curve = summary["equity_curve"]
        assert len(curve) <= 1502 and curve[0] == original["equity_curve"][0] and curve[-1] == original["equity_curve"][-1]
        values = [v for _, v in original["equity_curve"]]
        assert min(v for _, v in curve) == min(values) and max(v for _, v in curve) == max(values)
        assert summary["n_fills"] == len(original["fills"])
    kinds = {a["name"]: a["kind"] for a in run["agents"]}
    assert kinds["Swarm(equal)"] == "swarm" and kinds["BuyAndHold"] == "strategy"
    assert run["benchmark_curve"] and run["benchmark"]["total_return"] == full["benchmark"]["total_return"]


def test_old_results_without_new_fields(server):
    run = json.loads(get(f"{server}/api/runs/old-run")[2])
    assert run["benchmark_curve"] is None and run["run"] is None and len(run["agents"]) == 3


def test_agent_detail_pages_fills(server, results_dir):
    full = json.loads((results_dir / "demo-run.json").read_text())
    i = next(k for k, a in enumerate(full["agents"]) if a["name"] == "SMACrossover")
    total = len(full["agents"][i]["fills"])
    assert total > 10
    page = json.loads(get(f"{server}/api/runs/demo-run/agents/{i}?offset=5&limit=7")[2])
    assert page["fills_total"] == total and page["fills"] == full["agents"][i]["fills"][5:12]
    assert page["name"] == "SMACrossover" and page["errors"] == []


@pytest.mark.parametrize("path, status", [
    ("/api/runs/nope", 404), ("/api/runs/..%2Fsecret", 404), ("/api/runs/%2e%2e", 404),
    ("/api/runs/broken", 400), ("/api/runs/not-results", 400), ("/api/runs/demo-run/agents/99", 404),
    ("/api/runs/demo-run/agents/x", 400), ("/api/runs/demo-run/agents/0?limit=5000", 400),
    ("/api/runs/demo-run/agents/0?offset=-1", 400), ("/api/unknown", 404),
])
def test_errors_are_json(server, path, status):
    code, ctype, body = get(server + path)
    assert code == status and ctype == "application/json" and "error" in json.loads(body)


def test_static_files_and_spa_fallback(server):
    assert get(f"{server}/assets/app.js")[2] == b"console.log(1)"
    assert get(f"{server}/runs/demo-run")[2] == b"<html>app</html>"  # client-side route
    assert get(f"{server}/../../etc/passwd")[2] == b"<html>app</html>"  # never escapes dist


def test_missing_dashboard_build_explains_what_to_do(results_dir, tmp_path):
    srv = make_server(results_dir, "127.0.0.1", 0, dist_dir=tmp_path / "missing")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        body = get(f"http://127.0.0.1:{srv.server_address[1]}/")[2]
        assert b"npm run build" in body
    finally:
        srv.shutdown()
        srv.server_close()


def test_downsample_keeps_extremes_and_ends():
    curve = [[t, (t * 37) % 101] for t in range(10_000)]
    small = downsample(curve, 500)
    assert len(small) <= 502 and small[0] == curve[0] and small[-1] == curve[-1]
    assert min(v for _, v in small) == 0 and max(v for _, v in small) == 100
    assert all(a[0] < b[0] for a, b in zip(small, small[1:]))
    assert downsample(curve[:10], 500) == curve[:10]


def test_store_reloads_changed_files(tmp_path):
    (tmp_path / "r.json").write_text(json.dumps({"agents": []}))
    store = ResultsStore(tmp_path)
    assert store.load("r")["agents"] == []
    (tmp_path / "r.json").write_text(json.dumps({"agents": [{"name": "x", "metrics": {}}], "pad": "x" * 10}))
    assert len(store.load("r")["agents"]) == 1


def test_agent_kind():
    assert agent_kind({"allocations": [], "reports": []}) == "swarm"
    assert agent_kind({"api_calls": 0}) == "llm" and agent_kind({}) == "strategy"


def test_live_status_is_passed_through_and_waiting_runs_list(tmp_path):
    live = {"name": "main", "status": "waiting", "started_at": 1, "interval": "1h", "last_bar_time": None,
            "next_bar_due": 2, "updated_at": 3, "bars_processed": 0, "latest_prices": {}, "message": "ok", "issues": []}
    waiting = {"symbols": ["A"], "start_time": 1, "end_time": None, "n_bars": 0, "starting_cash": 10000.0,
               "cost": {}, "benchmark": None, "benchmark_curve": [], "agents": [], "run": {"command": "live"}, "live": live}
    (tmp_path / "live-main.json").write_text(json.dumps(waiting))
    store = ResultsStore(tmp_path)
    (row,) = store.list_runs()
    assert row["live"] == live and row["best"] is None and row["n_agents"] == 0
    summary = store.summary("live-main")
    assert summary["live"] == live and summary["agents"] == [] and summary["benchmark_curve"] is None


def test_explain_route(server):
    status, _, body = get(f"{server}/api/explain?spec=dual_momentum%3Alookback_days%3D90%2Ctop_k%3D3")
    assert status == 200
    data = json.loads(body)
    assert data["title"] == "Dual momentum (recent winners)" and data["rule"].startswith("Holds the 3 best performers over 90 days")
    assert [s["name"] for s in data["settings"]] == ["lookback_days", "top_k"]
    for bad in ("nope", "dual_momentum:top_k=x", ""):
        assert get(f"{server}/api/explain?spec={bad}")[0] == 400


def test_best_agent_ignores_agents_that_never_traded(tmp_path):
    def agent(name, equity, trades):
        return {"name": name, "metrics": {"final_equity": equity, "total_return": equity / 10000 - 1, "n_trades": trades}}
    data = {"agents": [agent("idle", 10000.0, 0), agent("loser", 9500.0, 12), agent("winner", 9800.0, 3)]}
    (tmp_path / "r.json").write_text(json.dumps(data))
    (row,) = ResultsStore(tmp_path).list_runs()
    assert row["best"] == {"name": "winner", "label": "winner", "total_return": pytest.approx(-0.02), "n_trades": 3}
    # When nobody has traded yet, the best is still reported (all are tied at their starting cash).
    (tmp_path / "r.json").write_text(json.dumps({"agents": [agent("a", 10000.0, 0), agent("b", 10000.0, 0)]}))
    (row,) = ResultsStore(tmp_path).list_runs()
    assert row["best"]["name"] == "a"


def test_research_serves_either_analyst(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    (results / "research-scorecard.json").write_text(json.dumps({"rows": [{"id": "free"}]}))
    server = make_server(results, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/api/research"

    def get(query=""):
        with urllib.request.urlopen(base + query, timeout=5) as r:
            return json.loads(r.read())["rows"][0]["id"]

    def status(query):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(query)
        return e.value.code

    try:
        assert get() == get("?analyst=free") == "free"
        assert status("?analyst=claude") == 404  # no Claude run yet: never fall back to the free model's record
        (results / "research-shadow-scorecard.json").write_text(json.dumps({"rows": [{"id": "claude"}]}))
        assert get("?analyst=claude") == "claude"
        assert get() == "free"
        assert status("?analyst=../secrets") == 400
    finally:
        server.shutdown()
        server.server_close()


def test_runs_carry_plain_names_beside_the_recorded_ones(server, tmp_path):
    run = json.loads(get(f"{server}/api/runs/demo-run")[2])
    assert run["title"] == "Demo run" and run["description"] is None
    labels = {a["name"]: a["label"] for a in run["agents"]}
    assert labels["BuyAndHold"] == "Buy and hold" and labels["Swarm(equal)"] == "Swarm · equal split"
    assert run["best"]["label"] == labels[run["best"]["name"]]
    i = next(a["index"] for a in run["agents"] if a["name"] == "Swarm(equal)")
    agent = json.loads(get(f"{server}/api/runs/demo-run/agents/{i}")[2])
    assert agent["label"] == "Swarm · equal split" and agent["name"] == "Swarm(equal)"
    assert agent["specialist_labels"]["MACDTrend"] == "MACD trend"
