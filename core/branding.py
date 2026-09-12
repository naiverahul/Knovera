"""Single source for the Knovera credit text stamped on generated output.

The print watermark and its credit line live in
`core/templates/core/_print_credit.html`; anything that is not HTML (CSV,
Excel) uses the string below so the wording never drifts between formats.
"""

CREDIT_LINE = "Made Using Knovera AI"
