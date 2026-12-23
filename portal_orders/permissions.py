"""Staff who receive specimens read the orders clients submit. The patient's details are on the
requisition, which also needs Can view patient information (core.patient_information.may_view)."""

from cases.permissions import KEEPER_ROLES, can_accession, require_accessioner

READER_ROLES = KEEPER_ROLES
can_read = can_accession
require_reader = require_accessioner
