"""HTML to PDF conversion for every printable page.

One Chromium instance lives in a dedicated worker thread for the process
lifetime, so a request pays page-render cost only (~200ms) instead of browser
startup (~1.8s). The sync Playwright API refuses to run in a thread that owns
an event loop, which the worker thread never does.

Pages are converted with print media emulated, so the same @media print rules
the browser obeys — including the Knovera watermark and credit line — end up in
the PDF.
"""

import logging
import queue
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders

log = logging.getLogger(__name__)

PX_PER_MM = 96 / 25.4
A4_WIDTH_MM = 210
A4_HEIGHT_MM = 297
DEFAULT_MARGIN_MM = 10


# Widest visible content edge. Off-canvas staging blocks (the bill sheet parks a
# copy of the voucher body at left:-10000px) and the fixed watermark must not
# count, or every page would be scaled down to nothing.
CONTENT_WIDTH_JS = """() => {
  let right = 0;
  for (const el of document.body.querySelectorAll("*")) {
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") continue;
    if (style.position === "fixed") continue;
    const box = el.getBoundingClientRect();
    if (box.left < 0 || box.width === 0) continue;
    right = Math.max(right, box.right);
  }
  return right || document.documentElement.scrollWidth;
}"""


class PdfError(RuntimeError):
    """Conversion failed. Callers fall back to serving the HTML page."""


@dataclass(frozen=True)
class PdfOptions:
    landscape: bool = False

    @property
    def page_width_px(self) -> int:
        width_mm = A4_HEIGHT_MM if self.landscape else A4_WIDTH_MM
        return round(width_mm * PX_PER_MM)

    @property
    def page_height_px(self) -> int:
        height_mm = A4_WIDTH_MM if self.landscape else A4_HEIGHT_MM
        return round(height_mm * PX_PER_MM)


def _local_asset_url(url: str) -> str:
    """Map a /static/ or /media/ URL to a file:// URL Chromium can read offline."""
    static_url = (settings.STATIC_URL or "/static/").rstrip("/") + "/"
    media_url = (getattr(settings, "MEDIA_URL", "") or "/media/").rstrip("/") + "/"
    if url.startswith(static_url):
        rel = url[len(static_url):].split("?")[0]
        found = finders.find(rel)
        if found is None and getattr(settings, "STATIC_ROOT", None):
            candidate = Path(settings.STATIC_ROOT) / rel
            found = str(candidate) if candidate.exists() else None
        if found:
            return Path(found).as_uri()
    elif media_url and url.startswith(media_url) and getattr(settings, "MEDIA_ROOT", None):
        candidate = Path(settings.MEDIA_ROOT) / url[len(media_url):].split("?")[0]
        if candidate.exists():
            return candidate.as_uri()
    return url


def inline_asset_paths(html: str) -> str:
    """Rewrite asset URLs so conversion never needs a second HTTP round trip."""
    return re.sub(
        r'(src|href)="(/[^"]+)"',
        lambda m: f'{m.group(1)}="{_local_asset_url(m.group(2))}"',
        html,
    )


class _Worker:
    """Owns the Chromium process and serializes conversions through a queue."""

    def __init__(self):
        self._jobs = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()

    def _ensure_thread(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="pdf-worker", daemon=True,
                )
                self._thread.start()

    def _run(self):
        browser = None
        playwright = None
        while True:
            html, options, result = self._jobs.get()
            if browser is None:
                try:
                    from playwright.sync_api import sync_playwright

                    playwright = sync_playwright().start()
                    browser = playwright.chromium.launch(args=["--disable-dev-shm-usage"])
                except Exception as exc:  # missing package/browser must fail fast
                    if playwright is not None:
                        try:
                            playwright.stop()
                        except Exception:
                            log.exception("Failed to stop Playwright after browser startup error")
                    playwright = None
                    browser = None
                    result.put(("error", exc))
                    continue
            try:
                result.put(("ok", _render(browser, html, options)))
            except Exception as exc:  # noqa: BLE001 — reported to caller
                result.put(("error", exc))

    def convert(self, html: str, options: PdfOptions) -> bytes:
        self._ensure_thread()
        result = queue.Queue(maxsize=1)
        self._jobs.put((html, options, result))
        timeout = getattr(settings, "PDF_TIMEOUT_SECONDS", 60)
        try:
            state, payload = result.get(timeout=timeout)
        except queue.Empty:
            raise PdfError(f"PDF conversion timed out after {timeout}s") from None
        if state == "error":
            raise PdfError(str(payload)) from payload
        return payload


def _render(browser, html: str, options: PdfOptions) -> bytes:
    page = browser.new_page()
    # Served from a real file:// document, not set_content: pages like the bill
    # sheet build their layout from an external script, and Chromium refuses to
    # load file:// subresources into an about:blank document.
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "page.html"
        source.write_text(html, encoding="utf-8")
        return _render_page(page, source.as_uri(), options)


def _render_page(page, url: str, options: PdfOptions) -> bytes:
    try:
        page.emulate_media(media="print")
        # Measuring at paper width, not the default 1280px viewport, keeps the
        # scale honest: only content genuinely wider than the sheet shrinks.
        page.set_viewport_size({"width": options.page_width_px, "height": options.page_height_px})
        page.goto(url, wait_until="load")
        page.wait_for_timeout(150)  # lets layout scripts finish their first paint
        content_width = page.evaluate(CONTENT_WIDTH_JS)
        scale = 1.0
        if content_width:
            scale = max(0.3, round(min(1.0, options.page_width_px / content_width), 3))
        # Margins come from CSS (@page), so a sheet can still run edge-to-edge.
        return page.pdf(
            format="A4",
            landscape=options.landscape,
            print_background=True,
            prefer_css_page_size=True,
            scale=scale,
            margin={"top": "0", "bottom": "0", "left": "0", "right": "0"},
        )
    finally:
        page.close()


_worker = _Worker()


def html_to_pdf(html: str, options: PdfOptions | None = None) -> bytes:
    """Convert a rendered page to PDF bytes. Raises PdfError on failure."""
    return _worker.convert(inline_asset_paths(html), options or PdfOptions())
