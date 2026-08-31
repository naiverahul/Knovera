"""INTAC open + menu dump. Run INSIDE the Windows VM, not on the Mac.

    pip install pywinauto
    python open_and_dump.py

Optional env:
    INTAC_COMPANY   default ORFLAX (INDIA) PVT. LTD.
    INTAC_USER      default admin
    INTAC_PASS      default admin
    INTAC_EXE       path to exe; else double-clicks Desktop\\CPR.lnk
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from pywinauto import Desktop
from pywinauto.application import Application
from pywinauto.keyboard import send_keys

COMPANY = os.environ.get("INTAC_COMPANY", "ORFLAX (INDIA) PVT. LTD.")
USER = os.environ.get("INTAC_USER", "admin")
PASSWORD = os.environ.get("INTAC_PASS", "admin")
TIMEOUT = 30


def wait_window(title_re: str, timeout: float = TIMEOUT):
    desk = Desktop(backend="uia")
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            w = desk.window(title_re=title_re)
            if w.exists(timeout=0.4):
                return w
        except Exception as exc:
            last = exc
        time.sleep(0.3)
    raise TimeoutError(f"no window matching {title_re!r} ({last})")


def launch() -> None:
    exe = os.environ.get("INTAC_EXE")
    if exe:
        Application(backend="uia").start(exe)
        return
    shortcut = Path.home() / "Desktop" / "CPR.lnk"
    if not shortcut.exists():
        # Windows sometimes names it CPR.lnk with a longer display name
        hits = list((Path.home() / "Desktop").glob("CPR*"))
        if not hits:
            raise FileNotFoundError("Desktop CPR shortcut missing; set INTAC_EXE")
        shortcut = hits[0]
    os.startfile(str(shortcut))  # type: ignore[attr-defined]


def dump_tree(win, path: Path) -> None:
    buf: list[str] = []
    old = sys.stdout
    sys.stdout = _ListWriter(buf)
    try:
        win.print_control_identifiers()
    finally:
        sys.stdout = old
    path.write_text("".join(buf), encoding="utf-8")
    print(f"wrote {path} ({len(buf)} lines)")


class _ListWriter:
    def __init__(self, buf: list[str]) -> None:
        self.buf = buf

    def write(self, s: str) -> int:
        self.buf.append(s)
        return len(s)

    def flush(self) -> None:
        return None


def dump_menus_win32(path: Path) -> None:
    """VB6 MDI menus: UIA descendants() walks the whole desktop. Use win32."""
    from pywinauto import Application as Win32App

    app = Win32App(backend="win32").connect(title_re=r".*INTAC Accounting.*")
    win = app.window(title_re=r".*INTAC Accounting.*")
    try:
        win.restore()
        win.maximize()
    except Exception:
        pass
    win.set_focus()
    lines = [f"# title={win.window_text()!r}", f"# class={win.class_name()!r}", ""]
    try:
        for item in win.menu().items():
            text = (item.text() or "").replace("&", "")
            if not text:
                continue
            lines.append(f"## {text}")
            try:
                for sub in item.sub_menu().items():
                    st = (sub.text() or "").replace("&", "")
                    if st == "-":
                        lines.append("  ---")
                    elif st:
                        lines.append(f"  - {st}")
                        try:
                            for sub2 in sub.sub_menu().items():
                                t2 = (sub2.text() or "").replace("&", "")
                                if t2 and t2 != "-":
                                    lines.append(f"    - {t2}")
                        except Exception:
                            pass
            except Exception as exc:
                lines.append(f"  ! {exc}")
            lines.append("")
    except Exception as exc:
        lines.append(f"! {exc}")
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {path}")


def main() -> None:
    out = Path.home() / "Desktop" / "intac-audit"
    out.mkdir(exist_ok=True)

    print("launch CPR / INTAC")
    launch()

    print("wait Select Company")
    company = wait_window(r".*Select Company.*")
    company.set_focus()
    dump_tree(company, out / "01-select-company.txt")

    print(f"pick company {COMPANY!r}")
    try:
        company.child_window(title=COMPANY, control_type="ListItem").click_input()
        time.sleep(0.2)
        company.child_window(title=COMPANY, control_type="ListItem").click_input()
    except Exception:
        send_keys("{HOME}{DOWN}{DOWN}")  # ORFLAX is 3rd in the clip

    print("login")
    try:
        edits = company.descendants(control_type="Edit")
        if len(edits) >= 2:
            edits[0].set_edit_text(USER)
            edits[1].set_edit_text(PASSWORD)
        else:
            send_keys(USER + "{TAB}" + PASSWORD)
    except Exception as exc:
        print("edit fill failed, typing", exc)
        send_keys(USER + "{TAB}" + PASSWORD)
    company.child_window(title="OK", control_type="Button").click_input()

    print("dismiss validation if it appears")
    try:
        dlg = wait_window(r".*INTAC Accounting.*", timeout=8)
        # "Database is being Validated..."
        if "Validat" in (dlg.window_text() or "") or dlg.child_window(
            title="OK", control_type="Button"
        ).exists(timeout=1):
            try:
                dlg.child_window(title="OK", control_type="Button").click_input()
            except Exception:
                send_keys("{ENTER}")
    except TimeoutError:
        pass

    print("wait main window")
    main_win = wait_window(r".*INTAC Accounting.*", timeout=20)
    # prefer the big MDI, not a leftover login
    end = time.time() + 15
    while time.time() < end:
        text = main_win.window_text() or ""
        if "RAJSONS" in text or "ORFLAX" in text or "R.C.C" in text:
            break
        time.sleep(0.4)
        main_win = Desktop(backend="uia").window(title_re=r".*INTAC Accounting.*")
    try:
        main_win.restore()
        main_win.maximize()
    except Exception:
        pass
    dump_tree(main_win, out / "02-main-window.txt")
    dump_menus_win32(out / "03-menus.txt")
    print("done. copy Desktop\\intac-audit\\*.txt back to the Mac chat")


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("run this inside the Windows VM")
    main()
