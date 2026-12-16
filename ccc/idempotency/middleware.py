import re
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone

from rest_framework.exceptions import APIException
from rest_framework_simplejwt.authentication import JWTAuthentication

from ccc.device_token.auth import DeviceTokenAuthentication
from ccc.idempotency.model import IdempotentRequest
from ccc.idempotency.pruning import schedule_idempotency_pruning

KEY_PATTERN = re.compile(r"^[a-z0-9._:-]{8,128}$")
IN_PROGRESS_TIMEOUT = timedelta(minutes=10)
MAX_STORED_BODY_BYTES = 1024 * 1024
REPLAY_HEADER = "Idempotent-Replayed"


class IdempotencyKeyMiddleware:
    authenticators = (DeviceTokenAuthentication(), JWTAuthentication())

    def __init__(self, get_response):
        """Wrap the next handler in the middleware chain."""
        self.get_response = get_response

    def __call__(self, request):
        raw_key = request.META.get("HTTP_IDEMPOTENCY_KEY")
        if request.method != "POST" or raw_key is None:
            return self.get_response(request)
        key = raw_key.strip().lower()
        if not KEY_PATTERN.match(key):
            return JsonResponse({"detail": "Invalid Idempotency-Key header."}, status=400)
        user = self._authenticated_user(request)
        if user is None:
            return self.get_response(request)

        record, early_response = self._claim(user, key, request.path[:512])
        if early_response is not None:
            return early_response

        try:
            response = self.get_response(request)
        except Exception:
            IdempotentRequest.objects.filter(pk=record.pk).delete()
            raise

        if self._storable(response):
            IdempotentRequest.objects.filter(pk=record.pk).update(
                status_code=response.status_code,
                content_type=response.get("Content-Type", ""),
                response_body=bytes(response.content),
                completed_at=timezone.now(),
            )
            schedule_idempotency_pruning()
        else:
            IdempotentRequest.objects.filter(pk=record.pk).delete()
        return response

    def _authenticated_user(self, request):
        for authenticator in self.authenticators:
            try:
                result = authenticator.authenticate(request)
            except APIException:
                return None
            if result is not None:
                return result[0]
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            return user
        return None

    def _claim(self, user, key, path):
        now = timezone.now()
        try:
            with transaction.atomic():
                return IdempotentRequest.objects.create(user=user, key=key, path=path, created_at=now), None
        except IntegrityError:
            pass

        existing = IdempotentRequest.objects.filter(user=user, key=key, path=path).first()
        if existing is None:
            return self._claim(user, key, path)
        if existing.completed_at is not None:
            replay = HttpResponse(
                bytes(existing.response_body),
                status=existing.status_code,
                content_type=existing.content_type or "application/json",
            )
            replay[REPLAY_HEADER] = "true"
            return None, replay
        if existing.created_at < now - IN_PROGRESS_TIMEOUT:
            taken_over = IdempotentRequest.objects.filter(
                pk=existing.pk,
                completed_at__isnull=True,
                created_at=existing.created_at,
            ).update(created_at=now)
            if taken_over:
                existing.created_at = now
                return existing, None
        return None, JsonResponse(
            {"detail": "A request with this Idempotency-Key is still being processed. Retry shortly."},
            status=409,
        )

    @staticmethod
    def _storable(response):
        if not 200 <= response.status_code < 300 or response.streaming:
            return False
        return len(response.content) <= MAX_STORED_BODY_BYTES
