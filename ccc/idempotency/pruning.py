from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from ccc.idempotency.model import IdempotentRequest

ABANDONED_AFTER = timedelta(days=1)


def prunable_idempotent_requests(retention_days=None, now=None):
    """Return completed requests past retention and in-progress requests that were abandoned."""
    now = now or timezone.now()
    days = settings.IDEMPOTENCY_RETENTION_DAYS if retention_days is None else retention_days
    completed = IdempotentRequest.objects.filter(
        completed_at__isnull=False,
        completed_at__lt=now - timedelta(days=days),
    )
    abandoned = IdempotentRequest.objects.filter(
        completed_at__isnull=True,
        created_at__lt=now - ABANDONED_AFTER,
    )
    return completed | abandoned


def prune_idempotent_requests(retention_days=None, now=None):
    """Delete completed requests past retention and abandoned in-progress requests, returning the count."""
    deleted, _ = prunable_idempotent_requests(retention_days, now).delete()
    return deleted
