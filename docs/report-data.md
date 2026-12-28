# Report data files

Each signed report version can be downloaded as a JSON file as well as a PDF. The file states what
the PDF of that version prints, read from the same signed record, so another system can take the
report in without reading a PDF. This page describes the format for the people who write that
system. Staff and client steps are in the
[workflow guide](workflows.md#download-a-report-as-data).

An [export target](workflows.md#send-signed-reports-to-another-system) receives the same file in a
folder when a report is signed.

The file contains patient information. Handle it like the PDF.

## The file

- One JSON object in UTF-8, named after the version: `S26-000123-R1.json`.
- The same version gives the same file under the same release of the software. A later release can
  add keys. The report itself never changes: a correction is a new version with its own file.
- An addendum or amendment repeats the findings it shares with earlier versions, as its PDF does.
- The file carries no signature or checksum. The PDF and the signed record in the application stay
  the reference.

## Versions of the format

`format` is `pl.report-data/1`. Check it before reading anything else, and refuse a value you do not
know.

A later release can add a key, a section or a value to a list below without changing the number:
ignore keys you do not know, and send a section or value you do not know to a person. Removing or
renaming a key, or changing what one means, makes a new format with the next number.

## Values

- `null` means the report has no such value. A list is empty, not `null`.
- Text is the wording as entered. The PDF prints the same text in Unicode's composed form (NFC).
- A `..._at` value is an ISO 8601 date and time with its offset from UTC, as precise as the record.
  The PDF prints some of these to the minute.
- Dates are `YYYY-MM-DD`. `collected_time` is `HH:MM` in the laboratory's local time,
  without an offset.
- Numbers that carry a sign or decimal places, such as a proportion, are text, exactly as entered.
- A part is named by its letter, as in `parts`.
- Where a table below lists the values a key can have, they are fixed. All other text is for people.

## Top-level keys

| Key | Contents |
| --- | --- |
| `format` | `pl.report-data/1` |
| `report` | `number`; `kind`: `original`, `addendum` or `amendment`; `signature`; `findings_from`: on an addendum, the number, kind and signature of the version whose findings it repeats; `remote_reviews`: the `version` and site `code` of each remote review the report prints |
| `laboratory` | `name` and `address`, a list of lines |
| `patient` | `number`, `family_name`, `given_names`, `identifier` (`scheme`, `issuer`, `value`), `sex`, `age_at_collection` (`value`; `unit`: `years`, `months` or `days`; `estimated`) and `demonstration` |
| `case` | `number`, `demonstration`, `collected_on`, `collected_time`, `received_at` |
| `client` | `name` and `site` of the client. On a report with a `consultation` section, this is the referring laboratory |
| `clinician` | The ordering clinician's name. On a report with a `consultation` section, the referring pathologist's |
| `parts` | For each part: its letter `part`, its `site` and `laterality` |
| `section_codes` | The set of codes the sections use: the code system's address `system`, or `null` for the laboratory's own codes, and the set's `revision`. `null` when the laboratory had set none |
| `sections` | The sections the PDF prints, in the order of the next table |

`demonstration` is true for the invented records of a demonstration. Never file one as a patient's
report.

A `signature` has its `meaning`, the `signer`'s name and `signed_at`.

## Sections

Each section has `section`, its fixed key; `code`, the laboratory's code for it, or `null`; `title`,
an English heading for people; and the keys below. A section the PDF leaves out is left out. Read a
section by its fixed key, or by the code agreed with the laboratory. Never read it by title or
position.

| `section` | Keys |
| --- | --- |
| `consultation` | `outside_case_number`; `parts`: the `part` and its received `items` (`identifier`, `kind`, `status`) |
| `amendment` | `replaces`, `source`, `category` (`code`, `name`), `reason`, `changed_fields` |
| `send_out_correction` | `test`, `performing_laboratories` (`name`, `address`), `summary`, `withdrawn`, `correction` |
| `addendum` | `number`, `supplements`, `historical`, `text`, `send_out` (`test`, `performing_laboratories`, `summary`), `further_work_results`, `markers`, `signature` |
| `gynecologic_screening` | `interpretation`; `parts` (`part`, `preparation`, `slides`, `adequacy`); `screened_by`, `screened_at`; `release_route`: `direct` or `confirmation`; `original_release` (`version`, `signer`, `signed_at`) |
| `diagnosis` | `entries`: the `parts` a diagnosis covers, `diagnosis`, `comment` |
| `clinical_results` | `specimens`: the `part`, its `specimen_type`, whether it was `rejected`, and its `tests` (`code`, `name`, `results`, `corrections`), as described below. Takes the place of `diagnosis` on a clinical case |
| `call_log` | `placement`: `before_signature` or `after_diagnoses`; `entries` (`occurred_at`, `method`: `phone` or `in_person`, `communicated_by`, `received_by`, `read_back`, `message`) |
| `intraoperative` | `entries`: `number`, `part`, `kind`: `frozen`, `touch` or `gross`, `materials` (`identifier`, `status`), `received_at`, `preliminary_diagnosis`, `deferred`, `reported_by`, `reported_at`, `correlation`: `agreement`, `deferred`, `minor` or `major`, `reviewed_by`, `reviewed_at`, `correction` |
| `markers` | `entries`, as described below |
| `microscopic` | `entries`: `parts`, `text` |
| `cytology` | `original_review` (`version`, `signer`, `signed_at`); `parts`: the `part`, its `preparations` (`code`, `kind`, `slides`) and `adequacy` |
| `gross` | `entries`: `part`, `text` |
| `disposition` | `entries`: `part`, `condition`, `decision`, `disposition` |
| `clinical_history` | `text` |
| `marker_corrections` | `entries`, as described below: corrected results of the addendum an amendment keeps |

- **Marker entry:** `part`, `output`, `kind` (`ihc` or `ish`), `marker` (`code`, `name`,
  `revision`), `result` (the same three keys, or `null` when none was chosen from the list),
  `result_text`, `intensity`, `intensity_unit`, `proportion`, `proportion_unit`, `recorded_by`,
  `recorded_at`, `correction` and `superseded_by`. A corrected result has `null` for `recorded_by` and
  `recorded_at`, as on the PDF.
- **`superseded_by`** is `null` when this version carries no correction of the result. An
  amendment that replaces this version can still correct it. An amendment keeps its addendum as
  signed, so a corrected result is still in `addendum`, naming here the version that corrected it:
  this one, or an earlier amendment whose correction this one keeps.
  Do not file it: use the entry with the same `output` in `marker_corrections`.
- **Clinical result:** `name`, `value`, `unit` and `not_given`. `value` is the text the PDF prints: a
  number with the decimal places its test sets, a limit in words such as `Less than 5`, a choice or a
  text. `not_given` is the reason a result could not be given, and `value` is then `null`. Both are
  `null` when an optional text was left empty. A rejected specimen has no tests.
- **`corrections`** of a clinical test lists the amendments that corrected its result, oldest first, and is
  empty when none did. `version` is the amendment's number and `replaced_results` the results it changed,
  as they were before. Do not file them as results: `results` is always complete and current.
- **Interpretation and adequacy:** `wording` and `correction`.
- **`correction`:** `null`, or the `version` that corrected the value, `corrected_by` and
  `corrected_at`.
- **`historical`** is true for an addendum kept for the record after an amendment corrected or
  withdrew its send-out summary. The current wording is in `send_out_correction`.

## Section codes

The software ships no codes. A laboratory enters its own under **Setup** > **Report section codes**,
or codes from a system it has a licence to use, and names that system's address.

A change makes a new revision that applies to reports signed after it. Earlier versions keep the
codes in force when they were signed, or none.

## Example

Shortened, with invented values.

```json
{
  "format": "pl.report-data/1",
  "report": {
    "number": "S26-000123-R1",
    "kind": "original",
    "signature": {
      "meaning": "Signed out",
      "signer": "Example Pathologist",
      "signed_at": "2026-12-24T09:30:00.000000+00:00"
    },
    "findings_from": null,
    "remote_reviews": []
  },
  "section_codes": {"system": "https://example.org/section-codes", "revision": 1},
  "sections": [
    {
      "section": "diagnosis",
      "code": "EXAMPLE-DX",
      "title": "Diagnosis",
      "entries": [
        {"parts": ["A"], "diagnosis": "Seborrheic keratosis.", "comment": null}
      ]
    }
  ]
}
```
