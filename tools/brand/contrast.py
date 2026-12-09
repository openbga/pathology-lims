"""Check the theme's colour pairs against WCAG 2.2 AA, in the light and dark themes.

    python -I tools/brand/contrast.py          # every pair, one line each
    python -I tools/brand/contrast.py --quiet  # only failures and the summary

Reads the colour tokens from static/css/app.css (the light block `:root, [data-bs-theme="light"]`,
the dark block `[data-bs-theme="dark"]`, and the sign-in scene's `.vr-scene` blocks) and checks the
pairs that carry text (4.5:1, SC 1.4.3) and the control edges, focus ring and line colours that
must stand out from what they sit on (3:1, SC 1.4.11). Exits 1 if any pair fails. Stdlib only.
"""

import re
import sys
from pathlib import Path

CSS = Path(__file__).resolve().parents[2] / "static" / "css" / "app.css"

TEXT, UI = 4.5, 3.0
SURFACES = ("paper", "surface", "surface-2", "raised")

# (foreground token, [background tokens], minimum ratio, what it is)
PAIRS = [
    (
        "text",
        [*SURFACES, "surface-hover", "th-bg", "row-stripe", "row-hover", "selection"],
        TEXT,
        "body",
    ),
    ("text-strong", SURFACES, TEXT, "titles"),
    ("text-muted", [*SURFACES, "th-bg", "row-stripe"], TEXT, "muted text"),
    ("placeholder", ["surface", "topbar-field"], TEXT, "placeholder"),
    ("topbar-text", ["topbar-bg", "shell-hover", "shell-chip"], TEXT, "shell text"),
    ("topbar-text-muted", ["topbar-bg", "shell-hover"], TEXT, "shell muted"),
    ("topbar-field-text", ["topbar-field"], TEXT, "shell field text"),
    ("topbar-field-muted", ["topbar-field"], TEXT, "shell field muted"),
    ("on-shell-current", ["shell-current"], TEXT, "current nav item"),
    ("pen", [*SURFACES, "row-hover", "selection"], TEXT, "links"),
    ("pen-hover", ["surface", "paper"], TEXT, "link hover"),
    ("on-ink", ["ink", "ink-hover"], TEXT, "primary button"),
    ("text", ["button-secondary", "button-secondary-hover"], TEXT, "secondary button"),
    ("on-danger", ["danger-solid"], TEXT, "danger button"),
    ("pencil", ["surface", "paper"], TEXT, "required mark"),
    ("on-count", ["count"], TEXT, "counts"),
    ("on-help-step", ["help-step"], TEXT, "help step"),
    ("text", ["help-bg", "help-tip-bg", "help-label-bg", "help-mark"], TEXT, "help text"),
    *[
        (f"{tone}-text", [f"{tone}-bg", "surface"], TEXT, f"{tone} tone")
        for tone in ("neutral", "info", "progress", "success", "warning", "danger", "hold")
    ],
    ("focus", [*SURFACES, "surface-hover", "selection"], UI, "focus ring"),
    ("topbar-accent", ["topbar-bg", "topbar-field"], UI, "shell focus"),
    ("border-strong", [*SURFACES, "th-bg"], UI, "field outline"),
    ("topbar-field-border", ["topbar-bg"], UI, "shell field outline"),
    ("ink", ["surface", "paper"], UI, "checked control"),
    ("shell-current", ["topbar-bg"], UI, "current nav fill"),
    ("danger-border", ["surface"], UI, "invalid outline"),
    *[(f"line-{a}", ["surface", "lane"], UI, f"line {a}") for a in ("clients", "records", "setup")],
    ("scene-headline", ["scene-sky"], TEXT, "sign-in headline"),
    ("scene-subline", ["scene-sky"], TEXT, "sign-in subline"),
]


def block(css, selector):
    """The declarations of the first rule whose selector list is exactly `selector`."""
    pattern = re.escape(selector).replace(r"\ ", r"\s*") + r"\s*\{([^}]*)\}"
    match = re.search(r"(?:^|\})\s*" + pattern, css, re.S)
    if not match:
        raise SystemExit(f"contrast.py: no rule `{selector}` in {CSS.name}")
    return dict(re.findall(r"--vr-([\w-]+)\s*:\s*(#[0-9a-fA-F]{6})\b", match.group(1)))


def tokens(css):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    light = block(css, ':root, [data-bs-theme="light"]') | block(css, ".vr-scene")
    dark = light | block(css, '[data-bs-theme="dark"]')
    dark |= block(css, '[data-bs-theme="dark"] .vr-scene')
    return {"light": light, "dark": dark}


def luminance(hex_colour):
    def channel(c):
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def ratio(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def main():
    quiet = "--quiet" in sys.argv[1:]
    themes = tokens(CSS.read_text())
    failures = checked = 0
    if not quiet:
        print(f"{'pair':<46} {'min':>4} {'light':>7} {'dark':>7}")
    for fg, backgrounds, minimum, _what in PAIRS:
        for bg in backgrounds:
            cells = []
            for theme in ("light", "dark"):
                values = themes[theme]
                missing = [t for t in (fg, bg) if t not in values]
                if missing:
                    raise SystemExit(f"contrast.py: {theme} theme has no --vr-{missing[0]}")
                r = ratio(values[fg], values[bg])
                ok = r >= minimum
                checked += 1
                failures += not ok
                cells.append(f"{r:5.2f}{' ' if ok else '!'}")
            if not quiet or "!" in "".join(cells):
                print(f"{fg + ' on ' + bg:<46} {minimum:>4} {cells[0]:>7} {cells[1]:>7}")
    print(f"{checked - failures}/{checked} checks pass (WCAG 2.2 AA; ! marks a failure)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
