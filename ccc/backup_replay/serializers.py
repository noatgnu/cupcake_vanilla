import uuid

from rest_framework import serializers

from ccc.backup_replay.model import BackupReplayRequest


class BackupReplayRequestSerializer(serializers.ModelSerializer):
    requester_username = serializers.CharField(source="requester.username", read_only=True)
    decided_by_username = serializers.CharField(source="decided_by.username", read_only=True, default=None)

    class Meta:
        model = BackupReplayRequest
        fields = [
            "id",
            "requester",
            "requester_username",
            "source_username",
            "source_user_id",
            "backup_created_at",
            "operation_ids",
            "operation_summary",
            "reason",
            "status",
            "decided_by",
            "decided_by_username",
            "decided_at",
            "decision_note",
            "expires_at",
            "used_at",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "requester",
            "requester_username",
            "status",
            "decided_by",
            "decided_by_username",
            "decided_at",
            "decision_note",
            "expires_at",
            "used_at",
            "created_at",
        ]

    def validate_operation_ids(self, value):
        if not isinstance(value, list) or not value:
            raise serializers.ValidationError("Provide at least one operation ID.")
        if len(value) > BackupReplayRequest.MAX_OPERATIONS:
            raise serializers.ValidationError(
                f"A request can cover at most {BackupReplayRequest.MAX_OPERATIONS} operations."
            )
        normalized = []
        for item in value:
            try:
                normalized.append(str(uuid.UUID(str(item))))
            except ValueError:
                raise serializers.ValidationError("Operation IDs must be UUIDs.")
        if len(set(normalized)) != len(normalized):
            raise serializers.ValidationError("Operation IDs must be unique.")
        return normalized

    def validate_operation_summary(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Must be an object of operation type to count.")
        for key, count in value.items():
            if not isinstance(key, str) or len(key) > 64 or not isinstance(count, int) or count < 0:
                raise serializers.ValidationError("Must map operation type names to non-negative counts.")
        return value

    def validate(self, attrs):
        request = self.context.get("request")
        source_user_id = attrs.get("source_user_id")
        source_username = attrs.get("source_username", "")
        if request and (
            (source_user_id is not None and source_user_id == request.user.pk)
            or (source_user_id is None and source_username and source_username == request.user.username)
        ):
            raise serializers.ValidationError("This backup belongs to your own account; no approval is needed.")
        return attrs


class BackupReplayDecisionSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, max_length=2000)
