"""Load NAME=value lines from a .env file into os.environ, without overriding the real environment."""
from __future__ import annotations

import os
import re
from pathlib import Path

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}


def load_env_file(path: str | os.PathLike[str] = ".env") -> list[str]:
    """Set each variable from `path` that is not already set; return the names set (never values).

    Accepts `NAME=value`, `NAME = value`, `export NAME=value`, single or double quoted values,
    `# comments`, blank lines and trailing ` # comments` after unquoted values. Lines that don't
    parse are skipped. If a name appears twice, the last line wins. A missing file sets nothing.
    """
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    values: dict[str, str] = {}
    for line in text.splitlines():
        parsed = _parse_line(line)
        if parsed:
            values[parsed[0]] = parsed[1]
    names = [name for name in values if name not in os.environ]
    for name in names:
        os.environ[name] = values[name]
    return names


def _parse_line(line: str) -> tuple[str, str] | None:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if re.match(r"export\s", line):
        line = line[len("export"):].lstrip()
    name, sep, value = line.partition("=")
    name = name.strip()
    if not sep or not _NAME.match(name):
        return None
    return name, _parse_value(value.strip())


def _parse_value(value: str) -> str:
    if value[:1] == "'":
        end = value.find("'", 1)
        if end > 0:
            return value[1:end]
    elif value[:1] == '"':
        out, i = [], 1
        while i < len(value):
            ch = value[i]
            if ch == "\\" and i + 1 < len(value):
                nxt = value[i + 1]
                out.append(_ESCAPES.get(nxt, "\\" + nxt))
                i += 2
                continue
            if ch == '"':
                return "".join(out)
            out.append(ch)
            i += 1
    # unquoted (or an unclosed quote, taken literally): drop a trailing " # comment"
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()
