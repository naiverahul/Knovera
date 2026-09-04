"""Indian number filters. Loaded as a template builtin so every |floatformat groups 12,00,000."""

from django.template import Library
from django.template.defaultfilters import floatformat as django_floatformat
from django.utils.safestring import mark_safe

from core.inr import indian_group, indianize_grouped_string, inr_amount
from core.inr import inr_compact as compact_inr

register = Library()


def _suffix(arg):
    if arg is None or arg == "":
        raw = "-1"
    else:
        raw = str(arg)
    unlocal = False
    if raw[-2:] in {"gu", "ug"}:
        unlocal = True
        raw = raw[:-2] or "-1"
    elif raw.endswith("u"):
        unlocal = True
        raw = raw[:-1] or "-1"
    elif raw.endswith("g"):
        raw = raw[:-1] or "-1"
    return raw, unlocal


@register.filter(is_safe=True)
def floatformat(text, arg=-1):
    raw, unlocal = _suffix(arg)
    formatted = django_floatformat(text, str(raw) + "u")
    if unlocal or formatted == "" or formatted is None:
        return formatted
    return mark_safe(indianize_grouped_string(str(formatted)))


@register.filter(is_safe=True)
def indian(value, decimals=2):
    return indian_group(value, int(decimals))


@register.filter(is_safe=True)
def inr(value, decimals=2):
    return inr_amount(value, int(decimals))


@register.filter(is_safe=True)
def inr_compact(value):
    return compact_inr(value)
