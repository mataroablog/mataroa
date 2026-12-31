# Adapted by Mataroa from Bleach 6.4.0 (Apache 2.0). See LICENSE.
"""Keep entity spelling in HTML and decode character references for URL checks."""

import string
from html.entities import html5

from main.vendor.html5lib.serializer import HTMLSerializer

# Text rendering historically recognises prefixes too. Attribute and URL
# handling additionally require a lookup of the actual entity.
ENTITY_PREFIXES = frozenset(name[:i] for name in html5 for i in range(1, len(name) + 1))


def convert_entity(value):
    """Return a character for a named or numeric reference, if recognised."""
    if not value.startswith("#"):
        return html5.get(value)
    if value.startswith(("#x", "#X")):
        number, base = value[2:], 16
    else:
        number, base = value[1:], 10
    if number:
        code_point = int(number, base)
        if 0 < code_point < 0x110000:
            return chr(code_point)
    return None


def convert_entities(text):
    """Decode references for comparison only, preserving ambiguous ampersands."""
    if "&" not in text:
        return text
    result = []
    for part in next_possible_entity(text):
        entity = match_entity(part) if part.startswith("&") else None
        if entity:
            converted = convert_entity(entity)
            if converted is not None:
                result.append(converted)
                part = part[len(entity) + 2 :]
        result.append(part)
    return "".join(result)


def match_entity(part):
    """Return the entity name without delimiters, or None for a bare ampersand."""
    if not part.startswith("&#"):
        name, end, _ = part[1:].partition(";")
        return name if end and name in ENTITY_PREFIXES else None

    # Numeric references may be decimal or hexadecimal. Keep the original
    # tokenizer's recovery when a stray character precedes the semicolon.
    is_hex = part.startswith(("&#x", "&#X"))
    digits = string.hexdigits if is_hex else string.digits
    index = 3 if is_hex else 2
    while index < len(part) and part[index] in digits:
        index += 1
    end = index
    if index < len(part) and part[index] not in "<&=;" + string.whitespace:
        end += 1
    if part.startswith(";", end):
        return part[1:index]
    return None


def next_possible_entity(text):
    """Split before each ampersand, keeping it with the following text."""
    first, *parts = text.split("&")
    yield first
    for part in parts:
        yield "&" + part


def extract_entities(token):
    """Preserve HTML entities when serialising text with entity parsing disabled."""
    data = token["data"]
    if "&" not in data:
        yield token
        return

    for part in next_possible_entity(data):
        if not part:
            continue
        entity = match_entity(part) if part.startswith("&") else None
        if entity is not None:
            if entity == "amp":
                # Keep ampersands as text so the serialiser escapes them once.
                yield {"type": "Characters", "data": "&"}
            else:
                yield {"type": "Entity", "name": entity}
            part = part[len(entity) + 2 :]
        if part:
            yield {"type": "Characters", "data": part}


class Serializer(HTMLSerializer):
    """Avoid double escaping HTML entities in attributes."""

    @staticmethod
    def escape_base_amp(stoken):
        """Undo automatic ampersand escaping, then escape only bare ampersands."""
        for part in next_possible_entity(stoken.replace("&amp;", "&")):
            entity = match_entity(part) if part.startswith("&") else None
            if entity and convert_entity(entity) is not None:
                yield f"&{entity};"
                yield part[len(entity) + 2 :]
            else:
                yield part.replace("&", "&amp;")

    def serialize(self, treewalker):
        """Restore entity spelling in double-quoted attribute values."""
        in_tag = False
        after_equals = False

        for stoken in super().serialize(treewalker):
            if in_tag:
                if stoken == ">":
                    in_tag = False

                elif after_equals:
                    if stoken != '"':
                        yield from self.escape_base_amp(stoken)

                        after_equals = False
                        continue

                elif stoken == "=":
                    after_equals = True

                yield stoken
            else:
                if stoken.startswith("<"):
                    in_tag = True
                yield stoken
