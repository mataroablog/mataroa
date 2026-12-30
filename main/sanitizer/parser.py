# Adapted by Mataroa from Bleach 6.4.0 (Apache 2.0). See LICENSE.
"""Parse Markdown-generated fragments and retain the spelling of rejected tags."""

from main.vendor.html5lib._tokenizer import HTMLTokenizer
from main.vendor.html5lib.constants import tagTokenTypes, tokenTypes
from main.vendor.html5lib.html5parser import HTMLParser
from main.vendor.html5lib.treewalkers import TreeWalker

BLOCK_TAGS = frozenset(
    [
        "address",
        "article",
        "aside",
        "blockquote",
        "details",
        "dialog",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hgroup",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "ul",
    ]
)


class InputStreamWithMemory:
    """Remember the original spelling from the most recent opening angle bracket."""

    def __init__(self, inner_stream):
        self._inner_stream = inner_stream
        self.position = self._inner_stream.position
        self._buffer = []

    @property
    def errors(self):
        return self._inner_stream.errors

    def char(self):
        c = self._inner_stream.char()
        # char() can return None if EOF, so ignore that
        if c:
            self._buffer.append(c)
        return c

    def charsUntil(self, characters, opposite=False):
        chars = self._inner_stream.charsUntil(characters, opposite=opposite)
        self._buffer.extend(chars)
        return chars

    def unget(self, char):
        if self._buffer:
            self._buffer.pop()
        return self._inner_stream.unget(char)

    def get_tag(self):
        return "".join(self._buffer)

    def start_tag(self):
        self._buffer = ["<"]


class FragmentTokenizer(HTMLTokenizer):
    """Preserve literal markup and recover text from incomplete HTML."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # Wrap the stream with one that remembers the history
        self.stream = InputStreamWithMemory(self.stream)

        # Remember the last token emitted; needed for block element spacing
        self.emitted_last_token = None

    def __iter__(self):
        # The token after a parse error tells us how to recover the input.
        error = None
        for token in super().__iter__():
            kind = token["type"]
            if error is None:
                if kind == tokenTypes["ParseError"]:
                    error = token
                else:
                    yield token
                continue

            reason = error["data"]
            if (
                reason == "invalid-character-in-attribute-name"
                and kind in tagTokenTypes
                and token.get("data")
            ):
                token["data"] = {
                    name: value
                    for name, value in token["data"].items()
                    if '"' not in name and "'" not in name and "<" not in name
                }
            elif (
                reason
                in (
                    "invalid-character-in-attribute-name",
                    "invalid-character-after-attribute-name",
                )
                and kind == tokenTypes["Characters"]
                and " " in token.get("data", "")
            ):
                # A second tag can follow an incomplete one. Reparse it
                # with the pending error so the same checks still apply.
                head, rest = token["data"].split(" ", 1)
                if rest.lstrip().startswith("<"):
                    token["data"] = head + " "
                    yield token
                    for char in reversed(rest):
                        self.stream.unget(char)
                else:
                    yield token
                continue
            elif (
                reason == "expected-closing-tag-but-got-char"
                and token["data"].lower().strip() not in self.parser.tags
            ):
                # Prevent malformed closing tags from disappearing as comments.
                token["data"] = self.stream.get_tag()
                token["type"] = tokenTypes["Characters"]
            else:
                yield error
                if kind == tokenTypes["ParseError"]:
                    error = token
                    continue
            error = None
            yield token

        if error:
            # An unfinished tag at the end of a fragment is literal text.
            if error["data"] in (
                "eof-in-tag-name",
                "duplicate-attribute",
                "eof-in-attribute-name",
                "eof-in-attribute-value-no-quotes",
                "expected-end-of-tag-but-got-eof",
            ):
                yield {"type": tokenTypes["Characters"], "data": self.stream.get_tag()}
            else:
                yield error

    def tagOpenState(self):
        self.stream.start_tag()
        return super().tagOpenState()

    def emitCurrentToken(self):
        token = self.currentToken
        if (
            token["type"] not in tagTokenTypes
            or token["name"].lower() in self.parser.tags
        ):
            self.emitted_last_token = token
            super().emitCurrentToken()
            return

        if not self.parser.strip:
            data = self.stream.get_tag()
        elif (
            self.emitted_last_token
            and token["type"] == tokenTypes["StartTag"]
            and token["name"].lower() in BLOCK_TAGS
        ):
            # Preserve paragraph breaks when stripping block markup.
            data = "\n"
        else:
            data = ""
        self.currentToken = self.emitted_last_token = {
            "type": tokenTypes["Characters"],
            "data": data,
        }
        self.tokenQueue.append(self.currentToken)
        self.state = self.dataState


class FragmentParser(HTMLParser):
    def __init__(self, tags, strip):
        self.tags = tags
        self.strip = strip
        super().__init__(namespaceHTMLElements=False)

    def parse(self, html):
        """Parse in a div with scripting enabled, as in a browser."""
        self.innerHTMLMode = True
        self.container = "div"
        self.scripting = True
        self.tokenizer = FragmentTokenizer(stream=html, parser=self)
        self.reset()
        self.mainLoop()
        return TreeWalker(self.tree.getFragment())
