"""Minimal TOON encoder for uniform tabular payloads.

PyPI ``toon_format==0.1.0`` ships a stub (encode raises NotImplementedError).
The real encoder lives on GitHub. This codec covers the shapes we emit:
flat objects and lists of same-keyed row dicts — TOON's best case.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def _is_primitive(v: Any) -> bool:
    return v is None or isinstance(v, (bool, int, float, str, Decimal))


def _fmt(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s or "0"
    if isinstance(v, float):
        s = repr(v)
        return s
    if isinstance(v, int):
        return str(v)
    s = str(v)
    if s == "":
        return '""'
    needs_quote = (
        s[0].isspace()
        or s[-1].isspace()
        or any(ch in s for ch in ':",[]{}\\')
        or "\n" in s
        or s in {"true", "false", "null"}
    )
    if needs_quote:
        esc = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{esc}"'
    return s


def _uniform_keys(rows: list[dict]) -> list[str] | None:
    if not rows:
        return []
    keys = list(rows[0].keys())
    keyset = set(keys)
    for row in rows[1:]:
        if set(row.keys()) != keyset or not all(_is_primitive(v) or isinstance(v, list) for v in row.values()):
            # nested non-primitives → not tabular
            if any(isinstance(v, (dict, list)) for v in row.values()):
                return None
            if set(row.keys()) != keyset:
                return None
    for row in rows:
        if any(isinstance(v, (dict, list)) for v in row.values()):
            return None
    return keys


def _encode_tabular(key: str, rows: list[dict], keys: list[str], indent: int, lines: list[str]) -> None:
    pad = " " * indent
    lines.append(f"{pad}{key}[{len(rows)}]{{{','.join(keys)}}}:")
    row_pad = " " * (indent + 2)
    for row in rows:
        lines.append(row_pad + ",".join(_fmt(row.get(k)) for k in keys))


def _encode_value(key: str | None, value: Any, indent: int, lines: list[str]) -> None:
    pad = " " * indent
    prefix = f"{pad}{key}: " if key is not None else pad

    if _is_primitive(value):
        if key is None:
            lines.append(pad + _fmt(value))
        else:
            lines.append(f"{pad}{key}: {_fmt(value)}")
        return

    if isinstance(value, list):
        if not value:
            lines.append(f"{pad}{key}[0]:")
            return
        if all(_is_primitive(v) for v in value):
            lines.append(f"{pad}{key}[{len(value)}]: {','.join(_fmt(v) for v in value)}")
            return
        if all(isinstance(v, dict) for v in value):
            keys = _uniform_keys(value)
            if keys is not None:
                _encode_tabular(key or "items", value, keys, indent, lines)
                return
        lines.append(f"{pad}{key}[{len(value)}]:")
        for item in value:
            if isinstance(item, dict):
                _encode_object(item, indent + 2, lines, as_list_item=True)
            else:
                lines.append((" " * (indent + 2)) + _fmt(item))
        return

    if isinstance(value, dict):
        if key is not None:
            lines.append(f"{pad}{key}:")
            _encode_object(value, indent + 2, lines)
        else:
            _encode_object(value, indent, lines)
        return

    lines.append(prefix + _fmt(value))


def _encode_object(obj: dict, indent: int, lines: list[str], *, as_list_item: bool = False) -> None:
    if as_list_item:
        # list of non-uniform objects: emit as indented key blocks under "-"
        pad = " " * indent
        lines.append(f"{pad}-")
        indent = indent + 2
    for k, v in obj.items():
        _encode_value(str(k), v, indent, lines)


def encode(data: Any) -> str:
    """Encode JSON-serializable data to TOON text."""
    lines: list[str] = []
    if isinstance(data, dict):
        _encode_object(data, 0, lines)
    elif isinstance(data, list):
        _encode_value("items", data, 0, lines)
    else:
        lines.append(_fmt(data))
    return "\n".join(lines).rstrip() + ("\n" if lines else "")


# Alias matching the public API shape callers expect (`toon.encode`).
toon_encode = encode
