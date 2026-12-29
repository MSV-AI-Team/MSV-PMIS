from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def format_indian_cost(amount):
    """Display rupee amounts with Indian thousand, lakh, and crore units."""
    if amount is None or amount == "":
        return "Not set"

    try:
        amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        return "Not set"

    if amount >= Decimal("10000000"):
        divisor, unit = Decimal("10000000"), "Crore"
    elif amount >= Decimal("100000"):
        divisor, unit = Decimal("100000"), "Lakh"
    elif amount >= Decimal("1000"):
        divisor, unit = Decimal("1000"), "Thousand"
    else:
        rounded_amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"₹{_trim_decimal(rounded_amount)}"

    scaled_amount = (amount / divisor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if scaled_amount >= Decimal("100") and unit == "Thousand":
        divisor, unit = Decimal("100000"), "Lakh"
        scaled_amount = (amount / divisor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    elif scaled_amount >= Decimal("100") and unit == "Lakh":
        divisor, unit = Decimal("10000000"), "Crore"
        scaled_amount = (amount / divisor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return f"₹{_trim_decimal(scaled_amount)} {unit}"


def _trim_decimal(amount):
    return f"{amount:,.2f}".rstrip("0").rstrip(".")
