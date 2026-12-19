"""A saved version leaves as a documented file and comes back as a new template, whole or not at
all, with where it came from in its reason."""

import hashlib
import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from catalog import report_template_files as files
from catalog import report_templates as templates
from catalog import services
from catalog.models import CaseKind, CaseType, Procedure, ReportTemplate
from core.models import AuditEvent, Lab

from .conftest import KEEPERS, READ_ONLY
from .test_report_template_services import edit, fields, latest

pytestmark = pytest.mark.django_db


@pytest.fixture
def template(keeper, surgical, punch):
    return templates.create_template(
        actor=keeper, **fields(surgical, procedures={punch.pk: punch.revision}), reason="Add"
    )


def exported(template, sequence=None):
    revision = templates.current_template(template)
    if sequence is not None:
        revision = revision.template.revisions.get(sequence=sequence)
    return json.loads(files.export_file(revision))


def upload(document, name="paper.json"):
    body = document if isinstance(document, bytes) else json.dumps(document).encode()
    return SimpleUploadedFile(name, body, content_type="application/json")


def as_other(document, code="DEMO-B", name="Demo paper elsewhere"):
    """The same file as another installation, where the template code is new, would read it."""
    document["template"] = {**document["template"], "code": code, "name": name}
    return document


def read(document):
    return files.read_file(upload(document))


def bring_in(actor, document, note=""):
    preview = files.preview_import(actor=actor, read=read(document))
    return files.import_template(
        actor=actor,
        read=preview.read,
        note=note,
        **{name: dict(rows) for name, rows in preview.reviewed.items()},
    )


def shape(definition):
    """Wording, order, types and conditions by position, without keys."""
    positions = {}
    for n, section in enumerate(definition.sections):
        for j, item in enumerate(section.items):
            positions[item.key] = (n, j)
            for k, option in enumerate(item.options):
                positions[option.key] = k
    return [
        (
            section.name,
            [
                (
                    item.question,
                    item.kind,
                    item.required,
                    item.unit,
                    [option.label for option in item.options],
                    item.condition
                    and (positions[item.condition.item_key], positions[item.condition.option_key]),
                )
                for item in section.items
            ],
        )
        for section in definition.sections
    ]


def test_export_names_scope_by_code_and_the_laboratory_as_source(keeper, template):
    Lab.objects.update_or_create(pk=1, defaults={"name": "Example Pathology Laboratory"})
    document = exported(template)
    saved = latest(template)
    assert document["format"] == "pl.report-template-file/1"
    assert document["source"]["laboratory"] == "Example Pathology Laboratory"
    assert document["source"]["code"] == "DEMO-A"
    assert document["source"]["version"] == 1
    assert document["template"]["case_types"] == [{"code": "SURG", "name": "Surgical pathology"}]
    assert document["template"]["procedures"] == [{"code": "PUNCH", "name": "Punch biopsy"}]
    assert "id" not in json.dumps(document["template"]["case_types"])
    sections = document["template"]["sections"]
    assert [section["key"] for section in sections] == [section.key for section in saved.sections]
    shapes = sections[0]["items"][1]
    assert shapes["condition"] == {
        "item_key": sections[0]["items"][0]["key"],
        "option_key": sections[0]["items"][0]["options"][1]["key"],
    }
    assert document["template"]["protocol_name"] == saved.protocol_name  # exact, not trimmed

    edit(keeper, template, name="Renamed paper")
    assert exported(template, sequence=1)["template"]["name"] == "Demo paper"
    assert exported(template)["source"]["version"] == 2


def test_import_creates_the_same_definition_with_new_keys_and_records_the_source(
    keeper, template, surgical, punch
):
    document = as_other(exported(template))
    raw = json.dumps(document).encode()
    imported = bring_in(keeper, document, note="Shared by the sister laboratory")

    assert (imported.code, imported.name, imported.revision) == (
        "DEMO-B",
        "Demo paper elsewhere",
        1,
    )
    original, copy = latest(template), latest(imported)
    assert shape(copy) == shape(original)
    assert (copy.protocol_name, copy.edition) == (original.protocol_name, original.edition)
    assert [(ref.id, ref.revision) for ref in copy.case_types] == [(surgical.pk, 1)]
    assert [(ref.id, ref.revision) for ref in copy.procedures] == [(punch.pk, 1)]
    old_keys = {item.key for section in original.sections for item in section.items}
    assert old_keys.isdisjoint(item.key for section in copy.sections for item in section.items)

    revision = templates.current_template(imported)
    digest = hashlib.sha256(raw).hexdigest()
    assert revision.reason == (
        f"Imported from a report template file with SHA-256 {digest}. The file gives its source "
        f"as version 1 of DEMO-A, exported {document['source']['exported_at']}.\n"
        "Shared by the sister laboratory"
    )
    event = AuditEvent.objects.get(object_type="catalog.reporttemplate", object_id=str(imported.pk))
    assert (event.action, event.actor, event.reason) == (
        "reporttemplate.created",
        keeper,
        revision.reason,
    )


