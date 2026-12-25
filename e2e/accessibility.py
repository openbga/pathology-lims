"""The automated accessibility check of docs/accessibility.md, shared by the page sweep
(test_accessibility.py) and by any journey run with --accessibility (conftest.py)."""

from urllib.parse import urlsplit

from axe_playwright_python.base import AXE_SCRIPT
from django.urls import Resolver404, resolve
from playwright.sync_api import Page

from core.page_docs import read_documents

# axe-core's rules for WCAG 2.0, 2.1 and 2.2 at levels A and AA, and its best practices.
RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]

# Known problems, published in docs/accessibility.md: Django's own admin console script labels an
# icon in a way screen readers may ignore.
KNOWN = [[".selector .help-tooltip"]]

# The page itself, or the form its dialog shows (static/js/form-dialog.js).
SHOWN = """() => {
  const form = document.querySelector('#vr-form-dialog.show [data-vr-form-page]');
  return form && form.getAttribute('data-vr-form-url') || location.pathname;
}"""
SETTLED = """() => document.readyState === 'complete'
  && !document.querySelector('[aria-busy=true]')
  && !document.getAnimations().some(animation => animation.playState === 'running')"""


def route_of(path: str) -> str | None:
    """The name of the route that serves a path, or None for an address of no page."""
    try:
        return resolve(urlsplit(path).path).view_name
    except Resolver404:
        return None


def documented_routes() -> set[str]:
    """The routes of the pages with operator help. The help pages themselves are left out."""
    routes = {route for document in read_documents() for route in document["routes"]}
    return {route for route in routes if not route.startswith("documentation:")}


def shown_route(page: Page) -> str | None:
    return route_of(page.evaluate(SHOWN))


def violations(page: Page) -> list[str]:
    """What axe-core reports on the page as it stands, one line for each element."""
    page.wait_for_function(SETTLED)
    page.evaluate(AXE_SCRIPT)
    # From the top and with sticky bars at rest: a control scrolled behind one is no finding.
    # Without preload: fetching the style sheets again breaks the content security policy.
    result = page.evaluate(
        """async ([rules, known]) => {
          const top = scrollY;
          const sticky = [...document.querySelectorAll('body *')].filter(
            element => getComputedStyle(element).position === 'sticky');
          sticky.forEach(element => {
            element.style.position = 'relative';
            element.style.inset = 'auto';
          });
          scrollTo({top: 0, behavior: 'instant'});
          // A tooltip sits outside the landmarks, and is read with the control it describes.
          axe.configure({rules: [{id: 'region',
            selector: 'body *:not([role=tooltip], [role=tooltip] *)'}]});
          const result = await axe.run({exclude: known},
            {runOnly: rules, resultTypes: ['violations'], preload: false});
          sticky.forEach(element => {
            element.style.position = '';
            element.style.inset = '';
          });
          scrollTo({top, behavior: 'instant'});
          return result;
        }""",
        [RULES, KNOWN],
    )
    return [
        f"{rule['id']}: {node['target']} {node['html'][:200]} — {node['failureSummary']}"
        for rule in result["violations"]
        for node in rule["nodes"]
    ]
