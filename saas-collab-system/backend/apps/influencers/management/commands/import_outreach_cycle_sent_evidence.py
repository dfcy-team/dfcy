import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from ...models import OutreachTask
from ...outreach_cycle_sent import record_sent_evidence


class Command(BaseCommand):
    help = "Validate a scoped, complete successful-send export; preview only unless --commit is given."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--task-id", type=int, required=True)
        parser.add_argument("--actor-id", type=int, required=True)
        parser.add_argument("--input", type=Path, required=True)
        parser.add_argument("--commit", action="store_true")
        parser.add_argument("--completed-window", action="store_true",
                            help="Require the exact first start and completion times used for applications.")

    def handle(self, *, tenant_id, task_id, actor_id, input, commit, completed_window=False, **options):
        actor = get_user_model().objects.filter(pk=actor_id, tenant_id=tenant_id, is_active=True).first()
        task = OutreachTask.objects.filter(pk=task_id, tenant_id=tenant_id, is_deleted=False).first()
        if actor is None or task is None:
            raise CommandError("No task or actor in tenant scope")
        try:
            with input.open("rb") as stream:
                raw = stream.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("Evidence file exceeds 4 MiB")
            result, created = record_sent_evidence(task=task, actor=actor, document=json.loads(raw), commit=commit,
                                                   use_completed_window=completed_window)
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc) if not isinstance(exc, OSError) else "Cannot read evidence file") from None
        self.stdout.write(f"Validated {len(result.creator_digests)} distinct recipients; evidence_created={created}")
