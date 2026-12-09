"""Fixtures for attachment tests: staff and portal accounts of each audience, client organizations
and sites as the records files are attached to, and synthetic files built in memory. No real data.

The frame has no record of its own that carries files, so the tests register the kinds
`clients.client` and `clients.clientsite` in attachments.owners, the way a feature app registers
its record from AppConfig.ready(): staff with a role read them all, a portal account reads what
clients.portal gives it."""

import io
import zipfile

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from accounts.models import User
from accounts.roles import effective_roles
from attachments import owners
from attachments.inspection import inspect_bytes
from clients.models import Client, ClientSite, PortalAccess
from clients.portal import portal_sites

PASSWORD = "test-password-729!"


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def image_bytes(fmt="PNG", size=(40, 30), mode="RGB"):
    buffer = io.BytesIO()
    Image.new(mode, size, "white").save(buffer, format=fmt)
    return buffer.getvalue()


def pdf_bytes():
    """A minimal, well-formed one-page PDF with a cross-reference table."""
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


PDF = pdf_bytes()

_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_MAIN = {
    "word/document.xml": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Synthetic letter</w:t></w:r></w:p></w:body></w:document>",
    ),
    "xl/workbook.xml": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheets/></workbook>",
    ),
}


def ooxml_bytes(part="word/document.xml", extra=(), content_types=None, main=None):
    """A minimal Word or Excel package: content types, package relationships and the main part."""
    content_type, body = _MAIN[part]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as package:
        package.writestr(
            "[Content_Types].xml",
            content_types
            or f'<Types xmlns="{_PACKAGE}/content-types"><Override PartName="/{part}" '
            f'ContentType="{content_type}"/></Types>',
        )
        package.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="rId1" '
            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            f'officeDocument" Target="{part}"/></Relationships>',
        )
        package.writestr(part, body if main is None else main)
        for name in extra:
            package.writestr(name, b"x")
    return buffer.getvalue()


SAMPLES = {
    "scan.pdf": PDF,
    "photo.png": image_bytes("PNG"),
    "photo.jpg": image_bytes("JPEG"),
    "photo.jpeg": image_bytes("JPEG"),
    "anim.gif": image_bytes("GIF", mode="P"),
    "pic.webp": image_bytes("WEBP"),
    "scan.tiff": image_bytes("TIFF"),
    "notes.txt": b"Synthetic note, TEST only.\n",
    "results.csv": b"\xef\xbb\xbfsample,value\nSMP-TEST-1,4.2\n",
    "letter.docx": ooxml_bytes("word/document.xml"),
    "sheet.xlsx": ooxml_bytes("xl/workbook.xml"),
}


def upload(name, data, content_type="application/octet-stream"):
    return SimpleUploadedFile(name, data, content_type=content_type)


def png_file(name="photo.png"):
    return inspect_bytes(name, SAMPLES["photo.png"])


def _is_staff(user):
    return bool(effective_roles(user))


def _clients_readable(user):
    if user.client_id is not None:
        return Client.objects.filter(pk=user.client_id)
    return Client.objects.all() if _is_staff(user) else Client.objects.none()


def _clients_attachable(user, record):
    if user.client_id is not None:
        return record.pk == user.client_id
    return _is_staff(user)


def _sites_readable(user):
    if user.client_id is not None:
        return portal_sites(user)
    return ClientSite.objects.all() if _is_staff(user) else ClientSite.objects.none()


def _sites_attachable(user, record):
    return user.client_id is None and _is_staff(user)


@pytest.fixture(autouse=True)
def owner_kinds():
    """Register the two kinds of record files are attached to in these tests, and remove them."""
    owners.register(
        "clients.client",
        readable=_clients_readable,
        attachable=_clients_attachable,
        page_url=lambda record, user: reverse("clients:client-detail", args=[record.pk]),
    )
    owners.register(
        "clients.clientsite",
        readable=_sites_readable,
        attachable=_sites_attachable,
        page_url=lambda record, user: reverse("clients:client-detail", args=[record.client_id]),
    )
    yield
    owners.unregister("clients.client")
    owners.unregister("clients.clientsite")


@pytest.fixture
def make_user(db):
    def make(name, *roles, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


@pytest.fixture
def agent(make_user):
    return make_user("agent", "client_services")


@pytest.fixture
def supervisor(make_user):
    return make_user("supervisor", "supervisor")


@pytest.fixture
def technologist(make_user):
    return make_user("histotechnologist", "histotechnologist")


@pytest.fixture
def clinic(db):
    return Client.objects.create(name="Example Dermatology Clinic", account_number="EXDERM")


@pytest.fixture
def hospital(db):
    return Client.objects.create(name="Example Regional Hospital", account_number="EXHOSP")


@pytest.fixture
def north(hospital):
    return ClientSite.objects.create(client=hospital, code="NORTH", name="North campus")


@pytest.fixture
def south(hospital):
    return ClientSite.objects.create(client=hospital, code="SOUTH", name="South surgery center")


@pytest.fixture
def clinic_portal(make_user, clinic):
    user = make_user("clinic_portal", client=clinic)
    PortalAccess.objects.create(user=user, client=clinic, whole_organization=True)
    return user


@pytest.fixture
def north_portal(make_user, hospital, north):
    user = make_user("north_portal", client=hospital)
    access = PortalAccess.objects.create(user=user, client=hospital, whole_organization=False)
    access.sites.add(north)
    return user
