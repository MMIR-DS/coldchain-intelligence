"""Integer minor-unit money helpers (no float arithmetic for currency)."""

from __future__ import annotations


def mul_qty_cost(quantity: float, unit_cost_minor: int) -> int:
    """quantity * unit_cost_minor, rounded to nearest minor unit."""
    return int(round(float(quantity) * int(unit_cost_minor)))


def format_minor(amount_minor: int, currency: str = "USD") -> str:
    sign = "-" if amount_minor < 0 else ""
    v = abs(amount_minor)
    return f"{sign}{currency} {v // 100}.{v % 100:02d}"
