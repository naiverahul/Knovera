"""Indian numbering: 12,00,000 grouping and lakh / crore compact labels."""

from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

Q2 = Decimal("0.01")
CRORE = Decimal("10000000")
LAKH = Decimal("100000")


def _dec(amount) -> Decimal | None:
    if amount is None or amount == "":
        return None
    if isinstance(amount, Decimal):
        return amount
    try:
        return Decimal(str(amount))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _group_int(ip: str) -> str:
    if len(ip) <= 3:
        return ip
    parts = [ip[-3:]]
    i = len(ip) - 3
    while i > 0:
        start = max(0, i - 2)
        parts.append(ip[start:i])
        i = start
    return ",".join(reversed(parts))


def indianize_grouped_string(text: str) -> str:
    """Apply Indian grouping to a rounded numeric string (``-1234567.80``)."""
    if not text:
        return text
    s = text.strip()
    if s in {"NaN", "Infinity", "-Infinity", "inf", "-inf", "nan"}:
        return text
    sign = ""
    if s[0] == "-":
        sign, s = "-", s[1:]
    if not s or not s[0].isdigit():
        return text
    if "." in s:
        ip, dp = s.split(".", 1)
        frac = "." + dp
    else:
        ip, frac = s, ""
    if not ip.isdigit():
        return text
    return sign + _group_int(ip) + frac


def indian_group(amount, decimals=2, *, strip=False) -> str:
    """``1200000`` → ``12,00,000``; ``6668635.1`` with 1 dp → ``66,68,635.1``."""
    n = _dec(amount)
    if n is None:
        return ""
    sign = "-" if n < 0 else ""
    n = abs(n)
    d = int(decimals)
    if d < 0:
        d = 0
    quant = Decimal("1").scaleb(-d) if d else Decimal("1")
    n = n.quantize(quant, rounding=ROUND_HALF_UP)
    if d:
        s = f"{n:.{d}f}"
    else:
        s = str(int(n))
    if strip and "." in s:
        s = s.rstrip("0").rstrip(".")
    return sign + indianize_grouped_string(s)


def inr_amount(amount, decimals=2, *, strip=False) -> str:
    n = _dec(amount)
    if n is None:
        return ""
    sign = "-" if n < 0 else ""
    return f"{sign}₹{indian_group(abs(n), decimals, strip=strip)}"


def inr_compact(amount) -> str:
    """KPI / axis label: ``₹18.42 Cr``, ``₹1.86 L``, else grouped rupees."""
    n = _dec(amount)
    if n is None:
        n = Decimal("0")
    sign = "-" if n < 0 else ""
    n = abs(n)
    if n >= CRORE:
        v = n / CRORE
        return f"{sign}₹{v.quantize(Q2, rounding=ROUND_HALF_UP):.2f} Cr"
    if n >= LAKH:
        v = n / LAKH
        if v >= 10:
            return f"{sign}₹{v.quantize(Q2, rounding=ROUND_HALF_UP):.1f} L"
        return f"{sign}₹{v.quantize(Q2, rounding=ROUND_HALF_UP):.2f} L"
    return f"{sign}₹{indian_group(n.quantize(Decimal('1'), rounding=ROUND_HALF_UP), 0)}"
