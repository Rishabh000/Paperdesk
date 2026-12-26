"""Configured text prices and defaults from https://aistudio.google.com/docs/pricing."""
import json
import os
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_CEILING


@dataclass(frozen=True)
class Pricing:
    model: str
    # Nano-USD per token, input then output.
    rates: tuple[int, int]
    change: tuple[date, tuple[int, int]] | None = None

    def cost(self, inputs, outputs, day):
        rates = self.change[1] if self.change and day >= self.change[0] else self.rates
        return inputs * rates[0] + outputs * rates[1]


FLASH_CHANGE = (date(2027, 1, 1), (1500, 7500))
STANDARD = {
    name: Pricing(name, (750, 3750), FLASH_CHANGE)
    for name in ("google_genai:gemini-3.6-flash", "google_genai:gemini-3.8-flash")
}

LITE = "google_genai:gemini-3.5-flash-lite"
STANDARD[LITE] = Pricing(LITE, (300, 2500))


def pricing_for(model: str) -> Pricing:
    if not model:
        raise ValueError("Set PAPERDESK_MODEL to a provider:model name.")
    # Associate rates with an exact model so changing models cannot reuse stale prices.
    try:
        catalog = json.loads(os.getenv("PAPERDESK_PRICES_USD_PER_MILLION", "{}"),
                             parse_float=Decimal, parse_int=Decimal)
        if not isinstance(catalog, dict):
            raise ValueError
        if model not in catalog and model in STANDARD:
            return STANDARD[model]
        rates = catalog[model]
        if not isinstance(rates, list) or len(rates) != 2 or not all(
            isinstance(rate, Decimal) and rate.is_finite() and rate > 0 for rate in rates
        ):
            raise ValueError
        return Pricing(model, tuple(int((rate * 1000).to_integral_value(rounding=ROUND_CEILING))
                                    for rate in rates))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"Missing or invalid pricing for {model}. Set PAPERDESK_PRICES_USD_PER_MILLION "
            "to a JSON object mapping the full model name to [input, output] USD per million tokens."
        ) from exc
