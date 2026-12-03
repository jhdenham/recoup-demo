"""Money is integer minor units plus a currency; this formats it for people and models."""


def format_money(amount: int, currency: str) -> str:
    """Minor units for a reason string: `$12,000.00` for USD, `1,234.50 EUR` otherwise."""
    major = f"{amount / 100:,.2f}"
    return f"${major}" if currency.lower() == "usd" else f"{major} {currency.upper()}"
