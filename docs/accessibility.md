# Accessibility

This page says how the pages of this release were checked for accessibility, what was corrected and
which problems are known. The checks used rules for the Web Content Accessibility Guidelines (WCAG)
2.2 at levels A and AA. Automated rules find only some barriers, and nobody outside the project has
audited the application. This page does not claim conformance with WCAG or any law.

Last review: 2026-12-25.

## Checked automatically

`e2e/test_accessibility.py` loads the synthetic demonstration and opens every page it leads to, as
staff, as a client portal account and signed out. It runs
[axe-core](https://github.com/dequelabs/axe-core) 4.14.1 in Chromium on each page, at a desktop and
a phone width, in the light and the dark theme. The rules are those for WCAG 2.0, 2.1 and 2.2 at
levels A and AA, and the tool's best practices. The journey fails on a page with operator help that it
neither reaches nor names as an exception. It checks one record of each page.

The exceptions are pages that need a state the demonstration does not hold, such as a report's
delivery to correct. `OTHER_STATES` in that file lists them. The journeys that build those states
check them when they run with `--accessibility`, together with the form dialogs and the other pages
they use. A journey with JavaScript off is not checked.

Of the 482 pages with operator help, 462 were checked in this review and passed after the
corrections below: 370 by the first journey at both widths in both themes, and 92 by the others,
nearly all of them at both widths in one theme each.

The tool leaves some results undecided, and the journeys do not report those. This review read them
once, on the pages the demonstration leads to, at desktop width. The text over the picture on the
sign-in page was measured and has enough contrast.

## Checked with the keyboard

The pages of the main journeys were walked with the keyboard alone in Chromium, at both widths:
signing in, the home page, registering a case, finding a patient, client organizations, gross and
histology work, staining, sign-out, further work, the laboratory's settings, the account console and
the client portal's cases and orders. Scripts written for this review pressed the keys and read the
focus and the browser's accessibility tree. They are not part of the test suite.

| Check | Result |
| --- | --- |
| Every control can be reached and left with the keyboard, in an order that follows the page | Passed |
| The focused control is visible and not covered | Passed |
| The first stop is a link that skips to the content | Passed |
| Each control has a name, role and state in the browser's accessibility tree, which screen readers use | Passed |
| Each page has a title, a language, one main heading and named landmarks | Passed |
| A form dialog takes the focus, moves it to the first error, closes with Escape and returns the focus | Passed |
| The calendar of a date field and the theme menu open, move and close with the keyboard | Passed |
| Pages at 320 pixels wide, and with the wider text spacing of WCAG 1.4.12, need no sideways scrolling and cut off no text | Passed |

## Corrected in this review

- A date field announces that it opens a calendar.
- The phone menu is a named dialog that holds the navigation, no longer a navigation turned dialog.
- The theme button, and links to organizations and people, have names that contain the words shown.
- Links beside other text are underlined, so colour is not their only cue.
- Links stacked in a list or a cell, a phone's page path and the account console's list filters have
  more room between them.
- Code on tinted rows, and the current item of the account console's dark side list, have enough
  contrast.
- The help panel of the account console has its headings, spacing and touch targets.
- A page that clears its patient information when left keeps a main heading.
- Regions with the same role on a page have different names.

## Known problems

- 20 pages were not checked. `NOT_CHECKED` in `e2e/test_accessibility.py` lists them. They are pages
  for confirming an email address or a sign-in code, changing an authenticator or a person's single
  sign-on, correcting or revealing a consultation's receipt, correcting or voiding a send-out or stopping its wait,
  recording slides as stained, checked or ready again, editing an announcement, canceling a
  disposal, and the account console's signed-out page.
- The pages for a station and for a screening step differ by station and step. One of each was
  checked.
- The filter sheet of a list keeps its name while the screen is wide, where it is not a dialog and
  should have none.
- In the account console, the box that filters a list of groups or permissions takes its name from an
  icon's label, which some screen readers may not read. The box shows the word Filter. Django's admin
  console draws it.
- Nobody who depends on a keyboard or a screen reader has tried the application for this review, and
  no screen reader was run. The names, roles and states were read from the browser's accessibility
  tree.
- Only Chromium was used. Firefox and Safari were not checked.
- Report PDFs, labels and other printed documents were not checked.

To report a problem, open an issue in the [repository](https://github.com/openbga/pathology-lims/issues)
without patient information.
