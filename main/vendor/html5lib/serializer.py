"""Serialise html5lib tokens as Unicode for Mataroa."""

from html.entities import html5
from xml.sax.saxutils import escape

from .constants import booleanAttributes


class HTMLSerializer(object):
    def __init__(self, *, escape_lt_in_attrs=False):
        self.escape_lt_in_attrs = escape_lt_in_attrs
        self.errors = []
        self.strict = False

    def serialize(self, treewalker):
        self.errors = []

        for token in treewalker:
            type = token["type"]
            if type == "Doctype":
                doctype = "<!DOCTYPE %s" % token["name"]

                if token["publicId"]:
                    doctype += ' PUBLIC "%s"' % token["publicId"]
                elif token["systemId"]:
                    doctype += " SYSTEM"
                if token["systemId"]:
                    if token["systemId"].find('"') >= 0:
                        if token["systemId"].find("'") >= 0:
                            self.serializeError(
                                "System identifier contains both single and double quote characters"
                            )
                        quote_char = "'"
                    else:
                        quote_char = '"'
                    doctype += " %s%s%s" % (quote_char, token["systemId"], quote_char)

                doctype += ">"
                yield doctype

            elif type in ("Characters", "SpaceCharacters"):
                if type == "SpaceCharacters":
                    yield token["data"]
                else:
                    yield escape(token["data"])

            elif type in ("StartTag", "EmptyTag"):
                name = token["name"]
                yield "<%s" % name
                for (_, attr), value in token["data"].items():
                    yield " "
                    yield attr
                    if attr in booleanAttributes.get(
                        name, ()
                    ) or attr in booleanAttributes.get("", ()):
                        continue
                    yield "="
                    value = value.replace("&", "&amp;")
                    if self.escape_lt_in_attrs:
                        value = value.replace("<", "&lt;")
                    quote = "'" if '"' in value and "'" not in value else '"'
                    yield quote
                    yield value.replace('"', "&quot;") if quote == '"' else value
                    yield quote
                yield ">"

            elif type == "EndTag":
                name = token["name"]
                yield "</%s>" % name

            elif type == "Comment":
                data = token["data"]
                if data.find("--") >= 0:
                    self.serializeError("Comment contains --")
                yield "<!--%s-->" % token["data"]

            elif type == "Entity":
                name = token["name"]
                key = name + ";"
                if key not in html5:
                    self.serializeError("Entity %s not recognized" % name)
                yield "&%s;" % name

            else:
                self.serializeError(token["data"])

    def render(self, treewalker):
        return "".join(self.serialize(treewalker))

    def serializeError(self, data="XXX ERROR MESSAGE NEEDED"):
        # XXX The idea is to make data mandatory.
        self.errors.append(data)
        if self.strict:
            raise SerializeError


class SerializeError(Exception):
    """Error in serialized tree"""

    pass
