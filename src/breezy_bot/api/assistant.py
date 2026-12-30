"""Trading assistant for the dashboard.

Two modes:
- ``builtin``: deterministic plain-language explanations of the tool, the risk
  rules, the promotion gate and the last backtest result. No network, no key.
- ``llm``: if ``BREEZY_LLM_API_KEY`` is set, the question and a small safe
  summary of the last result go to an OpenAI-compatible chat-completions
  endpoint (``BREEZY_LLM_BASE_URL``; when empty, a key that starts with
  ``sk-or-`` uses OpenRouter, a key that starts with ``ark-`` uses BytePlus
  ModelArk, and other keys use https://api.openai.com/v1). ``BREEZY_LLM_MODEL``
  picks the model. If the call fails, the answer falls back to builtin mode
  and the reply carries a short provider error.

The assistant only explains. It never places orders, never gives investment
advice, and never promises profit. No account keys or secrets are sent.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Optional

DISCLAIMER = (
    "Explanations only, not investment advice. A backtest is a test on past data, "
    "not a forecast or a promise of profit."
)

OPENAI_BASE_URL = "https://api.openai.com/v1"
BYTEPLUS_BASE_URL = "https://ark.ap-southeast.bytepluses.com/api/v3"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENAI_DEFAULT_MODEL = "gpt-4o-mini"
BYTEPLUS_DEFAULT_MODEL = "deepseek-v4-1-flash-261214"
OPENROUTER_DEFAULT_MODEL = "openrouter/free"


def resolve_base_url(api_key: str, base_url: Optional[str] = None) -> str:
    """Pick the chat-completions base URL. An empty setting never breaks the call."""
    chosen = (base_url or "").strip()
    if not chosen:
        chosen = os.environ.get("BREEZY_LLM_BASE_URL", "").strip()
    if not chosen:
        if api_key.startswith("sk-or-"):
            chosen = OPENROUTER_BASE_URL
        elif api_key.startswith("ark-"):
            chosen = BYTEPLUS_BASE_URL
        else:
            chosen = OPENAI_BASE_URL
    return chosen


def provider_name(api_key: str, base_url: str) -> str:
    """Name the provider from the key prefix and the endpoint."""
    host = base_url.lower()
    if "openrouter.ai" in host or api_key.startswith("sk-or-"):
        return "openrouter"
    if "bytepluses.com" in host or api_key.startswith("ark-"):
        return "byteplus"
    return "openai-compatible"


def default_model_for(api_key: str, base_url: str) -> str:
    provider = provider_name(api_key, base_url)
    if provider == "openrouter":
        return OPENROUTER_DEFAULT_MODEL
    if provider == "byteplus":
        return BYTEPLUS_DEFAULT_MODEL
    return OPENAI_DEFAULT_MODEL

_ALLOWED_CTX_KEYS = (
    "strategy", "params", "symbol", "interval", "bars", "source", "venue", "start", "end",
    "data_hash", "metrics", "rejected_count", "warnings", "note",
)
_ALLOWED_METRIC_KEYS = (
    "total_return", "annualized_return", "sharpe", "sortino", "calmar", "max_drawdown",
    "total_trades", "win_rate", "profit_factor", "total_fees", "ending_equity",
    "exposure_avg_pct",
)

_TOPICS = (
    "explain the last result",
    "what does Sharpe mean?",
    "what is max drawdown?",
    "why were orders rejected?",
    "how does the promotion gate work?",
    "how do I test testnet keys?",
    "what does the risk policy limit?",
    "how do I backtest longer history or download CSV?",
)


def sanitize_context(context: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Keep only known, small, safe fields from the last backtest result."""
    if not isinstance(context, dict):
        return {}
    out: dict[str, Any] = {}
    for key in _ALLOWED_CTX_KEYS:
        if key not in context:
            continue
        val = context[key]
        if key == "metrics" and isinstance(val, dict):
            metrics = {}
            for mk in _ALLOWED_METRIC_KEYS:
                if mk in val and isinstance(val[mk], (int, float)) and val[mk] == val[mk]:
                    metrics[mk] = val[mk]
            out["metrics"] = metrics
        elif key == "warnings" and isinstance(val, list):
            out["warnings"] = [str(w)[:200] for w in val[:5]]
        elif key == "params" and isinstance(val, dict):
            out["params"] = {str(k)[:40]: str(v)[:60] for k, v in list(val.items())[:12]}
        elif isinstance(val, (str, int, float, bool)):
            out[key] = val[:300] if isinstance(val, str) else val
    return out


