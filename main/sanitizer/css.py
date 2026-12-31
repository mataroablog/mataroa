"""Filter CSS declarations in style attributes without evaluating their values.

Mataroa adapted the property filter from Bleach and token handling from
tinycss2. See LICENSE and LICENSE.tinycss2.
"""

import re
from string import ascii_letters, digits, hexdigits

from main import denylist

# Bleach allowed these inline SVG properties in addition to our CSS list.
SVG_PROPERTIES = {
    "fill",
    "fill-opacity",
    "fill-rule",
    "stroke",
    "stroke-width",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-opacity",
}
_ALLOWED = frozenset(denylist.ALLOWED_CSS_STYLES) | SVG_PROPERTIES
_SPACE = re.compile(r"[ \t\n]+")
_NUMBER = re.compile(r"[+-]?(?:[0-9]*\.)?[0-9]+(?:[Ee][+-]?[0-9]+)?")
_HEX = re.compile(r"[0-9a-fA-F]{1,6}")
_NAME_START = re.compile(r"-?(?:[a-zA-Z_]|[^\x00-\x7f]|\\(?!\n))|--")
_NAME_CHARS = ascii_letters + digits + "-_"
_STRING_ESCAPES = str.maketrans(
    {'"': r"\"", "\\": r"\\", "\n": "\\A ", "\r": "\\D ", "\f": "\\C "}
)
_URL_ESCAPES = str.maketrans(
    {
        **{ch: "\\" + ch for ch in "'\"\\ ()"},
        "\t": "\\9 ",
        "\n": "\\A ",
        "\r": "\\D ",
        "\f": "\\C ",
    }
)
_TRIVIA = {"space", "comment"}
_CLOSE = {"(": ")", "function": ")", "[": "]", "{": "}"}


def _escape(css, pos):
    """Read one escape after a backslash, including optional hex padding."""
    if match := _HEX.match(css, pos):
        value = int(match[0], 16)
        pos = match.end()
        if pos < len(css) and css[pos] in " \t\n":
            pos += 1
        return (chr(value) if 0 < value <= 0x10FFFF else "\ufffd"), pos
    if pos == len(css):
        return "\ufffd", pos
    return css[pos], pos + 1


def _name(css, pos, *, identifier=True):
    """Canonicalise escapes without turning escaped punctuation into syntax."""
    result = []
    while pos < len(css):
        ch = css[pos]
        if ch == "\\" and not css.startswith("\\\n", pos):
            ch, pos = _escape(css, pos + 1)
        elif ch in _NAME_CHARS or ord(ch) >= 128:
            pos += 1
        else:
            break
        if ch in "\n\r\f" or (
            identifier and ch in digits and (not result or result == ["-"])
        ):
            result.append(f"\\{ord(ch):X} ")
        elif ch in _NAME_CHARS or ord(ch) >= 128:
            result.append(ch)
        else:
            result.append("\\" + ch)
    name = "".join(result)
    return (r"\-" if identifier and name == "-" else name), pos


def _string(css, pos):
    quote = css[pos]
    pos += 1
    chars = []
    while pos < len(css):
        ch = css[pos]
        if ch == quote:
            return (
                "string",
                '"' + "".join(chars).translate(_STRING_ESCAPES) + '"',
            ), pos + 1
        if ch == "\n":
            return ("bad-string", '"[bad string]\n'), pos
        pos += 1
        if ch == "\\":
            if pos == len(css):
                break
            if css[pos] == "\n":
                pos += 1
                continue
            ch, pos = _escape(css, pos)
        chars.append(ch)
    return ("open-string", '"' + "".join(chars).translate(_STRING_ESCAPES)), pos


def _url(css, pos):
    """Read an unquoted URL as one token, including any semicolons."""
    chars = []
    while pos < len(css):
        ch = css[pos]
        if ch == ")":
            return "url(" + "".join(chars).translate(_URL_ESCAPES) + ")", pos + 1
        if space := _SPACE.match(css, pos):
            pos = space.end()
            if pos == len(css) or css[pos] == ")":
                continue
        elif ch == "\\" and not css.startswith("\\\n", pos):
            ch, pos = _escape(css, pos + 1)
            chars.append(ch)
            continue
        elif ch not in "\"'(\x7f" and ord(ch) >= 32:
            chars.append(ch)
            pos += 1
            continue
        # Discard malformed URLs through their closing delimiter.
        while pos < len(css) and css[pos] != ")":
            pos += 2 if css.startswith(r"\)", pos) else 1
        return "url([bad url])", min(pos + 1, len(css))
    return "url(" + "".join(chars).translate(_URL_ESCAPES), pos


def _unicode_range(css, pos):
    """Expand wildcard ranges and normalise hexadecimal spelling."""
    start = pos
    while pos < min(start + 6, len(css)) and css[pos] in hexdigits:
        pos += 1
    while pos < min(start + 6, len(css)) and css[pos] == "?":
        pos += 1
    raw = css[start:pos]
    low, high = int(raw.replace("?", "0"), 16), int(raw.replace("?", "F"), 16)
    if (
        "?" not in raw
        and css.startswith("-", pos)
        and (end := _HEX.match(css, pos + 1))
    ):
        high, pos = int(end[0], 16), end.end()
    return f"U+{low:X}" + (f"-{high:X}" if high != low else ""), pos


