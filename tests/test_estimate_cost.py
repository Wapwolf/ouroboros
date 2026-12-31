"""Tests for ouroboros/loop.py _estimate_cost function.

Verifies:
1. cache_write_tokens are now billed at 1.25x the standard input price.
2. cached_tokens are billed at the reduced cached price.
3. Unknown models return 0.0.
4. Zero tokens return 0.0 cost.
"""

from __future__ import annotations

import importlib
import sys

import pytest


def _get_estimate_cost():
    """Import the private _estimate_cost function from ouroboros.loop."""
    import ouroboros.loop as loop_mod
    return loop_mod._estimate_cost


@pytest.fixture
def estimate_cost():
    return _get_estimate_cost()


# ---- Basic sanity ----

def test_unknown_model_returns_zero(estimate_cost):
    result = estimate_cost("totally-unknown-model-xyz", 1000, 500)
    assert result == 0.0


def test_zero_tokens_returns_zero(estimate_cost):
    result = estimate_cost("anthropic/claude-sonnet-5", 0, 0, 0, 0)
    assert result == 0.0


# ---- cache_write_tokens billing ----

def test_cache_write_tokens_contribute_to_cost(estimate_cost):
    """Cache writes must add to total cost (not be silently ignored).

    Before the fix, _estimate_cost accepted cache_write_tokens but never
    used them, so identical calls with/without cache_write_tokens returned
    the same number. After the fix they differ.
    """
    # Use a known model prefix so pricing lookup succeeds
    model = "anthropic/claude-sonnet-5"
    cost_no_write = estimate_cost(model, 1000, 100, cached_tokens=0, cache_write_tokens=0)
    cost_with_write = estimate_cost(model, 1000, 100, cached_tokens=0, cache_write_tokens=1000)

    # Cache writes should make the total cost *higher*
    assert cost_with_write > cost_no_write, (
        "cache_write_tokens should increase cost; previously they were silently ignored"
    )


def test_cache_write_premium_is_1_25x_input_price(estimate_cost):
    """Cache writes must be billed at exactly 1.25× the standard input price.

    We drive this via a pure-arithmetic spot check: for a hypothetical model
    we temporarily inject a known pricing entry, then verify the delta.
    """
    from ouroboros import loop as loop_mod

    # Inject a synthetic model with known prices so arithmetic is exact
    SYNTHETIC_MODEL = "_test_synthetic_model_cache_write"
    # (input_price, cached_price, output_price) in USD per 1M tokens
    SYNTHETIC_PRICES = (10.0, 1.0, 30.0)

    original_pricing_fn = loop_mod._get_pricing

    def _patched_get_pricing():
        data = original_pricing_fn()
        data = dict(data)  # copy so we don't mutate the module-level cache
        data[SYNTHETIC_MODEL] = SYNTHETIC_PRICES
        return data

    loop_mod._get_pricing = _patched_get_pricing
    try:
        input_price, cached_price, output_price = SYNTHETIC_PRICES
        prompt_tokens = 1000
        completion_tokens = 200

        # Expected: 1000 input * $10/1M + 200 output * $30/1M = $0.01 + $0.006 = $0.016
        cost_no_write = estimate_cost(SYNTHETIC_MODEL, prompt_tokens, completion_tokens)

        cache_write_n = 500
        # Extra cost: 500 * $10/1M * 1.25 = $0.00625
        expected_delta = cache_write_n * input_price * 1.25 / 1_000_000
        cost_with_write = estimate_cost(
            SYNTHETIC_MODEL, prompt_tokens, completion_tokens,
            cache_write_tokens=cache_write_n,
        )

        actual_delta = cost_with_write - cost_no_write
        assert abs(actual_delta - expected_delta) < 1e-9, (
            f"Expected cache-write delta {expected_delta}, got {actual_delta}"
        )
    finally:
        loop_mod._get_pricing = original_pricing_fn


# ---- cached_tokens billing (characterization) ----

def test_cached_tokens_use_reduced_price(estimate_cost):
    """Cached-read tokens are billed at the cheaper cached_price, not input_price."""
    from ouroboros import loop as loop_mod

    SYNTHETIC_MODEL = "_test_synthetic_model_cached"
    SYNTHETIC_PRICES = (10.0, 1.0, 30.0)  # input, cached, output per 1M

    original_pricing_fn = loop_mod._get_pricing

    def _patched_get_pricing():
        data = dict(original_pricing_fn())
        data[SYNTHETIC_MODEL] = SYNTHETIC_PRICES
        return data

    loop_mod._get_pricing = _patched_get_pricing
    try:
        input_price, cached_price, output_price = SYNTHETIC_PRICES
        prompt_tokens = 1000
        completion_tokens = 0

        # All prompt tokens cached: cost = 1000 * $1/1M = $0.001
        cost_all_cached = estimate_cost(
            SYNTHETIC_MODEL, prompt_tokens, completion_tokens,
            cached_tokens=prompt_tokens,
        )
        # No tokens cached: cost = 1000 * $10/1M = $0.01
        cost_none_cached = estimate_cost(
            SYNTHETIC_MODEL, prompt_tokens, completion_tokens,
            cached_tokens=0,
        )

        assert cost_all_cached < cost_none_cached, (
            "Fully cached call should be cheaper than uncached"
        )
        expected_cached_cost = prompt_tokens * cached_price / 1_000_000
        assert abs(cost_all_cached - expected_cached_cost) < 1e-9

    finally:
        loop_mod._get_pricing = original_pricing_fn