def _pct(v: Any) -> str:
    try:
        return f"{float(v) * 100:.2f}%"
    except (TypeError, ValueError):
        return "n/a"


def _num(v: Any, digits: int = 2) -> str:
    try:
        return f"{float(v):.{digits}f}"
    except (TypeError, ValueError):
        return "n/a"


def summarize_context(context: dict[str, Any]) -> str:
    if not context or not context.get("metrics"):
        return (
            "There is no backtest result in this session yet. Run a backtest first, then "
            "ask again to get it explained."
        )
    m = context.get("metrics", {})
    lines = [
        f"Last backtest: {context.get('strategy', 'unknown strategy')} on "
        f"{context.get('symbol', '?')} {context.get('interval', '?')} bars "
        f"({context.get('bars', '?')} bars, {context.get('source', '?')} data"
        + (f" from {context.get('venue')}" if context.get("venue") else "") + ").",
        f"Total return: {_pct(m.get('total_return'))}. Ending equity: {_num(m.get('ending_equity'))}.",
        f"Sharpe: {_num(m.get('sharpe'))}. Max drawdown: {_pct(m.get('max_drawdown'))}.",
        f"Trades: {_num(m.get('total_trades'), 0)}. Win rate: {_pct(m.get('win_rate'))}. "
        f"Fees paid: {_num(m.get('total_fees'))}.",
        f"Order attempts rejected by risk or cost rules: {context.get('rejected_count', 0)}.",
    ]
    if context.get("warnings"):
        lines.append("Warnings: " + "; ".join(str(w) for w in context["warnings"]))
    lines.append(
        "This is a test on past data, not a forecast. A negative result or a rejected "
        "gate verdict means the strategy did not prove an edge."
    )
    return "\n".join(lines)


