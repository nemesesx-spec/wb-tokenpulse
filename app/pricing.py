from __future__ import annotations

from typing import Tuple

# Reference API list prices in USD per 1M tokens:
# (input, output, cache_read, cache_write)
MODEL_PRICING: list[tuple[str, tuple[float, float, float, float]]] = [
    ("claude-opus", (15.00, 75.00, 1.50, 18.75)),
    ("claude-fable", (15.00, 75.00, 1.50, 18.75)),
    ("claude-sonnet", (3.00, 15.00, 0.30, 3.75)),
    ("claude-haiku", (0.80, 4.00, 0.08, 1.00)),
    ("gpt-5", (2.50, 10.00, 0.25, 2.50)),
    ("gpt-6", (2.50, 10.00, 0.25, 2.50)),
    ("o3", (2.00, 8.00, 0.50, 2.00)),
    ("o4-mini", (1.10, 4.40, 0.275, 1.10)),
    ("codex", (2.00, 8.00, 0.25, 2.00)),
    ("gpt-4o-mini", (0.15, 0.60, 0.075, 0.15)),
    ("gpt-4o", (2.50, 10.00, 1.25, 2.50)),
    ("gemini-3.1-pro", (1.25, 10.00, 0.31, 1.25)),
    ("gemini-2.5-pro", (1.25, 10.00, 0.31, 1.25)),
    ("gemini-3.8-flash", (0.15, 0.60, 0.0375, 0.15)),
    ("gemini-2.5-flash", (0.15, 0.60, 0.0375, 0.15)),
    ("gemini", (0.30, 1.20, 0.075, 0.30)),
    ("qwen", (0.0, 0.0, 0.0, 0.0)),
    ("llama", (0.0, 0.0, 0.0, 0.0)),
    ("local", (0.0, 0.0, 0.0, 0.0)),
]

DEFAULT_PRICE = (2.00, 8.00, 0.25, 2.00)
# Benchmark cloud cost if local tokens had run on a mid-tier cloud model (Sonnet/GPT-4o equivalent)
LOCAL_SAVED_BENCHMARK = (2.50, 10.00)


def lookup_rates(model: str) -> Tuple[float, float, float, float]:
    m = (model or "").lower()
    for prefix, rates in MODEL_PRICING:
        if prefix in m:
            return rates
    return DEFAULT_PRICE


def estimate_costs(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    is_local: bool = False,
    is_free_route: bool = False,
) -> Tuple[float, float]:
    """
    Returns (actual_cost_usd, saved_cost_usd).
    - saved_cost_usd captures Prompt Caching savings AND free/local-GPU savings vs full API list price.
    """
    inp_rate, out_rate, cr_rate, cw_rate = lookup_rates(model)

    if is_local or (inp_rate == 0.0 and out_rate == 0.0):
        # Local GPU inference: $0 actual, saved vs mid-tier cloud benchmark
        saved = (input_tokens / 1_000_000) * LOCAL_SAVED_BENCHMARK[0] + (
            output_tokens / 1_000_000
        ) * LOCAL_SAVED_BENCHMARK[1]
        return 0.0, round(saved, 6)

    uncached_input = max(0, input_tokens)
    list_cost = (
        ((uncached_input + cache_read_tokens + cache_write_tokens) / 1_000_000) * inp_rate
        + (output_tokens / 1_000_000) * out_rate
    )
    effective_api_cost = (
        (uncached_input / 1_000_000) * inp_rate
        + (cache_read_tokens / 1_000_000) * cr_rate
        + (cache_write_tokens / 1_000_000) * cw_rate
        + (output_tokens / 1_000_000) * out_rate
    )

    if is_free_route:
        return 0.0, round(list_cost, 6)

    cache_saved = max(0.0, list_cost - effective_api_cost)
    return round(effective_api_cost, 6), round(cache_saved, 6)
