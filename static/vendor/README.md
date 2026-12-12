# Vendored frontend assets

Pinned release files, copied unmodified from the npm registry tarballs. No build step and no
runtime CDN. To upgrade, download the new tarball, check its `dist.integrity` against the
registry, replace the directory, update this table, `package-lock.json` and
[Third-party notices](../../THIRD_PARTY_NOTICES.md), and update the paths in the templates that
load the files (`templates/layouts/document.html`, `templates/500.html` or
`templates/includes/scan_camera.html`). Collect static assets afterwards.

`package-lock.json` records the same packages, versions and integrity in npm's lockfile format,
so that the dependency audit and the software bill of materials include them (see
[What is checked](../../SECURITY.md#what-is-checked)). Nothing is installed from it.

| Package | Version | Files | License | Tarball integrity (sha512) |
| --- | --- | --- | --- | --- |
| bootstrap | 5.3.8 | `dist/css/bootstrap.min.css`, `dist/js/bootstrap.bundle.min.js` (+ maps) | MIT | `HP1SZDqaLDPwsNiqRqi5NcP0SSXciX2s9E+RyqJIIqGo+vJeN5AJVM98CXmW/Wux0nQ5L7jeWUdplCEf0Ee+tg==` |
| htmx.org | 2.0.11 | `dist/htmx.min.js` | 0BSD | `Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt636dtamA==` |
| tom-select | 2.7.0 | `dist/js/tom-select.complete.js` and `.min.js` (+ maps; the page loads the minified one), `dist/css/tom-select.bootstrap5.css` (+ map) | Apache-2.0 | `i/iuTfrzYfGPAILfgPdU9/CCSm8XcnomjO2bHjAcFQPV7od0ghVngjaMfB5x5Agkrpe+49/tK6soegrwWyi6Lg==` |
| vanilla-calendar-pro | 3.4.0 | `index.js` (browser-global build: `window.VanillaCalendarPro`), `styles/layout.css` kept as `layout.css` (layout only; app.css colours it), `LICENSE` | MIT | `HLWjzHOWvMIrjI77tXK5bYzp0s5TeBSrZC247STjcTAdWI7kqEwWT6Xvu20vqdwzF498H1Da8l4WpdgVIGtc1Q==` |
| datatables.net | 3.1.5 | `dataTables.min.js`, `License.txt` | MIT | `phu9fVz1cOhD7kZDO5Ztj15qwghCkmdwX5AezLi+PxfMtnFAq0itpewvXzdwdr6bOwPqO2zuXsXWUU5x3wQptw==` |
| datatables.net-bs5 | 3.1.5 | `dataTables.bootstrap5.min.js`, `dataTables.bootstrap5.min.css` | MIT | `eGSe7DVcqqI0RKtrjgzFVqqCZoltJSahAKLCJ0nH0WzSfVclhD8maoGbbz/JJQXky1H9c+vzAnbmAevYRBjxOw==` |
| datatables.net-colreorder | 3.1.2 | `dataTables.colReorder.min.js` | MIT | `+PckBw8ayHeOXk1qEWMZLzEAHXu4nSVGb5ef7PTFqwYQrPLsZ0xa6A9boUu1se+4xQj/4vPtZ+0Hj3HiIunA3A==` |
| datatables.net-colreorder-bs5 | 3.1.2 | `colReorder.bootstrap5.min.css` | MIT | `4uBj32P0wHDsCW8+9Goy8fD7HPDUQNANeJqU+2nTkVESDrgU7I4R7PBHi+W9TG84cBixpUptPg8wtzL4t3I0EQ==` |
| @fontsource-variable/overpass | 5.3.0 (Overpass v19, variable weight 100–900) | `files/overpass-latin-wght-normal.woff2`, `files/overpass-latin-ext-wght-normal.woff2`, `LICENSE` kept as `OFL.txt`; loaded by `@font-face` in `static/css/app.css` | OFL-1.1 | `HviVvVvKCwhXjxM61GjnCW2cKoeEWFkoBANaArzIHliC+7mV4lmKKIBAa0O7E5ISHnkV3sihgOHXxzpnsbP3Xg==` |
| @zxing/library | 0.23.0 | `umd/index.min.js` kept as `index.min.js`, `LICENSE` | Apache-2.0 | `6fkkoFwP8CHxl6ugnPsj74PLJgX2iRv5zczGAyt5OBzQgxFhuhF0NCEc4t4OvSr8xAv2MRLlI0Iu9ZGDZQ2urA==` |
| ts-custom-error | 3.3.1 | Bundled in the ZXing script, `LICENSE` | MIT | `5OX1tzOjxWEgsr/YEUWSuPrQ00deKLh6D7OTWcvNHm12/7QPyRh8SYpyWvA4IZv8H/+GQWQEh/kwo95Q9OVW1A==` |

**Use camera** loads the ZXing browser bundle on demand to read QR and Code 128 symbols.
The SHA-256 of `zxing-0.23.0/index.min.js` is
`3ede94153fb0c5b67a12d7adff6decd827c2b22714fdc6faecf27a8f20937ea6`.
For an upgrade, compare the bundled `ts-custom-error` source in the release's `umd/index.js.map`
with `dist/custom-error.mjs` in its own tarball. Update the script integrity in the camera
include and the file checksums in `tests/test_security_checks.py`.

DejaVu Sans 2.37 (`dejavu-2.37/`) is not an npm package. `DejaVuSans.ttf` and `DejaVuSans-Bold.ttf`
and the release's `LICENSE` are copied unmodified from `ttf/` and the root of the DejaVu fonts
project's release archive `dejavu-fonts-ttf-2.37.tar.bz2` (https://github.com/dejavu-fonts/dejavu-fonts,
release `version_2_37`; archive SHA-256
`fa9ca4d13871dd122f61258a80d01751d603b4d3ee14095d65453b4e846e17d7`, 5,429,777 bytes, the checksum
FreeBSD ports record for it). File SHA-256: `DejaVuSans.ttf`
`7da195a74c55bef988d0d48f9508bd5d849425c1770dba5d7bfc6ce9ed848954`, `DejaVuSans-Bold.ttf`
`e6476c1b80502924294eed40894c5b18e06c181444ca953e5334262df9c27724`. The PDF renderer (`core/pdf.py`)
serves them with the two Overpass subsets (each subset under a family of its own) as the only faces
a PDF may use; the web pages do not load them. To upgrade, take both faces and the licence from a
new release archive whose checksum you have checked, update this paragraph and the notices, and
run the printing proof (`reports.proof`): what a report accepts must still come back as itself.

`static/img/icons.svg` is a subset of Bootstrap Icons 1.13.2 (MIT); its licence is
`static/img/icons.LICENSE`. Each `<symbol id="i-NAME">` holds the inner markup of
`icons/NAME.svg` from the `bootstrap-icons@1.13.2` npm tarball, copied verbatim; add a symbol the
same way.
