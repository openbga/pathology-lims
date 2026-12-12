"""Print the proof that every character a report accepts prints as itself (reports.proof).

    python manage.py print_proof PATH             write the proof's PDF to PATH
    python manage.py print_proof --check PATH     read what `pdftotext -raw` took out of that PDF
                                                  (PATH, or - for standard input) and fail naming
                                                  each line that did not come back as itself
    python manage.py print_proof --glyphs PATH    read the glyphs that PDF (PATH, or - for standard
                                                  input) shows and fail naming each line not drawn
                                                  one glyph per character, each its own

The container-smoke job of .github/workflows/checks.yml writes the PDF in the built image, reads
its text with Poppler on the runner (Poppler is not in the image), and checks the text and the
glyphs here.
"""

import sys
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from reports import proof


def _named(key):
    return f"U+{key:04X}" if isinstance(key, int) else f"sequence {key}"


class Command(BaseCommand):
    help = (
        "Write the printing proof's PDF, or check the text Poppler read back from it (--check) or "
        "the glyphs it shows (--glyphs)."
    )
    requires_system_checks = []  # it prints and reads; nothing it does needs the database

    def add_arguments(self, parser):
        parser.add_argument(
            "path",
            help="Where to write the PDF; with --check, the text to read; with --glyphs, the PDF.",
        )
        checks = parser.add_mutually_exclusive_group()
        checks.add_argument(
            "--check",
            action="store_true",
            help="Read `pdftotext -raw` output of the proof and fail on any line that did not "
            "come back as itself.",
        )
        checks.add_argument(
            "--glyphs",
            action="store_true",
            help="Read the proof's PDF and fail on any line not drawn one glyph per character, "
            "each the character's own.",
        )

    def handle(self, *args, path, check=False, glyphs=False, **options):
        count = len(proof.lines())
        if not (check or glyphs):
            Path(path).write_bytes(proof.render())
            self.stdout.write(f"Wrote the printing proof ({count} lines) to {path}.")
            return
        if glyphs:
            data = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
            failed, said = proof.misdrawn(data), "drawn as"
        else:
            text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            failed, said = proof.misprinted(text), "came back as"
        if failed:
            for key, weight, came in failed:
                self.stderr.write(f"{_named(key)} at weight {weight} {said} {came!r}.")
            raise CommandError(
                f"{len(failed)} of {count} lines of the printing proof were not "
                f"{'drawn with their own glyphs' if glyphs else 'read back as themselves'}."
            )
        self.stdout.write(
            f"Every line of the printing proof "
            f"{'was drawn with its own glyphs' if glyphs else 'came back as itself'} ({count})."
        )