def test_scope_is_matched_by_code_on_this_installation(keeper, template, surgical, punch):
    document = as_other(exported(template))
    other = CaseType.objects.create(
        code="CYTO", name="Cytology here", kind=CaseKind.SURGICAL, prefix="C"
    )
    document["template"]["case_types"] = [{"code": "cyto", "name": "Cytology at the source"}]
    preview = files.preview_import(actor=keeper, read=read(document))
    assert [(ref.id, ref.name) for ref in preview.definition.case_types] == [
        (other.pk, "Cytology here")
    ]
    assert preview.reviewed == {"case_types": [[other.pk, 1]], "procedures": [[punch.pk, 1]]}
    assert ReportTemplate.objects.count() == 1  # a preview saves nothing


def test_missing_retired_or_repeated_scope_and_a_taken_code_refuse_the_whole_file(
    keeper, template, surgical, punch
):
    services.update_procedure(
        actor=keeper,
        procedure_id=punch.pk,
        expected_revision=1,
        reason="Retire",
        is_active=False,
    )
    document = exported(template)
    document["template"]["case_types"].append({"code": "BONE", "name": "Bone marrow"})
    document["template"]["case_types"].append({"code": "surg", "name": "Again"})
    with pytest.raises(ValidationError) as refusal:
        files.preview_import(actor=keeper, read=read(document))
    assert refusal.value.messages == [
        "No active case type here has the code BONE (the file calls it “Bone marrow”). Add or "
        "restore it, or change the file.",
        "The file lists case type SURG more than once.",
        "No active procedure here has the code PUNCH (the file calls it “Punch biopsy”). Add or "
        "restore it, or change the file.",
        "A report template here already has the code DEMO-A. A file is imported only as a new "
        "template.",
    ]
    assert ReportTemplate.objects.count() == 1


def test_one_invalid_question_refuses_the_whole_file_naming_its_place(keeper, template):
    document = as_other(exported(template))
    sections = document["template"]["sections"]
    sections[1]["items"][0]["unit"] = "cm\nmm"
    sections[1]["items"][2]["kind"] = "scale"
    with pytest.raises(ValidationError) as refusal:
        bring_in(keeper, document)
    assert refusal.value.messages == [
        "Section 2, question 1, unit: Use a single-line unit only for a number."
    ]

    sections[1]["items"][0]["unit"] = "cm"
    sections[0]["items"][1]["condition"] = {
        "item_key": sections[1]["items"][0]["key"],
        "option_key": "nothing",
    }
    with pytest.raises(ValidationError) as refusal:
        files.preview_import(actor=keeper, read=read(document))
    assert refusal.value.messages == [
        "Section 1, question 2, condition: Choose an option from an earlier choice question."
    ]
    assert ReportTemplate.objects.count() == 1


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"\xff\xfe", "not readable"),
        (b'{"format": 1, "format": 2}', "not readable"),
        (b"[NaN]", "not readable"),
        (b"[" * 100000 + b"]" * 100000, "not readable"),
        (b'{"format": "pl.report-template/1", "source": {}, "template": {}}', "the format"),
        (b'{"format": "pl.report-template-file/1"}', "The file: give exactly these entries"),
    ],
)
def test_unreadable_files_are_refused(body, message):
    with pytest.raises(ValidationError, match=message):
        files.read_file(upload(body))


def test_file_shape_is_checked_with_places(template):
    document = exported(template)
    document["template"]["sections"][0]["items"][0]["extra"] = True
    with pytest.raises(ValidationError, match="Section 1, question 1: give exactly these entries"):
        read(document)
    document = exported(template)
    first = document["template"]["sections"][0]["items"][0]
    document["template"]["sections"][1]["items"][0]["key"] = first["key"]
    with pytest.raises(ValidationError, match="Section 2, question 1, key: give each section"):
        read(document)
    document = exported(template)
    document["source"]["laboratory"] = "Line\nbreak"
    with pytest.raises(ValidationError, match="Source laboratory: give one line"):
        read(document)
    with pytest.raises(ValidationError, match="larger than 1024 KB"):
        files.read_file(upload(b" " * (files.MAX_BYTES + 1)))


