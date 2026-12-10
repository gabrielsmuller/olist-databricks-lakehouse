"""Model names and prices, in one place, with the day they were read.

Prices change and models are retired. Before trusting a cost printed by the
agent, compare this table with https://developers.openai.com/api/docs/pricing
and update both the numbers and PRICES_AS_OF.

Standard tier, US dollars per one million tokens, for requests of up to
272,000 input tokens (above that the provider charges more; the agent's
requests are a few thousand tokens). Read from the pricing page on
PRICES_AS_OF. They have not been checked against an invoice.
"""

from __future__ import annotations

PRICES_AS_OF = "2026-12-10"
PRICES_SOURCE = "https://developers.openai.com/api/docs/pricing"

# The cheapest current model that supports tool calling. Whether it is good
# enough for this task is what the Phase 8b evaluation measures.
DEFAULT_MODEL = "gpt-6-luna"

# model id: (input, cached input, output, cache write kept for 30 minutes)
PRICES_PER_MILLION_TOKENS: dict[str, tuple[float, float, float, float]] = {
    "gpt-6-luna": (0.10, 0.01, 0.50, 0.125),
    "gpt-6.1-terra": (1.00, 0.05, 5.00, 1.25),
    "gpt-6.2-sol": (2.00, 0.10, 10.00, 2.50),
    "gpt-6.2-astra": (8.00, 0.40, 40.00, 10.00),
}


def estimate_cost_usd(model: str, input_tokens: int, cached_input_tokens: int,
                      output_tokens: int, cache_write_tokens: int = 0) -> float | None:
    """Estimated cost of the tokens, or None for a model not in the table.

    None, not zero: an unknown price must not look like a free run.
    `input_tokens` is the total the API reports. Of it, the tokens read
    from the prompt cache are charged at the lower cached rate and the
    tokens written to the cache at the (slightly higher) cache-write rate;
    the rest at the input rate. Output tokens include the model's reasoning
    tokens.

    ASSUMPTION, not verified against an invoice: that the cache-write
    tokens the API reports are part of `input_tokens`, as the cached ones
    are. If they are reported on top, this estimate is low by the
    cache-write tokens times the input rate. The 30-minute cache-write rate
    is used; the pricing page lists a higher one for a 12-hour cache, which
    the agent does not ask for.
    """
    prices = PRICES_PER_MILLION_TOKENS.get(model)
    if prices is None:
        return None
    input_price, cached_price, output_price, cache_write_price = prices
    plain = max(input_tokens - cached_input_tokens - cache_write_tokens, 0)
    cost = (
        plain * input_price + cached_input_tokens * cached_price
        + cache_write_tokens * cache_write_price + output_tokens * output_price
    ) / 1_000_000
    return round(cost, 6)
