---
date: 2026-12-10
type: changed
impact: medium
title: The application can render PDF documents
---
The application can now render PDF documents on the server, for the signed-out case reports and the labels that are planned. Nothing in the workspace changes yet.

## Technical notes

The container image gains Debian's Pango, HarfBuzz and DejaVu font packages (`libpango-1.0-0`, `libpangoft2-1.0-0`, `libharfbuzz-subset0`, `fonts-dejavu-core`), which the new WeasyPrint dependency needs, so the image is larger. An installation built from the Dockerfile needs nothing more. One that runs the application outside that image must install these libraries before PDFs are used: without them the application starts, and a PDF fails with a message saying so. The renderer loads only the fonts and images the application hands it and makes no outbound request.