def test_only_keepers_preview_and_import(make_user, keeper, template):
    reader = make_user("reader", "histotechnologist")
    document = as_other(exported(template))
    with pytest.raises(PermissionDenied):
        files.preview_import(actor=reader, read=read(document))
    preview = files.preview_import(actor=keeper, read=read(document))
    with pytest.raises(PermissionDenied):
        files.import_template(
            actor=reader,
            read=preview.read,
            **{name: dict(rows) for name, rows in preview.reviewed.items()},
        )
    assert ReportTemplate.objects.count() == 1


# Pages


def url(route, *args):
    return reverse(f"catalog:report-template-{route}", args=args)


@pytest.mark.parametrize("role", KEEPERS + READ_ONLY)
def test_staff_download_any_version(client, make_user, keeper, template, role):
    edit(keeper, template, name="Renamed paper")
    client.force_login(make_user("someone", role))
    detail = client.get(url("detail", template.pk))
    assert url("file", template.pk, 2).encode() in detail.content
    assert b"Download template file" in detail.content
    version = client.get(url("version", template.pk, 1))
    assert url("file", template.pk, 1).encode() in version.content

    response = client.get(url("file", template.pk, 1))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json; charset=utf-8"
    assert response["Content-Disposition"] == (
        'attachment; filename="report-template-DEMO-A-version-1.json"'
    )
    assert "no-store" in response["Cache-Control"]
    assert json.loads(response.content)["template"]["name"] == "Demo paper"
    assert client.get(url("file", template.pk, 3)).status_code == 404
    assert client.post(url("file", template.pk, 1)).status_code == 405

    imported = client.get(url("import"))
    assert imported.status_code == (200 if role in KEEPERS else 403)
    listing = client.get(url("list"))
    # The button, not the page help, which names it for every role.
    assert bool(listing.context["import_url"]) == (role in KEEPERS)
    assert (url("import").encode() in listing.content) == (role in KEEPERS)


def test_portal_and_anonymous_cannot_download_or_import(client, portal_user, template):
    file_url = url("file", template.pk, 1)
    for target in (file_url, url("import")):
        assert client.get(target).status_code == 302
    client.force_login(portal_user)
    for target in (file_url, url("import")):
        assert client.get(target).status_code in (403, 404)


def test_choose_review_and_import_a_file(client, keeper, template):
    client.force_login(keeper)
    start = client.get(url("import"))
    assert b"Preview import" in start.content
    document = as_other(exported(template))
    preview = client.post(url("import"), {"file": upload(document)})
    assert preview.status_code == 200
    page = preview.content.decode()
    assert "Review before importing" in page
    assert "Surgical pathology (SURG, revision 1)" in page
    assert "Version 1 of DEMO-A, exported" in page
    assert "Import report template" in page
    assert ReportTemplate.objects.count() == 1

    token = preview.context["form"]["upload"].value()
    done = client.post(url("import"), {"upload": token, "note": "From the sister laboratory"})
    imported = ReportTemplate.objects.get(code="DEMO-B")
    assert done.status_code == 302
    assert done["Location"] == url("detail", imported.pk)
    detail = client.get(done["Location"]).content.decode()
    assert "Report template imported as version 1." in detail
    assert "Imported from a report template file with SHA-256" in detail
    assert "From the sister laboratory" in detail

    again = client.post(url("import"), {"upload": token, "note": ""})
    assert again.status_code == 200
    assert "already uses this code" in again.content.decode()
    assert again.context["preview"] is None
    assert ReportTemplate.objects.count() == 2


def test_a_scope_change_after_the_preview_shows_the_file_again(client, keeper, template, surgical):
    client.force_login(keeper)
    preview = client.post(url("import"), {"file": upload(as_other(exported(template)))})
    token = preview.context["form"]["upload"].value()
    services.update_case_type(
        actor=keeper,
        case_type_id=surgical.pk,
        expected_revision=1,
        reason="Rename",
        name="Surgical pathology here",
    )
    refused = client.post(url("import"), {"upload": token, "note": "Kept"})
    assert refused.status_code == 200
    page = refused.content.decode()
    assert "Case types: The list changed." in page
    assert "Surgical pathology here (SURG, revision 2)" in page
    assert refused.context["form"]["note"].value() == "Kept"
    assert ReportTemplate.objects.count() == 1

    retoken = refused.context["form"]["upload"].value()
    assert client.post(url("import"), {"upload": retoken}).status_code == 302
    assert ReportTemplate.objects.count() == 2


