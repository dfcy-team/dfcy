"""Select an immutable single-job plan, reusing its pointer before new backup work."""

from owned_job_directory import load_job, publish_job
from owned_job_plan import lineage, one_job_plan


def select_job(template, job_id, guard, *, backup_supplier,
               authorization_supplier, admit_new):
    """Return the existing job unchanged, or admit and publish a new bundle.

    Suppliers and admission are explicit dependencies so callers can bind the
    production providers while tests use fakes.  No checkpoint is touched.
    """
    if not callable(guard) or guard() is not True:
        raise ValueError("JOB_GUARD_LOST")

    existing = load_job(job_id, guard)
    if existing is not None:
        return existing

    if not all(callable(fn) for fn in
               (backup_supplier, authorization_supplier, admit_new)):
        raise ValueError("JOB_SELECTION_DEPENDENCIES_REQUIRED")

    manifest, success_sha256 = backup_supplier()
    plan = one_job_plan(template, job_id, success_sha256)
    job_lineage = lineage(template, plan)
    authorization = authorization_supplier(plan, manifest)
    bundle = {
        "plan": plan,
        "template": template,
        "sql-admission": manifest,
        "lineage": job_lineage,
        "authorization": authorization,
    }
    if guard() is not True:
        raise ValueError("JOB_GUARD_LOST")
    if admit_new(plan, manifest) is not True:
        raise ValueError("NEW_JOB_ADMISSION_REJECTED")
    if guard() is not True:
        raise ValueError("JOB_GUARD_LOST")
    return publish_job(bundle, guard)
