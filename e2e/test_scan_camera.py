"""Exercise the camera include with real printed symbols and a synthetic video source.

The browser supplies a canvas track in place of getUserMedia. No permission prompt, camera,
browser flags or changes to the application's device policy are needed.
"""

import base64
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin

import pytest
from django.forms import HiddenInput
from django.template.loader import render_to_string
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect
from test_phone_layout import check

from cases.models import Case
from labels.models import Barcode
from labels.render import _symbol

pytestmark = pytest.mark.django_db(transaction=True)

FEED = """
    const canvas = document.createElement("canvas");
    canvas.width = 960;
    canvas.height = 720;
    const drawing = canvas.getContext("2d");
    drawing.fillStyle = "white";
    drawing.fillRect(0, 0, canvas.width, canvas.height);
    window.tracks = [];
    window.openFeed = async constraints => {
        window.constraints = constraints;
        const stream = canvas.captureStream();
        tracks.push(...stream.getTracks());
        drawing.fillRect(0, 0, canvas.width, canvas.height);
        return stream;
    };
    navigator.mediaDevices.getUserMedia = openFeed;
    window.showLabel = async ([source, sideways]) => {
        const image = new Image();
        image.src = source;
        await image.decode();
        const width = image.width === image.height ? 320 : 640;
        const height = Math.round(width * image.height / image.width);
        drawing.save();
        drawing.translate(canvas.width / 2, canvas.height / 2);
        if (sideways) drawing.rotate(Math.PI / 2);
        drawing.drawImage(image, -width / 2, -height / 2, width, height);
        drawing.restore();
    };
"""


@dataclass
class Camera:
    requests: list
    post: str
    identifier: str
    csrf: str
    released: list


@pytest.fixture
def camera(page, sign_in_as):
    """Mount the include in a seeded staff scan form in this browser alone. Keep the real
    shell, POST handler, CSRF check and CSP. Check for cleanup before the form leaves."""
    sign_in_as("histotechnologist")
    case = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-001")
    path = reverse("histology:staining-case", args=[case.pk])
    post = reverse("histology:scan", args=[case.pk])

    def mount(route):
        response = route.fetch()
        html = response.text()
        end = html.index("</fieldset>", html.index('name="identifier"'))
        control = render_to_string("includes/scan_camera.html")
        evidence = HiddenInput().render("token", "synthetic-evidence")
        route.fulfill(response=response, body=html[:end] + evidence + control + html[end:])

    page.add_init_script(FEED)
    page.route(f"**{path}", mount, times=1)
    requests = []
    page.on("request", lambda request: requests.append(request))
    page.goto(path)
    expect(page.get_by_role("button", name="Use camera")).to_be_visible()
    assert not any("/vendor/zxing-" in request.url for request in requests)
    assert page.evaluate("window.constraints === undefined && window.ZXing === undefined")
    csrf = page.locator(f'form[action="{post}"] [name=csrfmiddlewaretoken]').input_value()
    released = []
    page.expose_function("observeRelease", lambda closed: released.append(closed))
    page.evaluate("""() => {
        const video = document.querySelector("#scan-preview video");
        video.closest("form").addEventListener("submit", () => {
            observeRelease(tracks.every(track => track.readyState === "ended") &&
                video.srcObject === null && video.closest("#scan-preview").hidden);
        });
    }""")
    requests.clear()
    return Camera(requests, urljoin(page.url, post), f"{case.number}-A1-2", csrf, released)


def assert_post(page, camera):
    expect(page.get_by_text("Slide A1-2 recorded checked.")).to_be_visible()
    expect(field(page, "Slide identifier")).to_be_focused()
    expect(field(page, "Slide identifier")).to_have_value("")
    assert camera.released == [True]
    [request] = [request for request in camera.requests if request.method == "POST"]
    assert request.url == camera.post
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.post_data, keep_blank_values=True) == {
        "csrfmiddlewaretoken": [camera.csrf],
        "token": ["synthetic-evidence"],
        "identifier": [camera.identifier],
    }
    [reader] = camera.requests[: camera.requests.index(request)]
    assert reader.url.startswith(urljoin(page.url, "/static/vendor/zxing-"))
    assert reader.method == "GET"


def assert_released(page):
    expect(page.locator("#scan-preview")).to_be_hidden()
    expect(page.get_by_role("button", name="Use camera")).to_have_attribute(
        "aria-expanded", "false"
    )
    assert page.evaluate("tracks.every(track => track.readyState === 'ended')")
    assert page.locator("#scan-preview video").evaluate("video => video.srcObject === null")


