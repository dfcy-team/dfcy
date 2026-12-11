# Outreach cycle metrics pilot

The legacy cycle API reports separate sent-recipient, applicant and approved-creator counts.
Application and approval populations are deduplicated by creator. Sample fulfillment
counts are not used as substitutes. A missing count or zero denominator leaves the
corresponding percentage blank.

## Outreach core metrics panel

To discover in-progress TikTok tasks without keeping a task allowlist, run
`python manage.py capture_daily_pending_outreach --tenant-id TENANT --actor-id ACTOR`.
Without `--commit` it only reports the count in the actor's authorized tenant
and task scope; no TikTok request is sent. With `--commit`, each invocation
uses the existing shared lock and rate-limit cooldown to process at most one
due task. An external scheduler can invoke it every minute during the intended
business window, with a process timeout below the shared 360-second lease.
Discovery includes newly started tasks and excludes stopped tasks. A successful
snapshot for the Beijing date is not fetched again. Failed or limited requests
do not produce a zero result. Use one authorized actor per tenant; store-level
Affiliate authorization is independently rechecked by the collector.

Open the detail drawer for a TikTok task in the outreach list. The inline panel separates verified
successful-send recipients, pending-review applicants, and approved recipients.
Approved and final total both use the task's distinct non-deleted, non-cancelled
sample recipients (including blacklisted recipients); pending review never adds
to either figure. The pending figure is the latest successful Beijing-day
snapshot, not a cumulative applicant count. A missing snapshot is not zero.

The daily capture scopes the platform read to the exact store and product and
only counts applications that are still pending and were created from the task's
recorded start time (not its outreach time or today's midnight) through the
observation, inclusive. It
does not run after task finalization or backfill missed days. Use
`--pending-daily` for a single eligible task. The scheduler is still opt-in
and uses the same allowlist and rate-limit guard. Once opted in, daily mode is
the default; set `OUTREACH_CYCLE_PILOT_PENDING_DAILY=false` to retain the legacy schedule.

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

The scheduled path is default off. For the legacy schedule, after a baseline is persisted, setting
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
