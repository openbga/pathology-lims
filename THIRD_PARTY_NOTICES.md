# Third-party software

OpenBGA Pathology LIMS is AGPL-3.0-only (copyright and trademark notice: [NOTICE](NOTICE)). Third-party packages retain their own licenses and notices.
The root LICENSE is the unmodified text retrieved from <https://www.gnu.org/licenses/agpl-3.0.txt>.
`uv.lock` identifies the exact Python distributions; installed distributions retain their license
files in the image. Do not strip those files or the notices in bundled browser assets.

| Component | Upstream license / source |
| --- | --- |
| Django | BSD-3-Clause; https://github.com/django/django/blob/main/LICENSE |
| django-allauth | MIT; https://github.com/pennersr/django-allauth/blob/main/LICENSE |
| fido2 (via django-allauth[mfa]) | BSD-2-Clause OR Apache-2.0 OR MPL-2.0 (Yubico); retain COPYING, COPYING.APLv2, COPYING.MPLv2 |
| qrcode (labels and django-allauth[mfa]) | BSD-3-Clause (Lincoln Loop), including code under the MIT license (Kazuhiko Arase); "QR Code" is a registered trademark of DENSO WAVE INCORPORATED |
| python-barcode (Code 128 labels) | MIT (Hugo Osvaldo Barrera et al., Thorsten Weimann); retain LICENCE and the Bitstream Vera notice embedded in the bundled DejaVu Sans Mono 2.30 (copyright 2003 Bitstream, Inc.; DejaVu changes public domain) |
| cryptography | Apache-2.0 OR BSD-3-Clause; retain LICENSE, LICENSE.APACHE, LICENSE.BSD (wheels bundle OpenSSL, Apache-2.0) |
| Psycopg / psycopg-binary | LGPL-3.0-only; https://github.com/psycopg/psycopg/blob/master/LICENSE.txt |
| Gunicorn | MIT; https://github.com/benoitc/gunicorn/blob/master/LICENSE |
| WhiteNoise | MIT; https://github.com/evansd/whitenoise/blob/main/LICENSE |
| Pillow | MIT-CMU; wheels bundle third-party libraries whose notices are in the installed LICENSE file |
| WeasyPrint (PDF rendering, core/pdf.py) | BSD-3-Clause; https://github.com/Kozea/WeasyPrint/blob/main/LICENSE |
| pydyf, tinycss2, cssselect2, webencodings (via WeasyPrint) | BSD-3-Clause; retain each package's LICENSE |
| tinyhtml5 (via WeasyPrint) | MIT; retain LICENSE |
| fontTools (via WeasyPrint) | MIT; retain LICENSE and LICENSE.external (the font projects its test data includes) |
| Brotli / brotlicffi (via fontTools) | MIT; retain LICENSE. brotlicffi is locked for Python implementations other than CPython and is not installed in the image |
| zopfli (via fontTools) | Apache-2.0; retain COPYING |
| Pyphen (with its dictionaries, via WeasyPrint) | GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1; retain LICENSE and the per-dictionary README_hyph_*.txt files |
| dj-database-url | BSD-3-Clause; https://github.com/jazzband/dj-database-url/blob/master/LICENSE |
| Authlib | BSD-3-Clause; https://github.com/authlib/authlib/blob/main/LICENSE |
| joserfc (installed with Authlib) | BSD-3-Clause; https://github.com/authlib/joserfc/blob/main/LICENSE |
| Requests | Apache-2.0; https://github.com/psf/requests/blob/main/LICENSE |
| Installed with Requests: urllib3, idna, charset-normalizer, certifi | urllib3 MIT (https://github.com/urllib3/urllib3/blob/main/LICENSE.txt); idna BSD-3-Clause (https://github.com/kjd/idna/blob/master/LICENSE.md); charset-normalizer MIT (https://github.com/jawah/charset_normalizer/blob/master/LICENSE); certifi MPL-2.0 (https://github.com/certifi/python-certifi/blob/master/LICENSE) |
| tzdata (Python time zone fallback) | Apache-2.0; retain LICENSE and LICENSE_APACHE |
| Bootstrap 5.3.8 | MIT; https://github.com/twbs/bootstrap/blob/v5.3.8/LICENSE; retain bundled license header/file under static/vendor/bootstrap-5.3.8/ |
| Popper (bundled in the Bootstrap JavaScript) | MIT. [Popper license and copyright](static/vendor/bootstrap-5.3.8/popper.LICENSE) |
| Bootstrap Icons 1.13.2 (subset in static/img/icons.svg, symbols copied verbatim) | MIT; https://github.com/twbs/icons/blob/v1.13.2/LICENSE; retain static/img/icons.LICENSE |
| Overpass (variable, latin and latin-ext subsets, via @fontsource-variable/overpass 5.3.0) | SIL Open Font License 1.1; Copyright 2021 The Overpass Project Authors (https://github.com/RedHatOfficial/Overpass); retain static/vendor/overpass-5.3.0/OFL.txt |
| DejaVu Sans 2.37 (regular and bold, static/vendor/dejavu-2.37, embedded subset in rendered PDFs) | Bitstream Vera Fonts licence (Copyright 2003 Bitstream, Inc.), Arev Fonts licence (Copyright 2006 Tavmjong Bah) and public domain DejaVu changes; https://github.com/dejavu-fonts/dejavu-fonts/blob/version_2_37/LICENSE; retain static/vendor/dejavu-2.37/LICENSE |
| HTMX 2.0.11 | 0BSD; https://github.com/bigskysoftware/htmx/blob/v2.0.11/LICENSE; retain bundled LICENSE under static/vendor/htmx-2.0.11/ |
| Tom Select 2.7.0 (including Sifter, Unicode Variants and microplugin) | Apache-2.0; https://github.com/orchidjs/tom-select/blob/v2.7.0/LICENSE; retain bundled license and headers under static/vendor/tom-select/ |
| Vanilla Calendar Pro 3.4.0 | MIT; https://github.com/uvarov-frontend/vanilla-calendar-pro/blob/v3.4.0/LICENSE; retain bundled LICENSE and the header under static/vendor/vanilla-calendar-pro-3.4.0/ |
| DataTables 3.1.5 / ColReorder 3.1.2 (with Bootstrap 5 integrations) | MIT; https://datatables.net/license/mit; retain bundled License.txt under static/vendor/datatables/ |
| [ZXing JS @zxing/library 0.23.0](https://github.com/zxing-js/library/tree/v0.23.0) | Apache-2.0. Retain the [license and notices](static/vendor/zxing-0.23.0/LICENSE), including the jai-imageio notice. |
| ts-custom-error 3.3.1 (bundled in ZXing JS) | MIT. Retain the [license and copyright](static/vendor/ts-custom-error-3.3.1/LICENSE). |
| Playwright / pytest-playwright (optional test tools) | Apache-2.0; https://github.com/microsoft/playwright-python/blob/main/LICENSE |
| axe-playwright-python 0.1.10, with axe-core 4.14.1 (optional test tools) | MIT; axe-core MPL-2.0, https://github.com/dequelabs/axe-core/blob/v4.14.1/LICENSE |

Pyphen's code is GPL-2.0-or-later, LGPL-2.1-or-later or MPL-1.1, at the recipient's choice; the
GPL-2.0-or-later option, used as GPLv3, is compatible with AGPL-3.0 ([GNU license compatibility
list](https://www.gnu.org/licenses/license-list.html)). Its bundled hyphenation dictionaries carry
their own notices (mostly GPL, LGPL or MPL; the Icelandic one is CC BY 4.0 and the Belarusian one
CC BY-SA 4.0 or LGPLv3), which must also be retained.

The container image is built on `python:3.14.10-slim-bookworm` (Debian 12) and adds Debian's
Pango, HarfBuzz and DejaVu font packages (`libpango-1.0-0`, `libpangoft2-1.0-0`,
`libharfbuzz-subset0`, `fonts-dejavu-core`) with their dependencies for PDF rendering, plus the
`uv` binary from `ghcr.io/astral-sh/uv`. Debian packages keep the licences and notices recorded
under `/usr/share/doc/<package>/copyright`; Debian publishes the corresponding source for its
packages. The vendored Overpass and DejaVu Sans fonts are embedded, subset, in the PDFs the application
renders.
Python wheels for Linux bundle native libraries whose notices ship in each package's metadata.
A redistributed binary/container release must include applicable corresponding
source and relinking materials required by its copyleft dependencies. Check the license files in the image when redistributing it.
