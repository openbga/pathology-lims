"""What the sign page showed: the claim it carries back as `seen`, and what a sign-out compares.

The sign page (reports.views.sign) is drawn from one reading (reports.selectors.preview_content)
and carries a claim of everything it showed whose meaning the signature depends on.
reports.services.sign_out reads the same facts again under its locks and signs nothing when any of
them differs (reports.services.CHANGED), so a form signs only what its operator reviewed:

- `reader`: the account the page was drawn for, the signer it names;
- `case` and `revision`: the case and its revision (cases.models.Case.revision);
- `assignment`: the id of the case's current assignment (signout.models.Assignment), or None. A
  reassignment makes a new one, so a case reassigned and given back is seen too;
- `history`: the case's draft history so far, as the case sequence of its latest revision
  (signout.models.DiagnosisRevision.case_sequence; 0 for none). Every draft added, changed or
  removed takes the next number, so a change undone is seen too;
- `issues`: every requisition deficiency raised and every decision, including a hold lifted
  between preview and signature (requisitions.status.issue_sequence);
- `handoffs`: each send-back to histology and each ready-again (histology.checking.handoffs);
- `work`: histology.checking.histology_work, which grows with every change of the case's
  grossing, blocks, slides (a slide rejected included), gross photographs and every cytology
  part record or screening, including corrections and voids. For a clinical case it also grows
  with every test order, cancellation, result and review (reports.clinical_release.work);
- `sources`: reports.content.sources_claim of the revisions of every row outside the case tree
  that the report prints from (the patient, every one of its identifiers, active or not, and their
  schemes, the client organization, its site, the clinician and the laboratory's profile), and of
  every copy addition and withdrawal, the directory revisions of the current selections, the types
  of a clinical case's specimens, the latest marker result revision, including excluded and
  withdrawn results, and any dispatch revisions and returns of cytology material. A revision moves
  on with every change, so a change made and undone is seen though the text reads the same again;
- `signer`: reports.content.signer_claim of the signer as the report will print them: how many
  history entries of their account can have changed the name, and the name;
- `content`: reports.content.seen_claim of the report's content, a digest keyed with the
  deployment's secret, never the bare checksum.

The claim is issued by the server and signed (django.core.signing, with this page's salt): a value
the server did not issue, or one changed in the browser, reads as None and is refused as out of
date. It holds ids, counts and keyed digests: nothing marked as patient information and no name,
and it travels in the page's form, never in an address.
"""

from dataclasses import asdict, dataclass, fields

from django.core import signing

SALT = "reports.sign.seen"
# A claim this page issues is a few hundred characters; anything far longer is not one.
MAX_LENGTH = 1024
# The order in which differences are named (Seen.differences).
ASPECTS = (
    "reader",
    "case",
    "revision",
    "assignment",
    "history",
    "issues",
    "handoffs",
    "work",
    "sources",
    "signer",
    "content",
)
# The aspects that are keyed digests (64 hexadecimal characters); the others are whole numbers.
DIGESTS = ("sources", "signer", "content")


@dataclass(frozen=True)
class Seen:
    reader: int
    case: int
    revision: int
    assignment: int | None
    history: int
    issues: int
    handoffs: int
    work: int
    sources: str
    signer: str
    content: str

    def differences(self, other):
        """The aspects in which `other` (a Seen) differs from these, in ASPECTS order."""
        return [name for name in ASPECTS if getattr(self, name) != getattr(other, name)]


def _signer():
    # No timestamp: the same reading gives the same claim, and a claim does not expire.
    return signing.Signer(salt=SALT, algorithm="sha256")


def issue(seen):
    """The claim of `seen` as the page carries it: signed text."""
    return _signer().sign_object(asdict(seen))


def _whole(value, *, optional=False):
    return (value is None and optional) or (type(value) is int and 0 <= value <= 2**63 - 1)


def read(value):
    """The Seen a posted claim carries, or None when it is not one this page issued (a forged,
    changed or malformed value, or none)."""
    if not isinstance(value, str) or not value or len(value) > MAX_LENGTH:
        return None
    try:
        data = _signer().unsign_object(value)
    except signing.BadSignature, ValueError:
        return None
    names = [field.name for field in fields(Seen)]
    if not isinstance(data, dict) or sorted(data) != sorted(names):
        return None
    numbers_valid = all(
        _whole(data[name], optional=name == "assignment") for name in names if name not in DIGESTS
    )
    digests_valid = all(isinstance(data[name], str) and len(data[name]) == 64 for name in DIGESTS)
    if not numbers_valid or not digests_valid:
        return None
    return Seen(**data)
