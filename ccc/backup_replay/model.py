from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from simple_history.models import HistoricalRecords


class BackupReplayRequest(models.Model):
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_DENIED = "denied"
    STATUS_EXPIRED = "expired"
    STATUS_USED = "used"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_DENIED, "Denied"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_USED, "Used"),
    ]
    APPROVAL_LIFETIME = timedelta(days=7)
    MAX_OPERATIONS = 5000

    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="backup_replay_requests"
    )
    source_username = models.CharField(max_length=150, blank=True)
    source_user_id = models.BigIntegerField(null=True, blank=True)
    backup_created_at = models.DateTimeField(null=True, blank=True)
    operation_ids = models.JSONField(default=list)
    operation_summary = models.JSONField(default=dict)
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="decided_backup_replay_requests",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    history = HistoricalRecords()

    class Meta:
        app_label = "ccc"
        ordering = ["-created_at"]

    @classmethod
    def expire_stale(cls):
        cls.objects.filter(status=cls.STATUS_APPROVED, expires_at__lt=timezone.now()).update(status=cls.STATUS_EXPIRED)

    def approve(self, user, note=""):
        now = timezone.now()
        self.status = self.STATUS_APPROVED
        self.decided_by = user
        self.decided_at = now
        self.decision_note = note
        self.expires_at = now + self.APPROVAL_LIFETIME
        self.save()

    def deny(self, user, note=""):
        self.status = self.STATUS_DENIED
        self.decided_by = user
        self.decided_at = timezone.now()
        self.decision_note = note
        self.save()

    def mark_used(self):
        self.status = self.STATUS_USED
        self.used_at = timezone.now()
        self.save()

    def __str__(self):
        return f"Replay request {self.pk} by {self.requester_id} ({self.status})"
