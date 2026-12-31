# HTML sanitiser and vendored HTML parser

Mataroa's [sanitiser](../sanitizer/) is adapted from Bleach 6.4.0,
the [final upstream release](https://github.com/mozilla/bleach/issues/698).
It uses the [HTML parser](html5lib/) in this directory and Mataroa's
[inline CSS parser](../sanitizer/css.py).

## Rendering

- [clean_html](../sanitizer/__init__.py) filters rendered Markdown using the
  HTML, MathML and CSS lists in [main/denylist.py](../denylist.py).
- [clean_style](../sanitizer/css.py) filters inline declarations by property
  name and keeps the SVG properties that Bleach allowed by default. Quotes,
  escapes, comments and nested functions can contain semicolons. Only a
  top-level semicolon ends a declaration. Values are serialised without
  checking each property's value grammar.
- Post text strips all tags. Byline text first keeps a smaller set of tags
  and attributes, then removes links while preserving formatting outside
  anchors. Neither step scans for email addresses or bare URLs.
- [URL checks](../sanitizer/urls.py) apply to links and media sources.
  They inspect a normalised copy and keep the original spelling for output.
  When adding attributes, check whether they also need URL filtering.
- [The fragment parser](../sanitizer/parser.py) handles rejected tags before
  tree construction. The sanitiser checks the resulting tree again because
  HTML error recovery can insert elements. [Entity handling](../sanitizer/entities.py)
  uses Python's HTML5 entity table and keeps existing references in the output.

## Source

The initial import contains every Python file from these wheels, verified
against the SHA-256 hashes in the [original lockfile](https://github.com/mataroablog/mataroa/blob/83e7ee8/uv.lock).
Packaging metadata and upstream installation scripts are omitted.

| PyPI wheel | SHA-256 | License |
| --- | --- | --- |
| [bleach-6.4.0-py3-none-any.whl](https://pypi.org/project/bleach/6.4.0/#files) | `4b6b6a54fff2e69a3dde9d21cc6301220bee3c3cb792187d11403fd795031081` | [Apache 2.0](../sanitizer/LICENSE.apache), [Mozilla notice](../sanitizer/LICENSE) |
| [tinycss2-1.5.1-py3-none-any.whl](https://pypi.org/project/tinycss2/1.5.1/#files) | `3415ba0f5839c062696996998176c4a3751d18b7edaaeeb658c9ce21ec150661` | [BSD 3-Clause](../sanitizer/LICENSE.tinycss2) |
| [webencodings-0.6.1-py3-none-any.whl](https://pypi.org/project/webencodings/0.6.1/#files) | `7fab6269c8bf237c657876b52058ccb182e861518d1c695c1a9aaa8c1c105d5b` | [BSD 3-Clause](https://github.com/mataroablog/mataroa/blob/6d88475/main/vendor/webencodings/LICENSE) |

The Bleach wheel already includes two other components.

- html5lib 1.1 with Bleach's adaptations ([MIT](html5lib/LICENSE), [authors](html5lib/AUTHORS.rst))
- [CPython 3.6.14 urllib.parse](https://github.com/python/cpython/blob/v3.6.14/Lib/urllib/parse.py) ([Python license](../sanitizer/LICENSE.python))

## Local changes

Compare against [the initial import](https://github.com/mataroablog/mataroa/commit/73f67e5)
to review changes to the upstream code.

- The Bleach package, configurable filters and linkifier have been removed.
  The remaining logic is maintained in `main/sanitizer` under the original
  licence. The bundled CPython URL parser has been reduced to scheme
  recognition and a check for unmatched brackets in the host.
- html5lib parses Unicode fragments with the standard library's ElementTree
  backend. Byte decoding, other tree backends, entity decoding and optional
  filters have been removed. The credits file has minor formatting changes.
- The inline CSS parser replaces tinycss2 and webencodings. It retains
  tinycss2's token spelling and error handling for compatibility. It compares
  property names using ASCII case rules.

The project lockfile no longer tracks these packages. Check upstream
advisories separately when reviewing security updates.

## Comparing rendered content

`checkrendering` runs the model properties on unsaved instances without a
database connection. It checks HTML for posts, pages, comments, bylines and
footers, plus the text versions of posts and bylines.

Use a private directory outside the checkout. The input is a gzip file of
UTF-8 JSON lines. Each line contains a kind and the original Markdown string
or `null`. For example, a small synthetic corpus could contain

```jsonl
["post", "## Title\n\nA **post**."]
["page", "About"]
["comment", "A [link](/about/)"]
["byline", "Writer & reader"]
["footer", null]
```

Record a baseline before changing the renderer. Keep the same corpus, row
order, Python version and locked dependencies for the comparison.

```sh
uv run --locked python manage.py checkrendering "$corpus" "$baseline" --record --workers 4
# After making changes
uv run --locked python manage.py checkrendering "$corpus" "$baseline" --workers 4
```

Set `corpus` and `baseline` to absolute file paths. The command defaults to one
worker. Recording creates a new file and refuses to replace an existing
baseline. It stores the kind and SHA-256 digests of the input line and each
rendered output. Keep both files private and out of Git.

Comparison reports the one-based line number and property for each change.
A changed output, rendering error or mismatched corpus makes the command
exit unsuccessfully. Inspect the corresponding input locally. Use synthetic
examples for any new tests in the repository.
