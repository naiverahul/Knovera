"""Single source for the Knovera credit text stamped on generated output.

The print watermark and its credit line live in
`core/templates/core/_print_credit.html`; anything that is not HTML (CSV,
Excel) uses ``credit_line()`` so the wording never drifts between formats.
"""

CREDIT_PREFIX = "Made Using Knovera AI"
# Kept for callers that only need the stem (substring checks, old imports).
CREDIT_LINE = CREDIT_PREFIX


def credit_line(company_name: str | None = None) -> str:
    """``Made Using Knovera AI for <company>``. Falls back to the prefix alone."""
    name = (company_name or "").strip()
    if not name:
        from .models import CompanyProfile

        name = (CompanyProfile.get().name or "").strip()
    if name:
        return f"{CREDIT_PREFIX} for {name}"
    return CREDIT_PREFIX
