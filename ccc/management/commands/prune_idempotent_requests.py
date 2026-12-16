from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ccc.idempotency.pruning import prunable_idempotent_requests, prune_idempotent_requests


class Command(BaseCommand):
    help = "Delete stored Idempotency-Key responses older than the retention period, and abandoned in-progress keys"

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help=f"Keep completed responses for this many days (default: IDEMPOTENCY_RETENTION_DAYS, {settings.IDEMPOTENCY_RETENTION_DAYS})",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Count what would be deleted without deleting it",
        )

    def handle(self, *args, **options):
        days = options["days"]
        if days is not None and days < 1:
            raise CommandError("--days must be at least 1.")
        if options["dry_run"]:
            count = prunable_idempotent_requests(days).count()
            self.stdout.write(f"Would delete {count} idempotency record(s).")
            return
        count = prune_idempotent_requests(days)
        self.stdout.write(self.style.SUCCESS(f"Deleted {count} idempotency record(s)."))
