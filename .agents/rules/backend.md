# Backend rules

The principles are in `AGENTS.md` (rules 2–4): conventions, attributable history and exact
values, authorization on every read and write with the audit event committed alongside. This
file names the code that implements them. Reuse it; don't write a second version.

- **Who may act.** Use `accounts/roles.py`: `require_role(user, *roles)` / `has_role` for staff
  roles (`ROLES`; admin implies the seven `OPERATIONAL_ROLES`), `require_staff` for any staff role,
  and `require_capability(user, codename)` / `has_capability` for an explicit capability
  (`CAPABILITIES`; the frame has one, `view_patient_information`: add another, with a migration for
  its permission on `accounts.User`, where a step needs a named person rather than a role). A capability is held by the account or
  one of its groups; no role, admin or superuser implies it, and a client portal account never
  holds one. App role sets live in `<app>/permissions.py` (`clients/permissions.py`:
  `MANAGE_ROLES`, `require_client_manager`). Check inside the service, not only in the view. A
  hidden button or admin access is never the gate.
- **Client ownership.** Portal views use `client_required` and build every queryset with
  `client_scope(queryset, user)` (`clients/portal.py`), which starts from `user.client_id`.
  Where a portal account is limited to some sites, read through `portal_sites(user)` and
  `portal_contacts(user)`, which apply the account's current access (`current_access`) and so
  give nothing when the grant has ended. Return 404 for another client's record, never a
  filtered-out 200. Staff accounts have `client_id is None` and are refused by `client_required`;
  client accounts never hold roles.
- **Change and audit commit together.** Decorate the service with `@transaction.atomic`, lock
  with `select_for_update()`, recheck the state, change it, then call
  `core.audit.record_event(actor=, action=, obj=, before=, after=, reason=)`, which raises outside
  a transaction. Use `core.audit.snapshot(obj)` for before/after, never on account or credential
  models. `clients/services.py` is the worked example (`create_client`, `update_client`,
  `add_contact`, `update_contact`, `create_site`, `update_site`): a reason is required on update,
  and an update that changes nothing is refused.
- **Concurrent edits.** Configuration edit forms use `core/concurrency.py`: `protect_form(form,
  instance)` adds the original-state token, and `check_original_state(instance, expected)` rejects
  a stale save while keeping the input. Records with a counter use `expected_revision`
  (`clients.services.update_client`). Recheck after locking and before writing.
- **Forms and lists.** Forms derive from `core/forms.py` (`StyledForm`, `GroupedForm` for
  sectioned layouts, `StaffChoiceField`, `SearchFilter`, `ActiveFilter`, `REASON_HELP`). List
  pages call `core.lists.list_response(...)` with a column map, search fields, `filter_fields`
  and a `refine` callable for filters that are not a plain match; an invalid filter shows no rows.
- **Remote select lookups.** Register in `core/lookups.py`: the lookups are `clients`,
  `active-clients`, `portal-contacts`, `staff` and `role-holders`; add one with
  `register(Lookup("<name>", staff(lambda request: …), SEARCH_FIELDS, ordering))`, or
  `portal_client(...)` for portal lists. The form's `ModelChoiceField` queryset still validates.
- **Per-user presentation** is `core/preferences.py` (`grid:<grid>:v<n>`, `page:<view name>`,
  `nav.collapsed`, `whats_new.seen`). It is presentation only and never widens a queryset.
- **Dates and clocks.** `core.due.due_state` decides overdue and soon for dated obligations. Don't
  reimplement it in a view or template. New form input and displayed times use the deployment
  `TIME_ZONE`.
- **Choices and addresses.** Addresses are international free text (street lines, city, "State,
  province or region", postal code, country): no list of states, provinces or postal formats, and
  no single country's identifier, payer, code set, date or name format. A field that takes the laboratory's
  own wording from suggestions uses `core.widgets.ListOrOtherField`; a choice a laboratory decides
  (a stain, a specimen type, a code) is data the laboratory enters, not a list in code.
- **Patient information.** A model field that holds a patient's identifying details (a name, a date
  of birth, a record number, an address) is marked once with `core.patient_information.mark(...)`,
  where its app is ready; the frame then keeps its value out of audit payloads, kept typing and
  email, and the request and sign-in logs hold no form value to begin with. Staff see such a field
  only with `view_patient_information` (`require_capability`, never a role), one reveal at a time
  through `core.reveal_confirmation.may_reveal`, with each read noted by `core.access.note`. A
  notice names a case number only: reports and patient details never travel by email. A page that
  shows patient information answers `no-store` (every answer to a signed-in session does). The
  safeguards and what arrives with the first patient record are in `docs/safeguards.md`.
- **Files.** A record kind that carries uploaded files registers once in
  `attachments/owners.py` (`register(label, readable=, attachable=, page_url=)`), with the same
  selector the record's own pages use as `readable`. Store files with `attachments.services`
  inside the transaction that saves the change.
- **Scheduled work and email.** A periodic job is a `Job` in `jobs/registry.py` (`JOBS`), run
  by `manage.py run_scheduled_jobs`; a kind of email notice is a `NOTICE_TOPICS` entry whose
  `prepare` function words it, recorded with `jobs.outbox.record` inside the change's
  transaction. Don't add a second scheduler or send mail outside the outbox.
- **Migrations.** Additive and backward compatible while old and new code overlap. Add nullable
  or defaulted fields and backfill in a separate step. A destructive change is staged across
  releases. Never edit a merged migration, and keep `makemigrations --check` clean.
- **Structure.** Domain logic lives in the app's `services.py` or named domain modules and reads
  in `selectors.py` when they grow. No generic service or repository base classes, and no
  workflow DSL.
- **Tests** go in `<app>/tests/` (cross-cutting ones in `tests/`), using the app's `conftest.py`
  fixtures. Cover the allowed and the refused role, another client's user, the audit event and
  the stale-edit path. List pages keep a query budget with more rows than one page
  (`CaptureQueriesContext` or `django_assert_max_num_queries`).
