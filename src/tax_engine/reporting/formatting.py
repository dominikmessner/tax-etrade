from decimal import Decimal


def shares(quantity: Decimal) -> str:
    text = format(quantity, ",f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def money(amount: Decimal) -> str:
    return f"{amount:,.2f}"


def price(amount: Decimal) -> str:
    return f"{amount:,.4f}"
