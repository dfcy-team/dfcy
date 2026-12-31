# Monthly Affiliate and BD Refresh

Set `MONTHLY_AFFILIATE_REFRESH_ACTORS=TENANT:ACTOR` for each approved tenant,
using a comma-separated list for multiple tenants. The job is unarmed by
default. The actor must be an active internal API administrator with access to
the tenant's enabled TikTok affiliate sync jobs and the outreach and fulfillment
views. Do not enable disabled shops as part of rollout.

The scheduler leaves one complete month for settlement in Beijing time.
For example, December 1 plans October 1 through October 31. Creation is
eligible at 22:00-00:00 during the first seven days; this allows busy shops to
clear their existing history work before an idempotent monthly batch is
created. Historical processing runs in daily 22:00-00:00 windows until done.
Each shop uses one segment per local calendar day and existing history queue
limits. The regular daily schedule and its cursors are not modified.

In Sync Tasks > History Batch Management, check that every included shop-day
succeeded. A failed day blocks more days for that shop, not other shops. Check
the failure and retry recoverable segments from the existing batch action.
The monthly date range cannot be shortened. If old work is still unfinished
at the next month rollover, resolve it before claiming close for that month.

After full order coverage, the next scheduler pass refreshes strict and
fallback BD attribution. A separate pass recomputes and verifies the live
performance report. Missing eligibility, commissions, sample costs or
exchange rates remain incomplete; the workflow never substitutes zero.
The report is computed from current records when viewed and is not a frozen
financial statement. Disabled or unauthorized shops are outside this batch.

This release adds no schema migration, enqueues no historical run by default,
and does not change platform data.