@pytest.mark.parametrize("barcode", list(Barcode))
def test_read_one_label_through_the_same_form(page, camera, view, barcode):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    start = page.get_by_role("button", name="Use camera")
    start.focus()
    page.keyboard.press("Enter")
    stop = page.get_by_role("button", name="Stop camera")
    expect(stop).to_be_focused()
    expect(stop).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_label("Camera preview")).to_be_visible()
    expect(page.locator("#scan-camera-status")).to_contain_text("Center one complete")
    assert page.evaluate("tracks.length === 1 && tracks[0].readyState === 'live'")
    constraints = page.evaluate("window.constraints")
    assert constraints["audio"] is False
    assert constraints["video"]["facingMode"]["ideal"] == "environment"
    if view.phone:
        problems = []
        check(page, "Camera preview", problems)
        assert not problems, problems
        assert stop.bounding_box()["width"] >= 44

    # Rasterize exactly the symbol that 08 sends to its PDF renderer, including quiet zones.
    svg = base64.b64encode(_symbol(camera.identifier, barcode).svg).decode()
    page.evaluate("args => showLabel(args)", [f"data:image/svg+xml;base64,{svg}", view.phone])
    assert_post(page, camera)
    assert page.console_errors == []


@pytest.mark.parametrize(
    "name,message",
    [("NotAllowedError", "Camera access was denied."), ("NotFoundError", "No camera was found.")],
)
def test_unavailable_camera_returns_to_the_manual_field(page, camera, name, message):
    page.evaluate(
        """name => {
            navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("", name); };
        }""",
        name,
    )
    page.get_by_role("button", name="Use camera").click()
    expect(page.locator("#scan-camera-status")).to_have_text(
        message + " Type the identifier or use a scanner."
    )
    assert_released(page)
    manual = field(page, "Slide identifier")
    expect(manual).to_be_focused()
    manual.fill(camera.identifier)
    manual.press("Enter")
    assert_post(page, camera)
    assert page.console_errors == []


def test_cancel_pending_access_and_restart_before_the_old_stream_arrives(page, camera):
    page.evaluate("""() => {
        navigator.mediaDevices.getUserMedia = () => new Promise(resolve => {
            window.finish = async () => resolve(await openFeed());
        });
    }""")
    start = page.get_by_role("button", name="Use camera")
    start.click()
    expect(page.locator("#scan-camera-status")).to_have_text("Waiting for camera access…")
    page.get_by_role("button", name="Stop camera").click()
    expect(field(page, "Slide identifier")).to_be_focused()
    page.evaluate("() => { navigator.mediaDevices.getUserMedia = openFeed; }")
    start.click()
    expect(page.get_by_label("Camera preview")).to_be_visible()
    page.evaluate("finish()")
    assert page.evaluate("tracks.length === 2 && tracks[1].readyState === 'ended'")
    assert page.evaluate("tracks[0].readyState === 'live'")
    page.keyboard.press("Escape")
    assert_released(page)
    expect(field(page, "Slide identifier")).to_be_focused()
    assert len([request for request in camera.requests if "/vendor/zxing-" in request.url]) == 1
    assert not any(request.method == "POST" for request in camera.requests)
    assert page.console_errors == []


def test_cancel_during_load_then_retry_with_an_unreadable_frame(page, camera):
    manual = field(page, "Slide identifier")
    manual.fill("partial")
    start = page.get_by_role("button", name="Use camera")
    # Stop in the very same turn, before the local script can load and ask for a stream.
    start.evaluate("""button => {
        button.click();
        button.click();
        return new Promise((resolve, reject) => {
            const script = document.querySelector('script[src*="/vendor/zxing-"]');
            script.addEventListener("load", () => resolve());
            script.addEventListener("error", reject);
        });
    }""")
    assert page.evaluate("window.ZXing !== undefined")
    assert page.evaluate("window.constraints === undefined")
    assert_released(page)
    expect(manual).to_be_focused()

    page.evaluate("""() => {
        CanvasRenderingContext2D.prototype.drawImage = () => { throw new Error(); };
    }""")
    start.click()
    expect(page.locator("#scan-camera-status")).to_have_text(
        "The camera could not read the label. Type the identifier or use a scanner."
    )
    assert page.evaluate("tracks.length === 1")
    assert_released(page)
    expect(manual).to_be_focused()
    expect(manual).to_have_value("partial")
    assert not any(request.method == "POST" for request in camera.requests)
    assert page.console_errors == []


def test_camera_releases_on_manual_entry_backgrounding_navigation_and_track_loss(page, camera):
    start = page.get_by_role("button", name="Use camera")
    for event in (
        "document.querySelector('[name=identifier]').focus()",
        """Object.defineProperty(document, 'hidden', {value: true, configurable: true});
           document.dispatchEvent(new Event('visibilitychange')); delete document.hidden;""",
        "window.dispatchEvent(new Event('pagehide'))",
        "tracks.at(-1).dispatchEvent(new Event('ended'))",
    ):
        start.click()
        expect(page.locator("#scan-camera-status")).to_contain_text("Center one complete")
        page.evaluate(event)
        assert_released(page)
    expect(page.locator("#scan-camera-status")).to_contain_text("The camera disconnected.")
    assert not any(request.method == "POST" for request in camera.requests)
    assert page.console_errors == []
