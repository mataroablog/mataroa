# Vendored HTML sanitiser

Mataroa maintains this copy of Bleach and its dependencies. Bleach 6.4.0
was the [final upstream release](https://github.com/mozilla/bleach/issues/698).
Keep the rendering policy in [main/denylist.py](../denylist.py).

## Source

The initial import contains every Python file from these wheels, verified
against the SHA-256 hashes in the [original lockfile](https://github.com/mataroablog/mataroa/blob/83e7ee8/uv.lock).
Packaging metadata and upstream installation scripts are omitted.

| PyPI wheel | SHA-256 | License |
| --- | --- | --- |
| [bleach-6.4.0-py3-none-any.whl](https://pypi.org/project/bleach/6.4.0/#files) | `4b6b6a54fff2e69a3dde9d21cc6301220bee3c3cb792187d11403fd795031081` | [Apache 2.0](bleach/LICENSE.apache), [Mozilla notice](bleach/LICENSE) |
| [tinycss2-1.5.1-py3-none-any.whl](https://pypi.org/project/tinycss2/1.5.1/#files) | `3415ba0f5839c062696996998176c4a3751d18b7edaaeeb658c9ce21ec150661` | [BSD 3-Clause](tinycss2/LICENSE) |
| [webencodings-0.6.1-py3-none-any.whl](https://pypi.org/project/webencodings/0.6.1/#files) | `7fab6269c8bf237c657876b52058ccb182e861518d1c695c1a9aaa8c1c105d5b` | [BSD 3-Clause](webencodings/LICENSE) |

The Bleach wheel already includes two other components.

- html5lib 1.1 with Bleach's adaptations ([MIT](bleach/_vendor/html5lib/LICENSE), [authors](bleach/_vendor/html5lib/AUTHORS.rst))
- An unchanged copy of [CPython 3.6.14 urllib.parse](https://github.com/python/cpython/blob/v3.6.14/Lib/urllib/parse.py) ([Python license](bleach/_vendor/LICENSE.python))

## Local changes

Compare against [the initial import](https://github.com/mataroablog/mataroa/commit/73f67e5)
to review changes to the upstream code. Imports and the html5lib warning
filter use the `main.vendor` namespace. The html5lib credits file has minor
whitespace and heading adjustments.

The project lockfile no longer tracks these packages. Check upstream
advisories separately when reviewing security updates.
