from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final


@dataclass(frozen=True)
class AustrianTaxRules:
    kest_rate: Decimal = Decimal("0.275")
    tax_precision: Decimal = Decimal("0.01")
    money_precision: Decimal = Decimal("0.0001")
    share_precision: Decimal = Decimal("0.0001")
    rounding: str = ROUND_HALF_UP


RULES: Final = AustrianTaxRules()
MONEY_PRECISION: Final = RULES.money_precision
