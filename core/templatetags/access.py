"""Access-key helpers for chrome templates."""

from django import template

register = template.Library()


@register.filter
def has_any(keys, csv):
    if not keys:
        return False
    wanted = {k.strip() for k in str(csv).split(",") if k.strip()}
    return bool(wanted & set(keys))
