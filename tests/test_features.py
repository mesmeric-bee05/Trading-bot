"""Report CSV, regime_trend strategy, and the assistant endpoint."""

from __future__ import annotations

from fastapi.testclient import TestClient

from breezy_bot.api.app import build_app
from breezy_bot.api.assistant import answer_question, sanitize_context
from breezy_bot.api.auth import UserAccount
from breezy_bot.backtest.engine import BacktestConfig, run_backtest
from breezy_bot.backtest.report import backtest_report_csv
from breezy_bot.marketdata import synthetic_candles
from breezy_bot.strategy import STRATEGIES, make_strategy

MASTER = "test-master-key-0123456789abcdef"
SECRET = "test-api-secret-0123456789abcdef"


def _candles(n=400):
    return synthetic_candles(symbol="BTC/USDT", n=n, seed=7)


def test_regime_trend_is_registered_and_runs():
    assert "regime_trend" in STRATEGIES
    strat = make_strategy("regime_trend", {"fast": 10, "slow": 50, "regime": 100})
    assert strat.warmup_bars() == 100
    res = run_backtest(strat, _candles(500), BacktestConfig())
    assert "sharpe" in res.metrics and "max_drawdown" in res.metrics
    assert res.metrics["total_trades"] >= 1
    try:
        make_strategy("regime_trend", {"fast": 60, "slow": 50})
    except ValueError as exc:
        assert "fast" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("fast >= slow must be rejected")


def test_report_csv_has_summary_trades_and_equity():
    strat = make_strategy("regime_trend")
    res = run_backtest(strat, _candles(500), BacktestConfig())
    text = backtest_report_csv(res, strategy="regime_trend", symbol="BTC/USDT",
                               interval="1h", bars=500, source="synthetic", note="test note")
    assert text.startswith("# Breezy Trading Bot")
    assert "# Summary" in text and "# Trades" in text and "# Equity curve" in text
    assert "metric,value" in text and "strategy,regime_trend" in text
    assert "total_return," in text and "note,test note" in text
    assert "ts,side,qty,price,notional,fee,liquidity" in text
    assert "ts,equity" in text
    # Equity rows match the result curve length.
    equity_block = text.split("# Equity curve\n")[1].strip().splitlines()
    assert len(equity_block) == len(res.equity_curve) + 1


def test_assistant_builtin_modes_and_context_sanitizing(monkeypatch):
    monkeypatch.delenv("BREEZY_LLM_API_KEY", raising=False)
    ctx = {
        "strategy": "regime_trend", "symbol": "BTC/USDT", "interval": "1d", "bars": 2500,
        "source": "live", "venue": "okx", "rejected_count": 0,
        "metrics": {"total_return": 0.1, "sharpe": 1.1, "max_drawdown": 0.05,
                    "equity_curve": [[1, 2]], "secret_field": "x"},
        "report_csv": "should be dropped", "api_key": "should be dropped",
    }
    clean = sanitize_context(ctx)
    assert "report_csv" not in clean and "api_key" not in clean
    assert "equity_curve" not in clean["metrics"] and "secret_field" not in clean["metrics"]

    r = answer_question("What does Sharpe mean?")
    assert r["mode"] == "builtin" and "Sharpe" in r["answer"]
    assert "not investment advice" in r["disclaimer"].lower()

    r2 = answer_question("Explain the last result", ctx)
    assert "Total return: 10.00%" in r2["answer"] and "regime_trend" in r2["answer"]

    r3 = answer_question("How do I test testnet keys?", {})
    assert "BREEZY_TESTNET_API_KEY" in r3["answer"] and "docs/TESTNET.md" in r3["answer"]

    r4 = answer_question("Will this guarantee profit?", {})
    assert "guarantee" in r4["answer"].lower()


def test_assistant_llm_mode_and_fallback(monkeypatch):
    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "A plain explanation."}}]}

    calls = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.update(url=url, headers=headers, json=json)
        return FakeResp()

    r = answer_question("What does drawdown mean?", {}, api_key="k-test",
                        base_url="https://example.invalid/v1", model="m",
                        poster=fake_post)
    assert r["mode"] == "llm" and r["answer"] == "A plain explanation."
    assert calls["url"] == "https://example.invalid/v1/chat/completions"
    assert calls["headers"]["Authorization"] == "Bearer k-test"
    assert calls["json"]["model"] == "m"

    def broken_post(*a, **k):
        raise RuntimeError("network down")

    r2 = answer_question("What does drawdown mean?", {}, api_key="k-test",
                         poster=broken_post)
    assert r2["mode"] == "builtin_fallback"
    assert "built-in" in r2["answer"].lower()


def test_assistant_byteplus_defaults_and_provider_error(monkeypatch):
    monkeypatch.setenv("BREEZY_LLM_BASE_URL", "")
    monkeypatch.setenv("BREEZY_LLM_MODEL", "")
    seen = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "BytePlus answer."}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        seen.update(url=url, model=json["model"])
        return FakeResp()

    r = answer_question("What does Sharpe mean?", {}, api_key="ark-test", poster=fake_post)
    assert r["mode"] == "llm" and r["answer"] == "BytePlus answer."
    assert seen["url"].startswith("https://ark.ap-southeast.bytepluses.com/api/v3")
    assert seen["model"] == "deepseek-v4-1-flash-261214"

    class FakeResponse:
        def json(self):
            return {"error": {"code": "ModelNotOpen", "message": "activate the model"}}

    class FakeError(Exception):
        response = FakeResponse()

    def unpopen_post(*a, **k):
        raise FakeError("404")

    r2 = answer_question("What does Sharpe mean?", {}, api_key="ark-test",
                         poster=unpopen_post)
    assert r2["mode"] == "builtin_fallback"
    assert r2["error"].startswith("ModelNotOpen")


