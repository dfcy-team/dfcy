# Outreach cycle metrics pilot

The detail card shows separate sent-recipient, applicant and approved-creator counts.
Application and approval populations are deduplicated by creator. Sample fulfillment
counts are not used as substitutes. A missing count or zero denominator leaves the
corresponding percentage blank.

## Preconditions

- Apply the source migration on the release branch after checking its actual migration heads.
- Pick a new TikTok outreach task with the exact store and product assigned. A pending
  task must be captured before the first outreach on the same Beijing calendar date.
- The operator must have task management and live integration read access for the
  store, and the active store authorization must have Affiliate read access.
- An existing task without original evidence cannot be backfilled from the current
  cumulative product listing. If different tasks cover the same store and product
  at overlapping times, confirm that counting product-level organic applications
  in each task matches the reporting definition.

## Aliyun single-task rollout

1. Verify a fresh successful backup with the installed backup service. A waiting
   or failed admission is not a backup. Keep the current application image,
   unrelated frontend import-map entries, and active runtime hotfixes intact.
2. Verify production's existing influencer, masterdata, and tenant migration
   dependencies. The targeted plan must contain only influencers 0054 and 0055
   and create only the two cycle evidence tables. Roll back the application
   overlay if activation fails; do not delete the additive tables as rollback.
3. For the first pilot, enroll only DRJL480492, and keep all other tasks off.
   Capture through the approved read-only Affiliate API using the task's actual
   scope. Verify the tenant and task before storing an observation. Check the
   actual detail route after activation with an authorized session.
4. The versioned frontend overlay is generated with
   `frontend/scripts/prepare-outreach-cycle-live-overlay.mjs`. It preserves the
   sample-sender asset, rejects unknown input bytes, and renders only the
   verified window returned by the authenticated API. Nothing from a live task
   is embedded in the public JavaScript.
5. Verify the single enrolled task's review is scheduled, the drawer matches
   the saved observation, and unrelated hotfixes still resolve to the same
   assets. The formal release still needs all preserved hotfixes in its source.

## Run

For a single-task, read-only pilot, pass `--preview-task-window` without
`--commit`. The preview uses the first task start and the recorded completion
time (or the preview cutoff for an in-progress task). It includes all application
statuses with `start < create_time <= cutoff` and deduplicates by creator.
The timestamp was observed in live responses but is not documented for every
shop; a missing or invalid timestamp or incomplete pagination prevents a count.
Preview approvals reflect the status at query time, not at the task cutoff.
This command does not enable the scheduler or change the detail card.

On the Aliyun release candidate, `--capture-completed-window --commit` saves
a verified task-scoped observation for the detail card. It does not change the
task, sample or platform application. Enrollment is off by default. The
scheduled pilot captures on the completion date and again between 7 and 8 days
after completion. A review uses the original cohort when available. Overlapping
task windows and incomplete or invalid evidence are skipped, not treated as zero.

Use `python manage.py capture_outreach_cycle_samples --tenant-id TENANT --task-id TASK --actor-id ACTOR`
to preview; append `--commit` only for a verified capture. The application must be
completely paginated. Missing totals, repeated cursors and unknown identities are
not interpreted as zero.

The scheduled path is default off. After a baseline is persisted, setting
`OUTREACH_CYCLE_PILOT_ENABLED=true` and `OUTREACH_CYCLE_PILOT_TASKS=TENANT:TASK:ACTOR`
enrolls the task. Beat checks every minute, and eligible observations are on local day
7, every seventh day thereafter, and the completion day. The shared Redis lock
keeps these enrolled jobs serial, and a provider rate-limit response suspends
the whole pilot for at least the indicated wait. A missed observation remains
missing; it is not replaced by a later listing.

The invitation collector is evidence-only. Its results do not automatically
become the sent-recipient denominator: targeted invitation recipients cannot
stand in for IM or offline outreach. The definition and source for that combined
population must be confirmed before enabling the response and conversion rates.

## Successful-send evidence

For the Aliyun completed-task card, add `--completed-window`. The send export
must cover the exact first start through task completion used for the application
count. Retried or cross-channel sends to the same creator count once, and failed
sends never count. An incomplete or missing export does not stand for zero.

Prepare a JSON export scoped to exactly one task and the agreed reporting
channels. Use `python manage.py import_outreach_cycle_sent_evidence --tenant-id TENANT --task-id TASK --actor-id ACTOR --input FILE`
to validate without writing. Append `--commit` to save a reviewed export.

The manifest keys are `version` (1), `tenant_id`, `task_id`, `store_id`,
`product_id`, `starts_at`, `ends_at`, `channels`, `complete`, and `events`.
Timestamps must include a timezone. Each event carries `event_id`,
`creator_open_id`, `sent_at`, `channel`, and `outcome` (`sent` or `failed`).
Allowed channels are `target_invitation`, `affiliate_im`, and `offline`.
Only declare `complete: true` when the export covers all agreed channels in
the half-open interval starting at the first outreach. For a closed task,
`ends_at` must equal the task finalization time for the count to display.
For an in-progress task, use the `sent_coverage_ends_at` returned by its detail
API. The export is operator-attested evidence, not a claim that TikTok
independently confirmed activity in another channel.

The importer deduplicates successful recipients across channels, stores only
identity hashes and provenance, and never replaces conflicting evidence for
the same cutoff.
