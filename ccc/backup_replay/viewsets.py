from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response

from ccc.backup_replay.model import BackupReplayRequest
from ccc.backup_replay.serializers import BackupReplayDecisionSerializer, BackupReplayRequestSerializer
from ccc.device_token.permissions import IsDeviceTokenAuthenticated
from ccc.models import SiteConfig


class BackupReplayRequestViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = BackupReplayRequestSerializer
    permission_classes = [IsAuthenticated, IsDeviceTokenAuthenticated]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return BackupReplayRequest.objects.none()
        BackupReplayRequest.expire_stale()
        queryset = BackupReplayRequest.objects.select_related("requester", "decided_by")
        if not self.request.user.is_staff:
            queryset = queryset.filter(requester=self.request.user)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        return queryset

    def perform_create(self, serializer):
        config = SiteConfig.objects.first()
        policy = config.backup_cross_account_replay if config else SiteConfig.BACKUP_REPLAY_BLOCKED
        if policy != SiteConfig.BACKUP_REPLAY_ADMIN_APPROVAL:
            raise PermissionDenied(
                detail="Replaying a backup from another account is turned off on this server.",
                code="cross_account_replay_blocked",
            )
        serializer.save(requester=self.request.user)

    def _decide(self, request, approve):
        replay_request = self.get_object()
        if replay_request.status != BackupReplayRequest.STATUS_PENDING:
            raise ValidationError({"status": "Only a pending request can be decided."})
        decision = BackupReplayDecisionSerializer(data=request.data)
        decision.is_valid(raise_exception=True)
        note = decision.validated_data.get("note", "")
        if approve:
            replay_request.approve(request.user, note)
        else:
            replay_request.deny(request.user, note)
        return Response(self.get_serializer(replay_request).data)

    @extend_schema(
        tags=["backup-replay"], request=BackupReplayDecisionSerializer, responses={200: BackupReplayRequestSerializer}
    )
    @action(
        detail=True, methods=["post"], permission_classes=[IsAuthenticated, IsAdminUser, IsDeviceTokenAuthenticated]
    )
    def approve(self, request, pk=None):
        return self._decide(request, approve=True)

    @extend_schema(
        tags=["backup-replay"], request=BackupReplayDecisionSerializer, responses={200: BackupReplayRequestSerializer}
    )
    @action(
        detail=True, methods=["post"], permission_classes=[IsAuthenticated, IsAdminUser, IsDeviceTokenAuthenticated]
    )
    def deny(self, request, pk=None):
        return self._decide(request, approve=False)

    @extend_schema(tags=["backup-replay"], request=None, responses={200: BackupReplayRequestSerializer})
    @action(detail=True, methods=["post"], url_path="mark-used")
    def mark_used(self, request, pk=None):
        replay_request = self.get_object()
        if replay_request.requester_id != request.user.pk:
            raise PermissionDenied("Only the requester can use this approval.")
        if replay_request.status != BackupReplayRequest.STATUS_APPROVED:
            return Response(
                {"status": "Only an approved, unexpired request can be used."},
                status=status.HTTP_409_CONFLICT,
            )
        replay_request.mark_used()
        return Response(self.get_serializer(replay_request).data)
