"""One reviewed calculator window, not standing authority to charge."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import MappingProxyType


@dataclass(frozen=True)
class Campaign:
    day: date
    last: date
    prices: MappingProxyType
    cap: Decimal
    pin_directory: str


# Replace only after independent date, price and authority review. No CLI overrides.
CAMPAIGN = Campaign(date(2026, 12, 25), date(2027, 1, 24), MappingProxyType({
    'vrouter_basic_s': Decimal('0.0001'), 'vrouter_basic_m': Decimal('0.0001'),
    'vrouter_basic_l': Decimal('0.0001'), 'ip': Decimal('1.875'), 'vlan': Decimal('5'),
}), Decimal('6.8753'), '.local/state/pycloudsigma-qa-20261225')