def test_a_tampered_or_borrowed_preview_is_refused(client, make_user, keeper, template):
    client.force_login(keeper)
    preview = client.post(url("import"), {"file": upload(as_other(exported(template)))})
    token = preview.context["form"]["upload"].value()
    tampered = client.post(url("import"), {"upload": token[:-2] + "xx"})
    assert tampered.status_code == 200
    assert files.EXPIRED in tampered.content.decode()
    assert b"Preview import" in tampered.content

    client.force_login(make_user("other", "supervisor"))
    borrowed = client.post(url("import"), {"upload": token})
    assert files.EXPIRED in borrowed.content.decode()
    assert ReportTemplate.objects.count() == 1


def test_a_refused_file_stays_on_the_file_field(client, keeper, template):
    client.force_login(keeper)
    refused = client.post(url("import"), {"file": upload(exported(template))})
    assert refused.status_code == 200
    assert refused.context["preview"] is None
    assert refused.context["form"].errors["file"] == [
        "A report template here already has the code DEMO-A. A file is imported only as a new "
        "template."
    ]
    assert client.post(url("import"), {}).context["form"].errors["file"]


def test_imported_procedures_restrict_scope_as_the_editor_does(keeper, template, punch):
    document = as_other(exported(template))
    imported = bring_in(keeper, document)
    assert (
        templates.offered_template_revisions(latest(imported).case_types[0].id, punch.pk)
        .filter(template=imported)
        .exists()
    )
    other = Procedure.objects.create(code="SHAVE", name="Shave biopsy")
    assert (
        not templates.offered_template_revisions(latest(imported).case_types[0].id, other.pk)
        .filter(template=imported)
        .exists()
    )


@pytest.mark.parametrize("bad", ["SU\x00RG", "SURG\ud800", "\u202eGRUS", "", "X" * 21])
@pytest.mark.parametrize("where", ["case type code", "case type name", "template code"])
def test_codes_and_names_the_database_cannot_hold_are_refused_with_their_place(
    client, keeper, template, bad, where
):
    document = as_other(exported(template))
    if where == "case type code":
        document["template"]["case_types"][0]["code"] = bad
    elif where == "case type name":
        if bad in ("", "X" * 21):
            bad = "X" * 121  # a name may be blank but has a limit
        document["template"]["case_types"][0]["name"] = bad
    else:
        document["template"]["code"] = bad
    body = json.dumps(document).encode("utf-8", "surrogatepass")
    expected = "Code: give one line" if where == "template code" else "Case types, entry 1: give"
    with pytest.raises(ValidationError, match=expected):
        files.read_file(upload(body))
    client.force_login(keeper)
    page = client.post(url("import"), {"file": upload(body)})
    assert page.status_code == 200
    assert page.context["preview"] is None
    assert ReportTemplate.objects.count() == 1


def test_source_lines_and_an_exported_laboratory_name_read_back(keeper, template):
    Lab.objects.update_or_create(pk=1, defaults={"name": "Example\tPathology  Laboratory"})
    document = exported(template)
    assert document["source"]["laboratory"] == "Example Pathology Laboratory"
    assert read(document).source.laboratory == "Example Pathology Laboratory"
    for entry, value in (("code", " "), ("exported_at", ""), ("laboratory", "A\u202eB")):
        changed = exported(template)
        changed["source"][entry] = value
        with pytest.raises(ValidationError, match=f"Source {entry}: give one line"):
            read(changed)


def test_a_refused_note_keeps_the_review(client, keeper, template):
    client.force_login(keeper)
    preview = client.post(url("import"), {"file": upload(as_other(exported(template)))})
    token = preview.context["form"]["upload"].value()
    refused = client.post(url("import"), {"upload": token, "note": "n" * 2001})
    assert refused.status_code == 200
    assert refused.context["preview"] is not None
    assert refused.context["form"].errors["note"]
    assert "Review before importing" in refused.content.decode()
    assert ReportTemplate.objects.count() == 1


def test_names_with_joiners_read_back_and_codes_refuse_them(keeper, template):
    name = (
        "\u0622\u0632\u0645\u0627\u06cc\u0634\u06af\u0627\u0647\u200c\u0646\u0645\u0648\u0646\u0647"
    )
    Lab.objects.update_or_create(pk=1, defaults={"name": f"{name}\u202e\x07"})
    document = as_other(exported(template))
    assert document["source"]["laboratory"] == name
    document["template"]["case_types"][0]["name"] = name
    assert read(document).source.laboratory == name
    assert files.preview_import(actor=keeper, read=read(document)).definition.case_types
    document["template"]["case_types"][0]["code"] = "SU\u200cRG"
    with pytest.raises(ValidationError, match="Case types, entry 1"):
        read(document)
