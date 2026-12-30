"""Record or compare rendering results for a private, offline Markdown corpus."""

import gzip
import hashlib
import json
from collections import Counter
from contextlib import ExitStack, contextmanager
from multiprocessing import get_context
from pathlib import Path
from tempfile import NamedTemporaryFile

import django
from django.core.management.base import BaseCommand, CommandError

# Model, input field, and properties to exercise on an unsaved instance.
RENDERERS = {
    "post": ("Post", "body", ("body_as_html", "body_as_text")),
    "page": ("Page", "body", ("body_as_html",)),
    "comment": ("Comment", "body", ("body_as_html",)),
    "byline": ("User", "blog_byline", ("blog_byline_as_html", "blog_byline_as_text")),
    "footer": ("User", "footer_note", ("footer_note_as_html",)),
}


def render_row(item):
    # Spawned workers must finish django.setup() before importing the models.
    from main import models

    number, line = item
    try:
        row = json.loads(line)
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError
        kind, text = row
        model, field, properties = RENDERERS[kind]
        if text is not None and not isinstance(text, str):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise CommandError(f"Invalid corpus row {number}.") from None

    instance = getattr(models, model)(**{field: text})
    outputs = {}
    errors = {}
    for prop in properties:
        try:
            value = getattr(instance, prop)
            outputs[prop] = hashlib.sha256(value.encode()).hexdigest()
        except Exception as exc:
            # Exception messages may contain private text.
            errors[prop] = type(exc).__name__
    return kind, hashlib.sha256(line).hexdigest(), outputs, errors


@contextmanager
def new_baseline(path):
    # Publish only after every row succeeds. A hard link also prevents a
    # concurrent recording from overwriting an existing baseline.
    if path.exists():
        raise CommandError("Baseline already exists.")
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent) as file:
        yield file
        file.flush()
        path.hardlink_to(file.name)


def compare_row(line, number, kind, digest, outputs):
    try:
        old_kind, old_digest, expected = json.loads(line)
        if (kind, digest) != (old_kind, old_digest):
            raise ValueError
        if not isinstance(expected, dict) or expected.keys() != set(RENDERERS[kind][2]):
            raise ValueError
    except (TypeError, ValueError):
        raise CommandError(f"Baseline does not match corpus at row {number}.") from None
    return [prop for prop, value in outputs.items() if value != expected[prop]]


class Command(BaseCommand):
    help = "Compare Markdown rendering with a local baseline, or record a new one."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument(
            "corpus", type=Path, help="Gzipped JSON lines of [kind, text]."
        )
        parser.add_argument(
            "baseline", type=Path, help="Local JSON lines of SHA-256 hashes."
        )
        parser.add_argument(
            "--record", action="store_true", help="Create a new baseline."
        )
        parser.add_argument("--workers", type=int, default=1)

    def handle(self, *args, **options):
        workers = options["workers"]
        if workers < 1:
            raise CommandError("Use at least one worker.")
        record = options["record"]
        path = Path(options["baseline"])
        try:
            with ExitStack() as stack:
                source = stack.enter_context(gzip.open(options["corpus"], "rb"))
                baseline = stack.enter_context(
                    new_baseline(path) if record else path.open(encoding="utf-8")
                )
                rows = enumerate(source, start=1)
                if workers == 1:
                    results = map(render_row, rows)
                else:
                    pool = stack.enter_context(
                        get_context("spawn").Pool(workers, initializer=django.setup)
                    )
                    results = pool.imap(render_row, rows, chunksize=8)
                self.check_results(results, baseline, record)
        except (OSError, EOFError) as exc:
            raise CommandError(str(exc)) from None

    def check_results(self, results, baseline, record):
        counts = Counter()
        checked = changed = failed = 0
        for number, (kind, digest, outputs, errors) in enumerate(results, start=1):
            for prop, error in errors.items():
                self.stderr.write(f"Row {number} {kind}.{prop} raised {error}.")
                failed += 1
            counts[kind] += 1
            checked += len(outputs)
            if record:
                baseline.write(json.dumps([kind, digest, outputs]) + "\n")
            else:
                for prop in compare_row(
                    baseline.readline(), number, kind, digest, outputs
                ):
                    self.stderr.write(f"Row {number} {kind}.{prop} changed.")
                    changed += 1
            if number % 10000 == 0:
                self.stdout.write(f"Processed {number} rows.")
                self.stdout.flush()
        if not counts:
            raise CommandError("Empty corpus.")
        if not record and baseline.readline():
            raise CommandError("Baseline contains extra rows.")
        self.stdout.write(f"{counts.total()} rows, {checked} outputs. {dict(counts)}")
        if failed or changed:
            raise CommandError(
                f"{changed} rendering differences, {failed} rendering errors."
            )
