from django.conf import settings
from django.db import models


class IdempotentRequest(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="idempotent_requests",
    )
    key = models.CharField(max_length=128)
    path = models.CharField(max_length=512)
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    content_type = models.CharField(max_length=255, blank=True)
    response_body = models.BinaryField(blank=True, default=b"")
    created_at = models.DateTimeField(db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        app_label = "ccc"
        constraints = [
            models.UniqueConstraint(fields=["user", "key", "path"], name="ccc_idempotent_request_unique"),
        ]

    def __str__(self):
        return f"{self.key} {self.path}"
