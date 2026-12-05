from __future__ import annotations

from typing import Any, Optional


OPENAI_SOURCE = "https://developers.openai.com/api/docs/pricing"
PRICING_AS_OF = "2026-11-18"


MODEL_PRICING: dict[str, dict[str, Any]] = {
    "gpt-6.1-sol": {
        "label": "GPT-6.1 Sol",
        "currency": "USD",
        "source": "OpenAI API 标准价",
        "source_url": OPENAI_SOURCE,
        "input": 2.0,
        "cached_input": 0.1,
        "output": 10.0,
        "cache_write_30m": 2.5,
        "cache_write_12h": 5.0,
        "long_context": True,
    },
    "gpt-6.1-terra": {
        "label": "GPT-6.1 Terra",
        "currency": "USD",
        "source": "OpenAI API 标准价",
        "source_url": OPENAI_SOURCE,
        "input": 1.0,
        "cached_input": 0.05,
        "output": 5.0,
        "cache_write_30m": 1.25,
        "cache_write_12h": 2.5,
        "long_context": True,
    },
    "gpt-6-luna": {
        "label": "GPT-6 Luna",
        "currency": "USD",
        "source": "OpenAI API 标准价",
        "source_url": OPENAI_SOURCE,
        "input": 0.1,
        "cached_input": 0.01,
        "output": 0.5,
        "cache_write_30m": 0.125,
        "cache_write_12h": 0.25,
        "long_context": True,
    },
}


MODEL_PRICING["gpt-6.2-sol"] = {
    **MODEL_PRICING["gpt-6.1-sol"],
    "label": "GPT-6.2 Sol",
}
MODEL_PRICING["gpt-6.2-astra"] = {
    **MODEL_PRICING["gpt-6.2-sol"],
    "label": "GPT-6.2 Astra",
    "input": 8.0,
    "cached_input": 0.4,
    "output": 40.0,
    "cache_write_30m": 10.0,
    "cache_write_12h": 20.0,
}


UNAVAILABLE_REASONS = {
    "group/smart-split": "尚未完成上游模型选择",
}


def normalize_model(model: Optional[str]) -> str:
    value = (model or "").strip().lower()
    if "/" in value:
        provider, candidate = value.rsplit("/", 1)
        if provider in {"codex", "deepseek", "modelverse", "workbuddy"}:
            value = candidate
    return value


def is_gpt_model(model: Optional[str]) -> bool:
    return normalize_model(model).startswith("gpt-")


def calculate_cost(row: dict[str, Any]) -> dict[str, Any]:
    model = normalize_model(row.get("model") or row.get("requested_model"))
    definition = MODEL_PRICING.get(model)
    if not definition:
        return {
            "available": False,
            "model": model,
            "currency": None,
            "amount": None,
            "source": None,
            "source_url": None,
            "price_band": None,
            "reason": UNAVAILABLE_REASONS.get(model, "这个模型只记录 Token"),
        }

    price_band = "standard"
    rates = definition

    input_tokens = int(row.get("input_tokens") or 0)
    cached_tokens = int(row.get("cache_read_tokens") or 0)
    output_tokens = int(row.get("output_tokens") or 0)
    cache_write = int(row.get("cache_write_tokens") or 0)
    # Magpie Input excludes BOTH cache reads and writes (rUsage.usage).
    # The legacy Anthropic 5m/1h fields do not identify OpenAI 30m/12h.
    write_30m = row.get("cache_write_30m_tokens")
    write_12h = row.get("cache_write_12h_tokens")
    if (write_30m is None) != (write_12h is None):
        return {"available": False, "model": model, "reason": "缓存写入时长拆分不完整"}
    split_known = write_30m is not None and write_12h is not None
    write_30m, write_12h = int(write_30m or 0), int(write_12h or 0)
    values = (input_tokens, cached_tokens, output_tokens, cache_write, write_30m, write_12h)
    if any(value < 0 for value in values) or (split_known and write_30m + write_12h != cache_write):
        return {"available": False, "model": model, "reason": "缓存拆分或 Token 记录无效"}
    unknown_writes = cache_write if not split_known else 0
    prompt_tokens = input_tokens + cached_tokens + cache_write
    is_long = definition.get("long_context") and prompt_tokens > 272_000
    input_multiplier = 2.0 if is_long else 1.0
    output_multiplier = 1.5 if is_long else 1.0
    price_band = "long" if is_long else "standard"
    known_cost = (
        input_tokens * rates["input"] * input_multiplier
        + cached_tokens * rates["cached_input"] * input_multiplier
        + write_30m * rates["cache_write_30m"] * input_multiplier
        + write_12h * rates["cache_write_12h"] * input_multiplier
        + output_tokens * rates["output"] * output_multiplier
    ) / 1_000_000
    minimum = known_cost + unknown_writes * rates["cache_write_30m"] * input_multiplier / 1_000_000
    maximum = known_cost + unknown_writes * rates["cache_write_12h"] * input_multiplier / 1_000_000
    amount = minimum
    return {
        "available": True,
        "model": model,
        "currency": definition["currency"],
        "amount": round(amount, 10),
        "amount_min": round(minimum, 10),
        "amount_max": round(maximum, 10),
        "exact": unknown_writes == 0,
        "unknown_write_tokens": unknown_writes,
        "prompt_tokens": prompt_tokens,
        "source": definition["source"],
        "source_url": definition["source_url"],
        "price_band": price_band,
        "reason": "缓存写入未保留 30m/12h 拆分，显示费用范围" if unknown_writes else None,
    }
