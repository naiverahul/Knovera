"""Dump INTAC menus while it is ALREADY logged in. Run in Windows.

    python dump_open.py

Uses win32 (VB6 / ThunderRT6). Do not use this on the Mac.
"""
from __future__ import annotations

import sys
from pathlib import Path

from pywinauto import Application


def menu_lines(menu, indent: int = 0) -> list[str]:
    out: list[str] = []
    try:
        items = menu.items()
    except Exception as exc:
        return [f"{'  ' * indent}! {exc}"]
    for item in items:
        text = (item.text() or "").replace("&", "")
        if not text or text == "-":
            if text == "-":
                out.append(f"{'  ' * indent}---")
            continue
        out.append(f"{'  ' * indent}- {text}")
        try:
            sub = item.sub_menu()
        except Exception:
            sub = None
        if sub is not None:
            out.extend(menu_lines(sub, indent + 1))
    return out


def main() -> None:
    if os_name_check():
        return
    out = Path.home() / "Desktop" / "intac-audit"
    out.mkdir(exist_ok=True)

    app = Application(backend="win32").connect(title_re=r".*INTAC Accounting.*")
    win = app.window(title_re=r".*INTAC Accounting.*")
    try:
        win.restore()
    except Exception:
        pass
    try:
        win.maximize()
    except Exception:
        pass
    win.set_focus()

    title = win.window_text()
    class_name = win.class_name()
    lines = [
        f"# title={title!r}",
        f"# class={class_name!r}",
        "",
        "# menus",
    ]
    try:
        lines.extend(menu_lines(win.menu()))
    except Exception as exc:
        lines.append(f"! menu() failed: {exc}")

    lines.append("")
    lines.append("# children (win32)")
    try:
        for c in win.children():
            t = (c.window_text() or "").strip()
            lines.append(f"- {c.class_name()!r} {t!r}")
    except Exception as exc:
        lines.append(f"! {exc}")

    path = out / "04-menus-win32.txt"
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {path}")
    print("\n".join(lines[:80]))
    if len(lines) > 80:
        print(f"... {len(lines) - 80} more lines")


def os_name_check() -> bool:
    import os

    if os.name != "nt":
        print("run this inside the Windows VM")
        return True
    return False


if __name__ == "__main__":
    sys.exit(main() or 0)
