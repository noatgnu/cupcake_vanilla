import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

import django_rq

from ccc.idempotency.model import IdempotentRequest

logger = logging.getLogger(__name__)

ABANDONED_AFTER = timedelta(days=1)
PRUNE_INTERVAL = timedelta(days=1)
PRUNE_SCHEDULE_CACHE_KEY = "ccc:idempotency:prune-scheduled"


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


def schedule_idempotency_pruning():
    """Queue one background prune per interval across all processes, without failing the calling request."""
    try:
        if cache.add(PRUNE_SCHEDULE_CACHE_KEY, timezone.now().isoformat(), int(PRUNE_INTERVAL.total_seconds())):
            django_rq.get_queue("default").enqueue(prune_idempotent_requests)
            return True
    except Exception:
        logger.warning("Could not schedule Idempotency-Key pruning", exc_info=True)
    return False
