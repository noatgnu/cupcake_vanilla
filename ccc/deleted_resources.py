from django.contrib.contenttypes.models import ContentType

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ccc.models import DeletionLog, LabGroup
from ccc.resource_types import resource_types

MAX_LOOKUP_ITEMS = 200


class DeletedResourceQuerySerializer(serializers.Serializer):
    type = serializers.CharField()
    id = serializers.IntegerField(min_value=1)

    def validate_type(self, value):
        if resource_types.get(value) is None:
            raise serializers.ValidationError(f"{value} is not available on this server.")
        return value


class DeletedResourceLookupRequestSerializer(serializers.Serializer):
    items = DeletedResourceQuerySerializer(many=True, allow_empty=False)

    def validate_items(self, value):
        if len(value) > MAX_LOOKUP_ITEMS:
            raise serializers.ValidationError(f"At most {MAX_LOOKUP_ITEMS} items per lookup.")
        return value


class DeletedResourceSerializer(serializers.Serializer):
    type = serializers.CharField()
    id = serializers.IntegerField()
    deleted_at = serializers.DateTimeField()
    deleted_by = serializers.CharField(allow_null=True)


class DeletedResourceLookupResponseSerializer(serializers.Serializer):
    results = DeletedResourceSerializer(many=True)


class DeletedResourceLookupView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["deletions"],
        request=DeletedResourceLookupRequestSerializer,
        responses={200: DeletedResourceLookupResponseSerializer},
    )
    def post(self, request):
        query = DeletedResourceLookupRequestSerializer(data=request.data)
        query.is_valid(raise_exception=True)
        user = request.user
        accessible_groups = set(LabGroup.get_accessible_group_ids(user))
        ids_by_type = {}
        for item in query.validated_data["items"]:
            ids_by_type.setdefault(item["type"], set()).add(item["id"])

        results = []
        for type_name, ids in sorted(ids_by_type.items()):
            results.extend(_visible_deletions(user, type_name, ids, accessible_groups).values())
        return Response(DeletedResourceLookupResponseSerializer({"results": results}).data)


class ResourceAvailabilitySerializer(serializers.Serializer):
    type = serializers.CharField()
    id = serializers.IntegerField()
    status = serializers.ChoiceField(choices=["available", "deleted", "unavailable"])
    can_change = serializers.BooleanField()
    deleted_at = serializers.DateTimeField(allow_null=True)
    deleted_by = serializers.CharField(allow_null=True)
    owner_id = serializers.IntegerField(allow_null=True)


class ResourceAvailabilityResponseSerializer(serializers.Serializer):
    results = ResourceAvailabilitySerializer(many=True)


class ResourceAvailabilityView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["deletions"],
        request=DeletedResourceLookupRequestSerializer,
        responses={200: ResourceAvailabilityResponseSerializer},
    )
    def post(self, request):
        query = DeletedResourceLookupRequestSerializer(data=request.data)
        query.is_valid(raise_exception=True)
        user = request.user
        accessible_groups = set(LabGroup.get_accessible_group_ids(user))
        ids_by_type = {}
        for item in query.validated_data["items"]:
            ids_by_type.setdefault(item["type"], set()).add(item["id"])

        results = []
        for type_name, ids in sorted(ids_by_type.items()):
            resource_type = resource_types.get(type_name)
            live = {obj.pk: obj for obj in resource_type.model.objects.filter(pk__in=ids)}
            missing = [pk for pk in ids if pk not in live]
            deletions = _visible_deletions(user, type_name, missing, accessible_groups) if missing else {}
            for pk in sorted(ids):
                entry = {"type": type_name, "id": pk, "deleted_at": None, "deleted_by": None, "owner_id": None}
                if pk in live:
                    can_view, can_change = resource_type.access(live[pk], user)
                    entry["status"] = "available" if can_view else "unavailable"
                    entry["can_change"] = can_view and can_change
                    if can_view:
                        entry["owner_id"] = _owner_id(live[pk])
                elif pk in deletions:
                    entry.update(deletions[pk])
                    entry["status"] = "deleted"
                    entry["can_change"] = False
                else:
                    entry["status"] = "unavailable"
                    entry["can_change"] = False
                results.append(entry)
        return Response(ResourceAvailabilityResponseSerializer({"results": results}).data)


def _visible_deletions(user, type_name, ids, accessible_groups):
    resource_type = resource_types.get(type_name)
    model = resource_type.model
    deletions = (
        model.history.filter(id__in=ids, history_type="-")
        .select_related("history_user")
        .order_by("id", "-history_date")
    )
    logged_groups = _logged_lab_groups(model, ids)
    found = {}
    for row in deletions:
        if row.id in found:
            continue
        if not _may_see(user, resource_type, row, accessible_groups, logged_groups.get(row.id)):
            found[row.id] = None
            continue
        found[row.id] = {
            "type": type_name,
            "id": row.id,
            "deleted_at": row.history_date,
            "deleted_by": row.history_user.username if row.history_user else None,
            "owner_id": _owner_id(row),
        }
    return {pk: value for pk, value in found.items() if value is not None}


def _owner_id(record):
    for field in ("owner_id", "user_id"):
        value = getattr(record, field, None)
        if value is not None:
            return value
    return None


def _logged_lab_groups(model, ids):
    content_type = ContentType.objects.get_for_model(model)
    rows = DeletionLog.objects.filter(content_type=content_type, object_id__in=ids).values_list(
        "object_id", "lab_group_id", "deleted_by_id"
    )
    logged = {}
    for object_id, lab_group_id, deleted_by_id in rows:
        logged.setdefault(object_id, []).append((lab_group_id, deleted_by_id))
    return logged


def _may_see(user, resource_type, row, accessible_groups, logged):
    if user.is_staff or user.is_superuser or resource_type.public:
        return True
    if row.history_user_id == user.pk:
        return True
    for field in ("owner_id", "user_id"):
        if getattr(row, field, None) == user.pk:
            return True
    if getattr(row, "lab_group_id", None) in accessible_groups:
        return True
    for lab_group_id, deleted_by_id in logged or []:
        if deleted_by_id == user.pk or (lab_group_id is not None and lab_group_id in accessible_groups):
            return True
    return resource_type.deletion_visible is not None and resource_type.deletion_visible(user, row, accessible_groups)
