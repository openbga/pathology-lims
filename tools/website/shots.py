"""Capture the website's screenshots from a running copy of the application.

    uv run --group e2e python -I tools/website/shots.py http://127.0.0.1:PORT

Run it against a local server on a fresh database seeded with `manage.py seed_demo`, without
--announce-accounts, so the sign-in page shows no password. DEMO_PASSWORD in the environment is
the password the seed was given. The pictures are written to website/assets/shots/ as WebP (with
cwebp from libwebp), in the light and the dark theme: the sign-in page, the dashboard (also at
twice the size, for sharp screens), a client organization and the portal home at 1440 pixels
wide, and the portal home on a phone 390 pixels wide. Look at each one, then check the alt text
and captions in website/index.html.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "website" / "assets" / "shots"
DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 390, "height": 844}
ORGANIZATION = "Example Dermatology Associates"

# name: (account signed in, or None; path, or None for the organization; viewport; scales)
SHOTS = {
    "sign-in": (None, "/accounts/login/", DESKTOP, (1,)),
    "dashboard": ("demo_client_services", "/", {"width": 1440, "height": 800}, (1, 2)),
    "organization": ("demo_client_services", None, DESKTOP, (1,)),
    "portal": ("demo_client", "/portal/", DESKTOP, (1,)),
    "phone-portal": ("demo_client", "/portal/", PHONE, (2,)),
}


def sign_in(browser, base, username, password):
    """The signed-in state of an account, and the path of the example organization's page."""
    context = browser.new_context()
    page = context.new_page()
    page.goto(base + "/accounts/login/")
    page.get_by_label(re.compile("^(Username or email|Login)")).fill(username)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_load_state("networkidle")
    if "/accounts/login/" in page.url:
        sys.exit(f"Could not sign in as {username}; is DEMO_PASSWORD the seed's password?")
    organization = None
    if username == "demo_client_services":
        page.goto(base + "/clients/")
        page.get_by_role("link", name=ORGANIZATION).first.click()
        page.wait_for_load_state("networkidle")
        organization = page.url.removeprefix(base)
    state = context.storage_state()
    context.close()
    return state, organization


def main():
    if len(sys.argv) != 2 or "DEMO_PASSWORD" not in os.environ:
        sys.exit(__doc__)
    if not shutil.which("cwebp"):
        sys.exit("cwebp (libwebp) is needed to write WebP files.")
    base, password = sys.argv[1].rstrip("/"), os.environ["DEMO_PASSWORD"]
    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as scratch:
        browser = playwright.chromium.launch()
        states, organization = {None: None}, None
        for account in sorted({shot[0] for shot in SHOTS.values() if shot[0]}):
            states[account], found = sign_in(browser, base, account, password)
            organization = organization or found
        for name, (account, path, viewport, scales) in SHOTS.items():
            for scheme in ("light", "dark"):
                for scale in scales:
                    context = browser.new_context(
                        viewport=viewport,
                        device_scale_factor=scale,
                        color_scheme=scheme,
                        reduced_motion="reduce",
                        storage_state=states[account],
                    )
                    page = context.new_page()
                    page.goto(base + (path or organization))
                    page.wait_for_load_state("networkidle")
                    page.evaluate("document.fonts.ready")
                    dark = "-dark" if scheme == "dark" else ""
                    stem = f"{name}{dark}-{viewport['width'] * scale}"
                    png = Path(scratch) / f"{stem}.png"
                    page.screenshot(path=str(png))
                    context.close()
                    webp = OUT / f"{stem}.webp"
                    subprocess.run(
                        ["cwebp", "-quiet", "-q", "82", "-m", "6", str(png), "-o", str(webp)],
                        check=True,
                    )
                    print(webp.relative_to(ROOT))
        browser.close()


if __name__ == "__main__":
    main()