def _builtin_answer(question: str, context: dict[str, Any]) -> str:
    q = question.lower()

    def has(*words: str) -> bool:
        return any(w in q for w in words)

    if has("sharpe"):
        return (
            "Sharpe ratio compares return with how much the equity value moves. A higher "
            "number means a smoother ride for the same return. A value of zero or less is "
            "poor. In the dashboard it is computed from the equity curve of the test. The "
            "promotion gate asks for an out-of-sample median Sharpe of at least 0.5 and a "
            "PSR of 0.95 or more."
        )
    if has("drawdown"):
        return (
            "Max drawdown is the worst fall from a high point of equity to the next low, "
            "as a percent. It shows how much pain the strategy caused. The default risk "
            "policy blocks new entries when drawdown passes 10%, and the promotion gate "
            "limits the worst out-of-sample window drawdown to 15%."
        )
    if has("win rate", "profit factor", "fees", "fee"):
        return (
            "Win rate is the share of closed trades that made money. Profit factor is "
            "gross profit divided by gross loss. Fees are the trading costs paid over the "
            "test. A high win rate alone does not mean profit: a few large losses can "
            "erase many small wins. The gate also checks the result with doubled costs."
        )
    if has("reject", "blocked", "rejected"):
        n = context.get("rejected_count")
        if n:
            return (
                f"In the last backtest, {n} order attempt(s) were rejected by the risk or "
                "cost rules. Common reasons: the daily-loss limit, the drawdown limit, the "
                "price collar, or the 50% exposure cap. A rejection means the fail-closed "
                "risk engine protected the account. It is not an error."
            )
        return (
            "The risk engine rejects an order when a limit would be broken: exposure above "
            "50% of equity, the 2% daily-loss limit, the 10% drawdown limit, the price "
            "collar, stale data, or an active kill switch. In the last backtest there were "
            f"{n if n is not None else 'no'} rejections."
        )
    if has("gate", "promote", "promotion", "pass"):
        return (
            "The promotion gate is a list of nine checks on out-of-sample data: positive "
            "return after costs, median Sharpe of at least 0.5, out-of-sample Sharpe at "
            "least 70% of in-sample, worst window drawdown at most 15%, stable parameters, "
            "positive return with doubled costs, PSR of 0.95, deflated Sharpe of 0.90, and "
            "at least 20 trades. One failed check means REJECT. Run 'breezy validate' to "
            "see each check. The gate is designed to say no."
        )
    if has("risk policy", "risk limit", "limit", "kill switch"):
        return (
            "The risk policy in configs/risk_policy.yaml caps each order, position size and "
            "total exposure (50% of equity), and blocks trading after a 2% daily loss or a "
            "10% drawdown. It also checks price collars and data freshness. The kill switch "
            "blocks every new order until an admin resets it. Live trading is off."
        )
    if has("testnet", "live", "real money", "verify-adapter", "verify adapter", "api key"):
        return (
            "Live trading is not enabled. The public adapter check needs no keys: run "
            "'breezy verify-adapter --venue okx'. To test the order cycle on a demo venue, "
            "create OKX demo-trading API keys (read and trade only, no withdrawal), set "
            "BREEZY_TESTNET_API_KEY, BREEZY_TESTNET_API_SECRET and BREEZY_TESTNET_PASSWORD, "
            "then run 'breezy verify-adapter --venue okx --sandbox'. See docs/TESTNET.md "
            "for the full steps."
        )
    if has("regime_trend", "regime trend", "strategy", "strategies", "vol_trend", "better"):
        return (
            "Built-in strategies: regime_trend (trend following with a long-term trend "
            "filter, volatility-scaled size and an ATR stop), vol_trend, mean_reversion, "
            "avellaneda_stoikov (market making), and buy_and_hold. All are research "
            "baselines. Only 'breezy validate' on real data decides whether a strategy "
            "passes the promotion gate; a backtest alone does not."
        )
    if has("longer", "history", "download", "csv", "export", "report"):
        return (
            "To test a longer history: run 'breezy fetch-data --venue okx --symbol "
            "BTC/USDT --interval 1d --bars 2500', then 'breezy backtest --strategy "
            "regime_trend --csv data/market/okx_BTCUSDT_1d.csv --symbol BTC/USDT --interval "
            "1d --report-csv report.csv'. In the dashboard choose the 1d interval and up to "
            "5000 bars, then click 'Download report (CSV)'."
        )
    if has("profit", "guarantee", "predict", "future", "advice", "should i buy", "buy btc"):
        return (
            "No bot can guarantee profit, and no backtest can predict future prices. This "
            "tool tests rules on past data and rejects weak strategies. It is research "
            "software, not investment advice. Live trading is off until the adapter passes "
            "testnet checks and a strategy passes the promotion gate."
        )
    if has("what can you", "help", "topics", "example"):
        return "I can explain: " + "; ".join(_TOPICS) + "."
    if not q.strip():
        return "Ask a question about the backtest result, the metrics, the risk limits, or the testnet steps."
    if context.get("metrics"):
        return summarize_context(context) + "\n\nI can also explain: " + "; ".join(_TOPICS[:6]) + "."
    return (
        "I can explain these topics: " + "; ".join(_TOPICS) + ". Run a backtest first "
        "if you want the last result explained."
    )