def _tokens(css):
    """Yield a token kind and the spelling to emit for each component."""
    pos = 0
    while pos < len(css):
        ch = css[pos]
        if space := _SPACE.match(css, pos):
            yield "space", space[0]
            pos = space.end()
        elif css.startswith("/*", pos):
            end = css.find("*/", pos + 2)
            if end == -1:
                yield "comment", css[pos:] + "*/"
                return
            yield "comment", css[pos : end + 2]
            pos = end + 2
        elif ch in "\"'":
            token, pos = _string(css, pos)
            yield token
        elif (
            css.startswith(("U+", "u+"), pos)
            and pos + 2 < len(css)
            and css[pos + 2] in hexdigits + "?"
        ):
            text, pos = _unicode_range(css, pos + 2)
            yield "range", text
        elif css.startswith(("-->", "<!--"), pos):
            literal = "-->" if ch == "-" else "<!--"
            yield literal, literal
            pos += len(literal)
        elif number := _NUMBER.match(css, pos):
            pos = number.end()
            if _NAME_START.match(css, pos):
                unit, pos = _name(css, pos)
                if unit in ("e", "E") or unit.startswith(("e-", "E-")):
                    unit = "\\65 " + unit[1:]
                yield "dimension", number[0] + unit
            elif css.startswith("%", pos):
                yield "percentage", number[0] + "%"
                pos += 1
            else:
                yield "number", number[0]
        elif _NAME_START.match(css, pos):
            name, pos = _name(css, pos)
            if not css.startswith("(", pos):
                yield "ident", name
                continue
            pos += 1
            if name.lower() == "url":
                space = _SPACE.match(css, pos)
                start = space.end() if space else pos
                if not css.startswith(("'", '"'), start):
                    text, pos = _url(css, start)
                    yield "url", text
                    continue
            yield "function", name + "("
        elif ch == "@" and _NAME_START.match(css, pos + 1):
            name, pos = _name(css, pos + 1)
            yield "at", "@" + name
        elif ch == "#":
            pos += 1
            name, pos = _name(css, pos, identifier=bool(_NAME_START.match(css, pos)))
            yield ("hash" if name else "#"), "#" + name
        else:
            pos += 1
            if (ch in "~|^$*" and css.startswith("=", pos)) or (
                ch == "|" and css.startswith("|", pos)
            ):
                ch += css[pos]
                pos += 1
            yield ch, ch


def _separator(left, right):
    """Separate tokens that would otherwise merge, e.g. adjacent dimensions."""
    if left in {"ident", "at", "hash", "dimension", "#", "-", "number"} and right in {
        "ident",
        "function",
        "url",
        "number",
        "percentage",
        "dimension",
        "range",
    }:
        return "/**/"
    if left in {"ident", "at", "hash", "dimension"} and right in {"-", "-->"}:
        return "/**/"
    if left in {"range", ".", "+"} and right in {"number", "percentage", "dimension"}:
        return "/**/"
    if left == "@" and right in {"ident", "function", "url", "range", "-"}:
        return "/**/"
    if left == "range" and right in {"ident", "function", "?"}:
        return "/**/"
    return ""


def _components(css):
    """Group nested values iteratively. Only top-level semicolons end declarations."""
    stack = []
    parts = []
    previous = None
    for kind, text in _tokens(css):
        if stack and kind == _CLOSE[stack[-1]]:
            opening = stack.pop()
            parts.append(text)
            if not stack:
                yield opening, "".join(parts)
                parts.clear()
            previous = None
            continue
        if kind in _CLOSE:
            stack.append(kind)
        if stack:
            parts.extend((_separator(previous, kind), text))
            previous = None if kind in _CLOSE else kind
        else:
            yield kind, text
    if stack:
        # Close unfinished blocks unless an open string consumes the closing text.
        for kind in reversed(stack):
            if kind != "function" or previous != "open-string":
                parts.append(_CLOSE[kind])
                previous = None
        yield stack[0], "".join(parts)


def _value(tokens):
    """Consume a single declaration value and normalise a final !important."""
    parts = []
    previous = None
    priority = None
    important = False
    significant = False
    for kind, text in tokens:
        if kind == ";":
            break
        if kind == "!" and priority is None:
            priority = len(parts)
        elif (
            priority is not None
            and not important
            and kind == "ident"
            and text.lower() == "important"
        ):
            important = True
        elif kind not in _TRIVIA:
            if kind == "{" and significant:
                return None
            significant = True
            priority = None
            important = False
        parts.extend((_separator(previous, kind), text))
        previous = kind
    if important:
        parts[priority:] = ["!important"]
    return "".join(parts)


def clean_style(style):
    """Keep allowed declarations, preserving their spacing and comments.

    Compare ASCII names only. Unicode lowercasing would turn a Kelvin sign
    into a valid ASCII k in a property such as background.
    """
    css = (
        style.replace("\0", "\ufffd")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\f", "\n")
    )
    tokens = _components(css)
    output = []
    previous = None
    for kind, text in tokens:
        if kind in _TRIVIA:
            if output and previous != kind:
                output.append(text)
                previous = kind
            continue
        if kind == ";":
            continue
        if kind == "at":
            for item, _ in tokens:
                if item in (";", "{"):
                    break
            continue
        if kind == "ident" and text.isascii() and text.lower() in _ALLOWED:
            colon = next((k for k, _ in tokens if k not in _TRIVIA), None)
            if colon == ";":
                continue
            if colon == ":":
                value = _value(tokens)
                if value is not None:
                    output.append(f"{text}:{value};")
                    previous = "declaration"
                    continue
        # Drop an invalid or unsupported declaration as a whole.
        for item, _ in tokens:
            if item == ";":
                break
    return "".join(output).strip()
