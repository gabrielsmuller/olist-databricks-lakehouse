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

# model id: (input, cached input, output)
PRICES_PER_MILLION_TOKENS: dict[str, tuple[float, float, float]] = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-6.2-astra": (8.00, 0.40, 40.00),
}


def estimate_cost_usd(model: str, input_tokens: int, cached_input_tokens: int,
                      output_tokens: int) -> float | None:
    """Estimated cost of the tokens, or None for a model not in the table.

    None, not zero: an unknown price must not look like a free run.
    `input_tokens` is the total the API reports and includes the cached
    ones, which are charged at the lower rate. Output tokens include the
    model's reasoning tokens. Not counted: the separate charge the pricing
    page lists for writing to the prompt cache, so a first request can cost
    slightly more than estimated.
    """
    prices = PRICES_PER_MILLION_TOKENS.get(model)
    if prices is None:
        return None
    input_price, cached_price, output_price = prices
    uncached = max(input_tokens - cached_input_tokens, 0)
    cost = (
        uncached * input_price + cached_input_tokens * cached_price + output_tokens * output_price
    ) / 1_000_000
    return round(cost, 6)