def test_assistant_openrouter_defaults(monkeypatch):
    monkeypatch.setenv("BREEZY_LLM_BASE_URL", "")
    monkeypatch.setenv("BREEZY_LLM_MODEL", "")
    seen = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "OpenRouter answer."}}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        seen.update(url=url, headers=headers, model=json["model"])
        return FakeResp()

    r = answer_question("What does Sharpe mean?", {}, api_key="sk-or-v1-test",
                        poster=fake_post)
    assert r["mode"] == "llm" and r["answer"] == "OpenRouter answer."
    assert seen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert seen["model"] == "openrouter/free"
    assert "HTTP-Referer" in seen["headers"]
    # An explicit base URL or model still wins.
    r2 = answer_question("What does Sharpe mean?", {}, api_key="sk-or-v1-test",
                         base_url="https://example.invalid/v1", model="x/y:free",
                         poster=fake_post)
    assert r2["mode"] == "llm"
    assert seen["url"] == "https://example.invalid/v1/chat/completions"
    assert seen["model"] == "x/y:free"

    from breezy_bot.api.assistant import provider_status
    monkeypatch.setenv("BREEZY_LLM_API_KEY", "sk-or-v1-test")
    st = provider_status()
    assert st["provider"] == "openrouter" and st["configured"] is True
    assert st["base_url"] == "https://openrouter.ai/api/v1"
    assert st["model"] == "openrouter/free"
    assert "sk-or-v1-test" not in str(st)


def test_assistant_retries_once_on_empty_content():
    calls = {"n": 0}

    class FakeResp:
        def __init__(self, content):
            self._content = content

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": self._content}}]}

    def post_first_empty(url, headers=None, json=None, timeout=None):
        calls["n"] += 1
        return FakeResp(None if calls["n"] == 1 else "Second try answer.")

    r = answer_question("What does Sharpe mean?", {}, api_key="sk-or-v1-test",
                        poster=post_first_empty)
    assert calls["n"] == 2
    assert r["mode"] == "llm" and r["answer"] == "Second try answer."

    def always_empty(url, headers=None, json=None, timeout=None):
        calls["n"] += 1
        return FakeResp(None)

    calls["n"] = 0
    r2 = answer_question("What does Sharpe mean?", {}, api_key="sk-or-v1-test",
                         poster=always_empty)
    assert calls["n"] == 2 and r2["mode"] == "builtin_fallback"
    assert r2["error"] == "ValueError: empty response"


def test_validate_daily_window_defaults_and_assistant_cli():
    from breezy_bot.cli import build_parser, validate_window_defaults

    assert validate_window_defaults("1d") == (600, 300, 24)
    assert validate_window_defaults("1h") == (500, 250, 24)
    args = build_parser().parse_args(["assistant", "--question", "What is Sharpe?"])
    assert args.func.__name__ == "cmd_assistant"
    v = build_parser().parse_args(["validate", "--interval", "1d"])
    assert v.train is None and v.test is None  # resolved from the interval


def test_trial_registry_filters_by_data_hash(tmp_path):
    from breezy_bot.backtest.validate import TrialRegistry

    reg = TrialRegistry(tmp_path / "trials.jsonl")
    reg.record(strategy="regime_trend", params={"fast": 10}, data_hash="aaa",
               sharpe_per_period=0.1, metrics={})
    reg.record(strategy="regime_trend", params={"fast": 12}, data_hash="bbb",
               sharpe_per_period=0.2, metrics={})
    assert reg.trial_sharpes("regime_trend") == [0.1, 0.2]
    assert reg.trial_sharpes("regime_trend", data_hash="aaa") == [0.1]


def test_assistant_and_report_endpoints(tmp_path, monkeypatch):
    monkeypatch.delenv("BREEZY_LLM_API_KEY", raising=False)
    users = [
        UserAccount.create("alice", "t1", "admin", "password123"),
        UserAccount.create("vera", "t1", "viewer", "password123"),
    ]
    app = build_app(master_key=MASTER, api_secret=SECRET, users=users,
                    data_dir=str(tmp_path / "data"))
    client = TestClient(app)

    def auth(user, pw="password123"):
        token = client.post("/api/v1/auth/login", json={"username": user, "password": pw}).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    admin = auth("alice")
    viewer = auth("vera")

    assert client.post("/api/v1/assistant", headers=admin,
                       json={"question": "What is Sharpe?"}).status_code == 200
    assert client.post("/api/v1/assistant", headers=viewer,
                       json={"question": "What is Sharpe?"}).status_code == 403

    r = client.post("/api/v1/backtests", headers=admin,
                    json={"strategy": "regime_trend", "bars": 500, "seed": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["strategy"] == "regime_trend"
    assert body["start"] and body["end"]
    assert "# Summary" in body["report_csv"] and "# Equity curve" in body["report_csv"]
    assert "regime_trend" in client.get("/api/v1/strategies", headers=admin).json()
    page = client.get("/").text
    assert "Download report (CSV)" in page and "AI assistant" in page