def _llm_answer(
    question: str,
    context: dict[str, Any],
    *,
    api_key: str,
    base_url: str,
    model: str,
    poster: Optional[Callable[..., Any]] = None,
) -> str:
    if poster is None:
        import httpx  # type: ignore[import-not-found]
        poster = httpx.post
    url = base_url.rstrip("/") + "/chat/completions"
    system = (
        "You are a research assistant inside Breezy Trading Bot, a paper-first, "
        "risk-controlled trading test tool. Explain backtest numbers, risk rules and "
        "verification steps in simple words. Use only the numbers in the provided "
        "context; do not invent figures. Never give investment advice, price predictions, "
        "or promise profit. Say plainly that a backtest is a test on past data, not a "
        "forecast. Live trading is off. Keep the answer under 160 words."
    )
    user = (
        "Last backtest result (JSON): "
        + json.dumps(context, sort_keys=True, default=str)
        + "\n\nQuestion: " + question
    )
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if provider_name(api_key, base_url) == "openrouter":
        # Optional OpenRouter app attribution.
        headers["HTTP-Referer"] = "https://breezy-trading-bot.local"
        headers["X-Title"] = "Breezy Trading Bot"
    response = poster(
        url,
        headers=headers,
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "max_tokens": 350,
        },
        timeout=30.0,
    )
    response.raise_for_status()
    data = response.json()
    choices = data.get("choices") or [] if isinstance(data, dict) else []
    message = (choices[0].get("message") or {}) if choices else {}
    answer = (message.get("content") or "").strip()
    if not answer:
        # Free models can return null content (for example when the token
        # budget is used by hidden reasoning). Treat it as a failed call.
        raise ValueError("empty response")
    return answer


def _provider_error(exc: Exception) -> str:
    """Short, safe description of a failed model call (never includes headers)."""
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            body = response.json()
            err = body.get("error", {}) if isinstance(body, dict) else {}
            code = str(err.get("code") or "error")
            msg = str(err.get("message") or "")
            if msg:
                return f"{code}: {msg[:200]}"
        except Exception:  # noqa: BLE001 - keep the fallback simple
            pass
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def provider_status() -> dict[str, Any]:
    """Summary of the hosted model setting. Never returns the key."""
    api_key = os.environ.get("BREEZY_LLM_API_KEY", "").strip()
    base_url = resolve_base_url(api_key, None) if api_key else os.environ.get(
        "BREEZY_LLM_BASE_URL", "").strip()
    provider = provider_name(api_key, base_url) if api_key else "builtin"
    model = (os.environ.get("BREEZY_LLM_MODEL", "").strip()
             or default_model_for(api_key, base_url))
    return {
        "configured": bool(api_key),
        "provider": provider,
        "model": model if api_key else "",
        "base_url": base_url if api_key else "",
        "mode": "hosted" if api_key else "builtin",
    }


def answer_question(
    question: str,
    context: Optional[dict[str, Any]] = None,
    *,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    poster: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """Answer a question in builtin mode, or with a hosted model when a key is set."""
    ctx = sanitize_context(context)
    api_key = (api_key if api_key is not None
               else os.environ.get("BREEZY_LLM_API_KEY", "")).strip()
    base_url = resolve_base_url(api_key, base_url)
    model = (model or os.environ.get("BREEZY_LLM_MODEL", "").strip()
             or default_model_for(api_key, base_url))
    if api_key:
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                answer = _llm_answer(question, ctx, api_key=api_key, base_url=base_url,
                                     model=model, poster=poster)
                return {"answer": answer, "mode": "llm", "disclaimer": DISCLAIMER}
            except Exception as exc:  # noqa: BLE001 - never fail the request on a provider error
                last_exc = exc
                # Retry once only when the answer came back empty; other errors
                # (bad key, no credit, network down) will not get better at once.
                if "empty response" not in str(exc):
                    break
        fallback = _builtin_answer(question, ctx)
        return {
            "answer": "The hosted model is not reachable right now, so this is a built-in "
                      "answer.\n\n" + fallback,
            "mode": "builtin_fallback",
            "error": _provider_error(last_exc or RuntimeError("provider error")),
            "disclaimer": DISCLAIMER,
        }
    return {"answer": _builtin_answer(question, ctx), "mode": "builtin", "disclaimer": DISCLAIMER}
