# Agency Platform (Phase 11.1-11.3)

## The core design decision: no new tenancy model

CLAUDE.md's own instruction: "Avoid recreating existing multi-tenancy
infrastructure." Phase 1's `Membership` table (`workspace_id, user_id,
role`) already permits a user to belong to any number of workspaces
with independent roles — an agency's team member already *can* have
`editor` in one client's workspace and `viewer` in another's, with zero
new code. What was actually missing was a way to **group** a set of
client workspaces under one agency identity for a consolidated view —
that is all `AgencyClientLink` is: bookkeeping, not an access grant.

**The property every test in `test_agency_platform.py` exists to prove**:
an `AgencyClientLink` row linking an agency workspace to a client
workspace never, by itself, grants any data access. Every read in
`rankseo/api/agency.py` re-derives the visible client set via
`_client_workspaces_visible_to`, which joins the link table against the
requesting user's own real `Membership` row in each client workspace.
Two agency team members, both full members of the same agency
workspace, see different (or zero) clients depending on which client
workspaces they individually have a `Membership` row in —
`test_different_agency_user_without_membership_sees_nothing` proves this
directly, not just for the agency as a whole.

## What's built

- `Workspace.kind` gained a third value, `'agency'` (alongside
  `'live'`/`'demo'`) — a real migration gotcha caught here: Alembic's
  autogenerate does **not** diff `CheckConstraint` content changes (it
  only detects a constraint being added/dropped by name), so widening
  this constraint had to be added to the migration by hand. Documented
  in the migration file's own comment and in `docs/HANDOFF.md`, since
  it's a general lesson, not a one-off.
- `/workspaces/{id}/agency/clients` (link/unlink a client — agency-owner
  only) and `/workspaces/{id}/agency/dashboard` (consolidated site
  counts, pending opportunities, active experiments, average technical
  health, connected connectors, last activity — per client, only for
  clients the requester can actually see).
- Client reporting reuses Phase 10's existing ROI CSV builder, scoped to
  a specific accessible client's first site — not a new report format.
- Invitations, role-based access, and read-only client access need no
  new code: they are the existing `/workspaces/{id}/members` invite
  endpoint (Phase 1) called against the specific client workspace,
  and the existing `viewer` role.

## What's not built this batch

- A dedicated "add team member to multiple clients at once" bulk-invite
  endpoint — each client still needs its own invite call today. A
  thin convenience wrapper, not a new permission model, if ever needed.
- Agency branding beyond `ClientReportConfig`'s stored fields
  (`brand_name`, `brand_logo_url`) — the model exists; rendering a
  branded PDF/HTML report from it is not implemented.
- Scheduled report generation (`schedule_frequency` exists on the model
  as a configuration field; nothing currently reads it on a cron).

See `docs/FEATURE_COMPLETENESS.md` for the full register.
