"""Print the proof that every character a report accepts comes back as itself (reports.proof).

    python manage.py print_proof PATH            write the proof's PDF to PATH
    python manage.py print_proof --check PATH    read what `pdftotext -raw` took out of that PDF
                                                 (PATH, or - for standard input) and fail naming
                                                 each character that did not come back as itself

The container-smoke job of .github/workflows/checks.yml writes the PDF in the built image, reads
it with Poppler on the runner (Poppler is not in the image) and checks the text here.
"""

import sys
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from reports import proof


class Command(BaseCommand):
    help = "Write the printing proof's PDF, or check the text Poppler read back from it (--check)."
    requires_system_checks = []  # it prints and reads; nothing it does needs the database

    def add_arguments(self, parser):
        parser.add_argument("path", help="Where to write the PDF; with --check, the text to read.")
        parser.add_argument(
            "--check",
            action="store_true",
            help="Read `pdftotext -raw` output of the proof and fail on any character that did "
            "not come back as itself.",
        )

    def handle(self, *args, path, check=False, **options):
        if not check:
            data = proof.render()
            Path(path).write_bytes(data)
            self.stdout.write(f"Wrote the printing proof ({len(proof.lines())} lines) to {path}.")
            return
        text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        failed = proof.misprinted(text)
        if failed:
            for point, weight, came in failed:
                self.stderr.write(f"U+{point:04X} at weight {weight} came back as {came!r}.")
            raise CommandError(
                f"{len(failed)} of {len(proof.lines())} lines of the printing "
                "proof did not come back as themselves."
            )
        self.stdout.write(
            f"Every line of the printing proof came back as itself ({len(proof.lines())})."
        )
