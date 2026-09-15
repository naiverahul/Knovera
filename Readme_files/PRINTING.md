# Printing and PDF

One pipeline serves every printable page, so any document that leaves the app —
voucher, slip, invoice, report, list — carries the same paper layout, the faint
YTNA AI watermark and the `Made Using YTNA AI for <company>` credit line.

## How it works

| Piece | File | Job |
| --- | --- | --- |
| Watermark + credit + default paper margin | `core/templates/core/_print_credit.html` | Print-only CSS and markup. Included once in `core/base.html`, so all templates that extend it are covered. Also rewrites Print buttons to open the PDF in a new tab. |
| Logo mark | `core/static/core/icons/knovera-ai-mark.svg` | Vector node graph (brain mark), `currentColor`, thin strokes. |
| PDF engine | `core/pdf.py` | One Chromium (Playwright) in a worker thread for the process lifetime. Converts a rendered page with print media emulated. |
| Request hook | `core.middleware.PdfRenderMiddleware` | Turns any HTML page into a PDF when `?format=pdf` is present; appends the credit row to CSV exports. |
| Credit text | `core/branding.py` | Single source of the wording for non-HTML output. |
| Excel footer | `core/expense_excel.py` | Credit set as the sheet print footer, never as a data cell. |
| Guards | `core/tests_print_pdf.py` | Fails if a printable template skips the watermark, if `?format=pdf` stops returning PDF, or if branding leaks into machine formats. |

## URLs

- `?format=pdf` — page as an inline PDF. The browser's PDF viewer handles printing.
- `?format=pdf&landscape=1` — A4 landscape. Useful for the widest reports.

Content wider than the sheet is scaled down to fit instead of spilling sideways
onto extra pages. Pages that must run edge-to-edge (the bill sheet, via
`billsheet.css`) keep their own `@page` rule, and everything else gets a 10mm
margin.

## What stays untouched

- e-invoice / GST JSON and every other JSON response: no credit, no watermark,
  byte-exact for the portal.
- Excel data cells: credit lives in the print footer only.

## Operations

- Engine install (every box, after `pip install`):
  `./.venv/bin/python -m playwright install chromium`
  then `sudo ./.venv/bin/python -m playwright install-deps chromium`.
  Missing browser binary → Print falls back to HTML with
  “Could not build the PDF.” `pip install` is not enough. Also in
  [deploy.md](deploy.md) step C.
- `PDF_TIMEOUT_SECONDS` (env `STOCKFLOW_PDF_TIMEOUT`, default 60) caps a single
  conversion. On timeout or engine failure the page falls back to plain HTML with
  a message, so printing never hard-fails.
- Typical conversion is 200–300ms after the first request warms the browser.

## Demo files

`./.venv/bin/python manage.py shell < scripts/render_print_demo.py` writes sample
PDFs to `.print-demo/` (git-ignored) straight from the live pipeline.
