# Developer B: batch 755/756/768/767

This change is the dispatch side only. The Production environment must keep its
main-only policy. Do not dispatch until the release owner provisions a separately
reviewed restricted broker on a dedicated trusted Linux runner. A shared runner
label alone is not an authorization boundary. Do not grant the runner SSH,
Docker, sudo or database administration rights.

The broker at /usr/local/libexec/dfcy-dev-b-release must authenticate the
workflow, actor, repository, reviewed main SHA, environment and unique run ID
independently of caller JSON. No trust in local arguments alone. Refuse replay.
Accept only preflight and release, reading one JSON object on stdin. binding
contains control, repository, run, manifest, heads, approvals and targets.
The manifest digest must resolve to an independently authorized immutable
combined artifact, not a user-supplied path or an individual PR zip.

Require a single reviewed views.py, preserve the numeric-ID guard and existing
outreach_core_detail integration, #746 and #748 sorting. Only update the three
named frontend mappings and their verified assets. Deny migrations, arbitrary
commands, database operations, changes to permissions, runner and timers.
Check active tasks and live hashes under lock. Protect reports and checkpoints.
Stage and validate as a unit; rollback only owned changes on failed health
checks. Never replay unknown outcomes. No bulk collection.

Preflight returns JSON with phase, identical binding, ok=true, baseline and
rollback (SHA256 digests). Release must require expected matching both digests,
repeat the live checks, and return the same evidence plus boolean checks for
runtime, health, permissions, sample, DRJL480537 and collector. Inspect the
authoritative broker receipt before reporting deployment or updating PRs.
Missing broker, approval or evidence blocks release.
