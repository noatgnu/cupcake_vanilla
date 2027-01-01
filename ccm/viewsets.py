"""ViewSets for CUPCAKE Core Macaron (CCM) models.

Provides REST API endpoints for instrument management, jobs, usage tracking,
and maintenance functionality.
"""

from django.contrib.auth import get_user_model
from django.db import models
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

import django_filters
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from ccc.api_schema import ActionMessageSerializer, DetailSerializer, ErrorSerializer
from ccc.mixins import DeletionLogMixin
from ccc.models import Annotation, AnnotationFolder, ResourceType
from ccc.serializers import AnnotationFolderSerializer
from ccrv.models import SessionAnnotation
from ccrv.permissions import visible_through_session
from ccv.models import LabGroup, MetadataColumn, MetadataTableTemplate
from ccv.permissions import _can_edit_job_staff_only_columns
from ccv.serializers import MetadataColumnSerializer, MetadataTableSerializer
from ccv.viewsets import column_data_with_visible_template

from .api_schema import (
    ColumnValuesSerializer,
    InstrumentTestNotificationSerializer,
    JobAutocompleteSerializer,
    JobChangedSerializer,
    JobMetadataCreatedSerializer,
    JobMetadataFromTemplateSerializer,
    MaintenanceCheckSerializer,
    MetadataColumnAddedSerializer,
    MetadataColumnFieldsSerializer,
    MetadataValueUpdatedSerializer,
    MetadataValueUpdateSerializer,
    ReagentTestNotificationSerializer,
    TestNotificationSentSerializer,
    TranscriptionQueuedSerializer,
    WarrantyCheckSerializer,
)
from .communication import send_maintenance_alert, send_reagent_alert
from .models import (
    ExternalContact,
    ExternalContactDetails,
    Instrument,
    InstrumentAnnotation,
    InstrumentJob,
    InstrumentJobAnnotation,
    InstrumentPermission,
    InstrumentUsage,
    InstrumentUsageJobAnnotation,
    MaintenanceLog,
    MaintenanceLogAnnotation,
    Reagent,
    ReagentAction,
    ReagentSubscription,
    StorageObject,
    StoredReagent,
    StoredReagentAnnotation,
    SupportInformation,
)
from .permissions import (
    InstrumentJobPermission,
    booking_in_readable_session_q,
    instrument_manager_q,
    instrument_viewer_q,
    reads_one_object,
    session_reader_q,
)
from .serializers import (
    ExternalContactDetailsSerializer,
    ExternalContactSerializer,
    InstrumentAnnotationSerializer,
    InstrumentDetailSerializer,
    InstrumentJobAnnotationSerializer,
    InstrumentJobDetailSerializer,
    InstrumentJobSerializer,
    InstrumentPermissionSerializer,
    InstrumentSerializer,
    InstrumentUsageJobAnnotationSerializer,
    InstrumentUsageSerializer,
    MaintenanceLogAnnotationSerializer,
    MaintenanceLogSerializer,
    ReagentActionSerializer,
    ReagentSerializer,
    ReagentSubscriptionSerializer,
    StorageObjectSerializer,
    StoredReagentAnnotationSerializer,
    StoredReagentSerializer,
    SupportInformationSerializer,
    queue_annotation_transcription,
)


class BaseViewSet(viewsets.ModelViewSet):
    """Base viewset with common functionality."""

    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]

    def get_queryset(self):
        """Filter queryset based on user permissions."""
        queryset = super().get_queryset()

        # For models that have a user field, filter by ownership or staff access
        if hasattr(self.queryset.model, "user"):
            # Users can see their own objects or objects they're assigned to
            user_filter = Q(user=self.request.user)

            # For models with staff relationship, include those too
            if hasattr(self.queryset.model, "staff"):
                user_filter |= Q(staff=self.request.user)

            # Staff users can see all objects
            if self.request.user.is_staff:
                return queryset
            else:
                return queryset.filter(user_filter)

        return queryset


class InstrumentViewSet(DeletionLogMixin, BaseViewSet):
    """ViewSet for Instrument model."""

    queryset = Instrument.objects.all()
    serializer_class = InstrumentSerializer
    filterset_fields = {
        "enabled": ["exact"],
        "accepts_bookings": ["exact"],
        "is_vaulted": ["exact"],
        "user": ["exact"],
        "updated_at": ["gte", "lte"],
    }
    search_fields = ["instrument_name", "instrument_description"]
    ordering_fields = ["instrument_name", "created_at", "updated_at"]
    ordering = ["instrument_name"]

    def get_serializer_class(self):
        """Use detailed serializer for retrieve action."""
        if self.action == "retrieve":
            return InstrumentDetailSerializer
        return InstrumentSerializer

    def get_queryset(self):
        """Every instrument for staff; otherwise those the user can see, and an enabled one linked from a readable session."""
        user = self.request.user
        queryset = Instrument.objects.all()
        if user.is_staff or user.is_superuser:
            return queryset
        visible_q = instrument_viewer_q(user)
        if reads_one_object(self):
            linked_bookings = InstrumentUsage.objects.filter(booking_in_readable_session_q(user))
            visible_q |= Q(enabled=True, id__in=linked_bookings.values("instrument_id"))
        return queryset.filter(visible_q).distinct()

    def perform_create(self, serializer):
        """
        Set the user when creating an instrument.
        Only staff or admin users can create instruments.
        """
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can create instruments")
        serializer.save(user=self.request.user)

    def perform_update(self, serializer):
        """
        Update an instrument.
        Only staff or admin users can update instruments.
        """
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can update instruments")
        serializer.save()

    def perform_destroy(self, instance):
        """
        Delete an instrument.
        Only staff or admin users can delete instruments.
        """
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can delete instruments")
        super().perform_destroy(instance)

    @extend_schema(tags=["instruments"], request=None, responses={200: WarrantyCheckSerializer, 500: ErrorSerializer})
    @action(detail=True, methods=["post"])
    def check_warranty(self, request, pk=None):
        """Check warranty status for an instrument."""
        instrument = self.get_object()

        try:
            result = instrument.check_warranty_expiration()
            # Extract warranty info from support information
            warranty_expiration = None
            if hasattr(instrument, "support_information") and instrument.support_information.exists():
                support_info = instrument.support_information.first()
                if support_info and support_info.warranty_end_date:
                    warranty_expiration = support_info.warranty_end_date.isoformat()

            return Response(
                {
                    "warrantyValid": not result,  # result is True if warranty is expiring/expired
                    "warrantyExpiration": warranty_expiration,
                    "message": "Warranty check completed",
                }
            )
        except Exception as e:
            return Response({"error": f"Warranty check failed: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @extend_schema(
        tags=["instruments"], request=None, responses={200: MaintenanceCheckSerializer, 500: ErrorSerializer}
    )
    @action(detail=True, methods=["post"])
    def check_maintenance(self, request, pk=None):
        """Check maintenance status for an instrument."""
        instrument = self.get_object()

        try:
            result = instrument.check_upcoming_maintenance()
            # Extract last maintenance info
            last_maintenance = None
            last_maintenance_log = (
                instrument.maintenance_logs.filter(status="completed").order_by("-maintenance_date").first()
            )
            if last_maintenance_log and last_maintenance_log.maintenance_date:
                last_maintenance = last_maintenance_log.maintenance_date.isoformat()

            return Response(
                {
                    "maintenanceRequired": result,
                    "lastMaintenance": last_maintenance,
                    "message": "Maintenance check completed",
                }
            )
        except Exception as e:
            return Response(
                {"error": f"Maintenance check failed: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(
        tags=["instruments"],
        request=InstrumentTestNotificationSerializer,
        responses={
            200: TestNotificationSentSerializer,
            400: ErrorSerializer,
            403: ErrorSerializer,
            404: ErrorSerializer,
            500: ErrorSerializer,
        },
    )
    @action(detail=True, methods=["post"], permission_classes=[IsAuthenticated])
    def send_test_notification(self, request, pk=None):
        """
        Send a test notification for this instrument.
        Only accessible by staff or admin users.

        Request body should contain:
        - notification_type: One of 'warranty_expiring', 'maintenance_due', 'maintenance_completed'
        - recipient_id: Optional user ID to send to (defaults to current user)
        """
        if not (request.user.is_staff or request.user.is_superuser):
            return Response(
                {"error": "Only staff or admin users can send test notifications"},
                status=status.HTTP_403_FORBIDDEN,
            )

        instrument = self.get_object()

        notification_type = request.data.get("notification_type", "maintenance_due")
        recipient_id = request.data.get("recipient_id")

        valid_types = ["warranty_expiring", "maintenance_due", "maintenance_completed"]
        if notification_type not in valid_types:
            return Response(
                {"error": f"Invalid notification_type. Must be one of: {', '.join(valid_types)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Determine recipient
        if recipient_id:
            User = get_user_model()
            try:
                recipient = User.objects.get(pk=recipient_id)
            except User.DoesNotExist:
                return Response({"error": "Recipient user not found"}, status=status.HTTP_404_NOT_FOUND)
        else:
            recipient = request.user

        # Send test notification
        maintenance_info = {"test": True, "notification_type": notification_type}
        success = send_maintenance_alert(
            instrument=instrument,
            message_type=notification_type,
            maintenance_info=maintenance_info,
            notify_users=[recipient],
        )

        if success:
            return Response(
                {
                    "success": True,
                    "message": f"Test notification sent to {recipient.username}",
                    "notification_type": notification_type,
                }
            )
        else:
            return Response(
                {"error": "Failed to send notification. CCMC may not be available."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @extend_schema(tags=["instruments"], responses={200: MetadataTableSerializer, 404: ErrorSerializer})
    @action(detail=True, methods=["get"])
    def metadata(self, request, pk=None):
        """Get metadata table details for this instrument."""
        instrument = self.get_object()

        if not instrument.metadata_table:
            return Response({"error": "No metadata table found for this instrument"}, status=status.HTTP_404_NOT_FOUND)

        serializer = MetadataTableSerializer(instrument.metadata_table, context={"request": request})
        return Response(serializer.data)

    @extend_schema(
        tags=["instruments"],
        request=MetadataColumnFieldsSerializer,
        responses={
            201: MetadataColumnAddedSerializer,
            400: ErrorSerializer,
            404: ErrorSerializer,
            500: ErrorSerializer,
        },
    )
    @action(detail=True, methods=["post"])
    def add_metadata_column(self, request, pk=None):
        """Add a column to the instrument's metadata table."""
        instrument = self.get_object()

        if not instrument.metadata_table:
            return Response({"error": "No metadata table found for this instrument"}, status=status.HTTP_404_NOT_FOUND)

        # Get column data from request
        column_data = request.data

        if not column_data.get("name"):
            return Response({"error": "name is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            # Create the column linked to this metadata table
            column = MetadataColumn.objects.create(
                metadata_table=instrument.metadata_table,
                name=column_data["name"],
                type=column_data.get("type", "characteristics"),
                value=column_data.get("value", ""),
                ontology_type=column_data.get("ontology_type"),
                column_position=instrument.metadata_table.get_column_count(),
                mandatory=column_data.get("mandatory", False),
                hidden=column_data.get("hidden", False),
                readonly=column_data.get("readonly", False),
                template_id=column_data_with_visible_template(
                    {"template_id": column_data.get("template_id")}, request.user
                ).get("template_id"),
            )

            serializer = MetadataColumnSerializer(column)
            return Response(
                {"message": "Column added successfully", "column": serializer.data}, status=status.HTTP_201_CREATED
            )

        except Exception as e:
            return Response(
                {"error": f"Failed to create column: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(
        tags=["instruments"],
        parameters=[OpenApiParameter("column_id", int, OpenApiParameter.PATH)],
        responses={200: ActionMessageSerializer, 404: ErrorSerializer, 500: ErrorSerializer},
    )
    @action(detail=True, methods=["delete"], url_path="remove_metadata_column/(?P<column_id>[^/.]+)")
    def remove_metadata_column(self, request, pk=None, column_id=None):
        """Remove a column from the instrument's metadata table."""
        instrument = self.get_object()

        if not instrument.metadata_table:
            return Response({"error": "No metadata table found for this instrument"}, status=status.HTTP_404_NOT_FOUND)

        try:
            column = get_object_or_404(MetadataColumn, id=column_id, metadata_table=instrument.metadata_table)

            column_name = column.name
            column.delete()

            return Response({"message": f'Column "{column_name}" removed successfully'})

        except Exception as e:
            return Response(
                {"error": f"Failed to remove column: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(
        tags=["instruments"],
        request=MetadataValueUpdateSerializer,
        responses={
            200: MetadataValueUpdatedSerializer,
            400: ErrorSerializer,
            404: ErrorSerializer,
            500: ErrorSerializer,
        },
    )
    @action(detail=True, methods=["patch"])
    def update_metadata_value(self, request, pk=None):
        """Update default values in the instrument's metadata table."""
        instrument = self.get_object()

        if not instrument.metadata_table:
            return Response({"error": "No metadata table found for this instrument"}, status=status.HTTP_404_NOT_FOUND)

        column_id = request.data.get("column_id")
        new_value = request.data.get("value", "")

        if not column_id:
            return Response({"error": "column_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            column = get_object_or_404(MetadataColumn, id=column_id, metadata_table=instrument.metadata_table)

            column.value = new_value
            column.save()

            return Response(
                {"message": "Metadata value updated successfully", "column_name": column.name, "new_value": new_value}
            )

        except Exception as e:
            return Response(
                {"error": f"Failed to update metadata value: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(tags=["instruments"], responses={200: AnnotationFolderSerializer(many=True), 404: ErrorSerializer})
    @action(detail=True, methods=["get"])
    def folders(self, request, pk=None):
        """Get annotation folders for this instrument."""
        instrument = self.get_object()

        if not instrument.user:
            return Response({"error": "Instrument has no user assigned"}, status=status.HTTP_404_NOT_FOUND)

        folders = AnnotationFolder.objects.filter(
            owner=instrument.user,
            resource_type=ResourceType.FILE,
            folder_name__in=["Manuals", "Certificates", "Maintenance"],
        )

        serializer = AnnotationFolderSerializer(folders, many=True)
        return Response(serializer.data)


class InstrumentJobViewSet(BaseViewSet):
    """ViewSet for InstrumentJob model."""

    queryset = InstrumentJob.objects.all()
    serializer_class = InstrumentJobSerializer
    permission_classes = [IsAuthenticated, InstrumentJobPermission]
    filterset_fields = [
        "job_type",
        "status",
        "sample_type",
        "assigned",
        "user",
        "instrument",
        "metadata_table",
        "project",
    ]
    search_fields = ["job_name", "method", "search_details", "location", "funder"]
    ordering_fields = ["job_name", "status", "created_at", "updated_at", "submitted_at", "completed_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        """
        Filter jobs visible to the current user, matching InstrumentJob.check_job_permissions:
        - Staff/superuser: everything
        - Owner: their own jobs, any status
        - Assigned staff: jobs they're assigned to
        - Lab group members: jobs assigned to their lab group, but only once submitted (not draft)
        """
        queryset = InstrumentJob.objects.all()
        user = self.request.user

        if user.is_staff or user.is_superuser:
            return queryset

        my_lab_group_ids = LabGroup.objects.filter(Q(members=user) | Q(creator=user)).values_list("id", flat=True)

        return queryset.filter(
            Q(user=user) | Q(staff=user) | (Q(lab_group_id__in=my_lab_group_ids) & ~Q(status="draft"))
        ).distinct()

    def get_serializer_class(self):
        """Use detailed serializer for retrieve action."""
        if self.action == "retrieve":
            return InstrumentJobDetailSerializer
        return InstrumentJobSerializer

    def perform_create(self, serializer):
        """Set the user when creating a job."""
        serializer.save(user=self.request.user)

    def perform_update(self, serializer):
        """Check permissions before updating job."""
        job = self.get_object()
        if not job.can_edit(self.request.user):
            raise PermissionDenied("You don't have permission to edit this job")
        serializer.save()

    def perform_destroy(self, instance):
        """Check permissions before deleting job."""
        if not instance.can_delete(self.request.user):
            raise PermissionDenied("You don't have permission to delete this job")
        super().perform_destroy(instance)

    @extend_schema(
        tags=["instrument-jobs"],
        request=None,
        responses={200: JobChangedSerializer, 400: ErrorSerializer, 403: DetailSerializer},
    )
    @action(detail=True, methods=["post"], permission_classes=[IsAuthenticated])
    def submit(self, request, pk=None):
        """
        Submit a job for processing.
        Only job owner can submit draft jobs.
        """
        job = InstrumentJob.objects.get(pk=pk)

        if job.user != request.user:
            raise PermissionDenied("Only the job owner can submit the job")

        if job.status != "draft":
            return Response({"error": "Only draft jobs can be submitted"}, status=status.HTTP_400_BAD_REQUEST)

        job.status = "submitted"
        job.submitted_at = timezone.now()
        job.save()

        serializer = self.get_serializer(job)
        return Response({"message": "Job submitted successfully", "job": serializer.data})

    @extend_schema(
        tags=["instrument-jobs"],
        request=None,
        responses={200: JobChangedSerializer, 400: ErrorSerializer, 403: DetailSerializer},
    )
    @action(detail=True, methods=["post"], permission_classes=[IsAuthenticated])
    def complete(self, request, pk=None):
        """
        Mark a job as completed.
        Can be done by job owner, assigned staff, or lab_group members.
        """
        job = InstrumentJob.objects.get(pk=pk)

        # Check permissions: owner, assigned staff, or lab_group member
        can_complete = job.user == request.user or _can_edit_job_staff_only_columns(request.user, job)

        if not can_complete:
            raise PermissionDenied("You don't have permission to complete this job")

        if job.status not in ["submitted", "pending", "in_progress"]:
            return Response(
                {"error": "Job is not in a state that can be completed"}, status=status.HTTP_400_BAD_REQUEST
            )

        job.status = "completed"
        job.completed_at = timezone.now()
        job.save()

        serializer = self.get_serializer(job)
        return Response({"message": "Job completed successfully", "job": serializer.data})

    @extend_schema(
        tags=["instrument-jobs"],
        request=None,
        responses={200: JobChangedSerializer, 400: ErrorSerializer, 403: DetailSerializer},
    )
    @action(detail=True, methods=["post"], permission_classes=[IsAuthenticated])
    def cancel(self, request, pk=None):
        """
        Cancel a job.
        Can be done by job owner, assigned staff, or lab_group members.
        """
        job = InstrumentJob.objects.get(pk=pk)

        # Check permissions: owner, assigned staff, or lab_group member
        can_cancel = job.user == request.user or _can_edit_job_staff_only_columns(request.user, job)

        if not can_cancel:
            raise PermissionDenied("You don't have permission to cancel this job")

        if job.status == "completed":
            return Response({"error": "Cannot cancel a completed job"}, status=status.HTTP_400_BAD_REQUEST)

        job.status = "cancelled"
        job.save()

        serializer = self.get_serializer(job)
        return Response({"message": "Job cancelled successfully", "job": serializer.data})

    @extend_schema(tags=["instrument-jobs"], responses={200: InstrumentJobSerializer(many=True)})
    @action(detail=False, methods=["get"])
    def my_jobs(self, request):
        """Get current user's jobs."""
        user_jobs = self.get_queryset().filter(user=request.user)

        page = self.paginate_queryset(user_jobs)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(user_jobs, many=True)
        return Response(serializer.data)

    @extend_schema(tags=["instrument-jobs"], responses={200: InstrumentJobSerializer(many=True)})
    @action(detail=False, methods=["get"])
    def assigned_jobs(self, request):
        """Get jobs assigned to current user (for staff)."""
        assigned_jobs = self.get_queryset().filter(staff=request.user)

        page = self.paginate_queryset(assigned_jobs)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(assigned_jobs, many=True)
        return Response(serializer.data)

    @extend_schema(tags=["instrument-jobs"], filters=False, responses={200: JobAutocompleteSerializer})
    @action(detail=False, methods=["get"])
    def autocomplete_fields(self, request):
        """
        Get distinct field values from user's existing jobs for autocomplete.

        Returns unique, non-null values that the current user has used in their previous jobs.
        Includes: funders, cost_centers, search_engines (with their versions)
        """
        user_jobs = self.get_queryset().filter(user=request.user)

        funders = (
            user_jobs.exclude(funder__isnull=True)
            .exclude(funder__exact="")
            .values_list("funder", flat=True)
            .distinct()
            .order_by("funder")
        )

        cost_centers = (
            user_jobs.exclude(cost_center__isnull=True)
            .exclude(cost_center__exact="")
            .values_list("cost_center", flat=True)
            .distinct()
            .order_by("cost_center")
        )

        search_engines_data = (
            user_jobs.exclude(search_engine__isnull=True)
            .exclude(search_engine__exact="")
            .values("search_engine", "search_engine_version")
            .distinct()
            .order_by("search_engine", "search_engine_version")
        )

        search_engines = {}
        for item in search_engines_data:
            engine = item["search_engine"]
            version = item.get("search_engine_version") or ""

            if engine not in search_engines:
                search_engines[engine] = []

            if version and version not in search_engines[engine]:
                search_engines[engine].append(version)

        for engine in search_engines:
            search_engines[engine].sort()

        return Response(
            {"funders": list(funders), "cost_centers": list(cost_centers), "search_engines": search_engines}
        )

    @extend_schema(
        tags=["instrument-jobs"],
        filters=False,
        parameters=[
            OpenApiParameter("project_id", int),
            OpenApiParameter("job_id", int),
            OpenApiParameter("column_name", str, required=True),
        ],
        responses={200: ColumnValuesSerializer, 400: ErrorSerializer, 403: ErrorSerializer, 404: ErrorSerializer},
    )
    @action(detail=False, methods=["get"])
    def project_column_values(self, request):
        project_id = request.query_params.get("project_id")
        column_name = request.query_params.get("column_name")

        job_id = request.query_params.get("job_id")
        if not column_name or bool(project_id) == bool(job_id):
            return Response(
                {"error": "column_name and exactly one of project_id or job_id are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            lookup_id = int(job_id or project_id)
            if not 0 < lookup_id <= 2**63 - 1:
                raise ValueError
        except ValueError:
            return Response({"error": "Invalid job or project ID"}, status=status.HTTP_400_BAD_REQUEST)

        visible_jobs = InstrumentJob.objects.all()
        user = request.user
        if not (user.is_staff or user.is_superuser):
            group_ids = set(LabGroup.objects.filter(members=user).values_list("pk", flat=True))
            frontier = group_ids.copy()
            while frontier:
                frontier = (
                    set(
                        LabGroup.objects.filter(pk__in=frontier, parent_group__isnull=False).values_list(
                            "parent_group_id", flat=True
                        )
                    )
                    - group_ids
                )
                group_ids.update(frontier)
            visible_jobs = visible_jobs.filter(
                Q(user=user) | (~Q(status="draft") & (Q(staff=user) | Q(lab_group_id__in=group_ids)))
            ).distinct()
        if job_id:
            job = get_object_or_404(InstrumentJob, pk=lookup_id)
            if not visible_jobs.filter(pk=lookup_id).exists():
                return Response(status=status.HTTP_403_FORBIDDEN)
            project_id = job.project_id
            if project_id is None:
                return Response({"values": [], "session_annotation_values": []})
        else:
            project_id = lookup_id

        visible_project_jobs = visible_jobs.filter(project_id=project_id)
        if not job_id and not visible_project_jobs.exists():
            if not InstrumentJob.objects.filter(project_id=project_id).exists():
                return Response({"error": "Project not found or has no jobs"}, status=status.HTTP_404_NOT_FOUND)
            return Response(
                {"error": "Permission denied: cannot view this project's jobs"}, status=status.HTTP_403_FORBIDDEN
            )

        job_table_ids = visible_project_jobs.exclude(metadata_table__isnull=True).values_list(
            "metadata_table_id", flat=True
        )
        session_tables = visible_through_session(
            SessionAnnotation.objects.filter(
                session__projects__id=project_id,
                metadata_table__isnull=False,
                annotation__scratched=False,
            ),
            request.user,
        ).values_list("metadata_table_id", flat=True)

        columns = MetadataColumn.objects.filter(name__iexact=column_name, hidden=False)
        columns = columns.exclude(value__isnull=True).exclude(value__exact="").order_by("-updated_at", "-pk")
        annotation_values = list(
            dict.fromkeys(columns.filter(metadata_table_id__in=session_tables).values_list("value", flat=True))
        )
        job_values = columns.filter(metadata_table_id__in=job_table_ids).values_list("value", flat=True)
        return Response(
            {
                "values": list(dict.fromkeys([*annotation_values, *job_values])),
                "session_annotation_values": annotation_values,
            }
        )

    @extend_schema(
        tags=["instrument-jobs"],
        request=JobMetadataFromTemplateSerializer,
        responses={
            201: JobMetadataCreatedSerializer,
            400: ErrorSerializer,
            403: ErrorSerializer,
            404: ErrorSerializer,
            500: ErrorSerializer,
        },
    )
    @action(detail=True, methods=["post"])
    def create_metadata_from_template(self, request, pk=None):
        """Create a metadata table for this job from an existing template."""
        job = self.get_object()

        # Check if job already has a metadata table
        if job.metadata_table:
            return Response({"error": "Job already has a metadata table"}, status=status.HTTP_400_BAD_REQUEST)

        # Validate required fields
        template_id = request.data.get("template_id")
        if not template_id:
            return Response({"error": "Template ID is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            # Get the template
            template = MetadataTableTemplate.objects.get(id=template_id)

            # Check if user has access to this template
            if not template.can_view(request.user):
                return Response({"error": "You do not have access to this template"}, status=status.HTTP_403_FORBIDDEN)

            # Get optional parameters
            custom_name = request.data.get("name")
            description = request.data.get("description")
            sample_count = request.data.get("sample_count", job.sample_number or 1)
            lab_group_id = request.data.get("lab_group_id")

            # Generate table name if not provided
            if not custom_name:
                job_name = job.job_name or f"{job.get_job_type_display()} Job"
                custom_name = f"{job_name} - Metadata"

            # Get lab group if specified
            lab_group = None
            if lab_group_id:
                try:
                    lab_group = LabGroup.objects.get(id=lab_group_id)
                    # Check if user is member of this lab group (includes bubble-up from sub-groups)
                    if not lab_group.is_member(request.user):
                        return Response(
                            {"error": "You are not a member of the specified lab group"},
                            status=status.HTTP_403_FORBIDDEN,
                        )
                except LabGroup.DoesNotExist:
                    return Response({"error": "Lab group not found"}, status=status.HTTP_404_NOT_FOUND)

            # Create metadata table from template
            metadata_table = template.create_table_from_template(
                table_name=custom_name,
                creator=request.user,
                sample_count=sample_count,
                description=description or f"Metadata table for job: {job}",
                lab_group=lab_group,
            )

            # Set source_app to 'ccm' to mark it as CCM-managed
            metadata_table.source_app = "ccm"
            metadata_table.save(update_fields=["source_app"])

            # Link the metadata table to the job
            job.metadata_table = metadata_table
            job.save(update_fields=["metadata_table"])

            # Return the created metadata table info
            serializer = MetadataTableSerializer(metadata_table, context={"request": request})
            return Response(
                {
                    "message": "Metadata table created successfully from template",
                    "metadata_table": serializer.data,
                    "job_id": job.id,
                },
                status=status.HTTP_201_CREATED,
            )

        except MetadataTableTemplate.DoesNotExist:
            return Response({"error": "Template not found"}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response(
                {"error": f"Failed to create metadata table from template: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class InstrumentUsageViewSet(DeletionLogMixin, BaseViewSet):
    """ViewSet for InstrumentUsage model."""

    queryset = InstrumentUsage.objects.all()
    serializer_class = InstrumentUsageSerializer
    filterset_fields = {
        "user": ["exact"],
        "instrument": ["exact"],
        "approved": ["exact"],
        "maintenance": ["exact"],
        "approved_by": ["exact"],
        "time_started": ["gte", "lte", "gt", "lt"],
        "time_ended": ["gte", "lte", "gt", "lt"],
        "updated_at": ["gte", "lte"],
    }
    search_fields = ["description"]
    ordering_fields = ["time_started", "time_ended", "usage_hours", "created_at"]
    ordering = ["-time_started"]

    def get_queryset(self):
        """
        Bookings on instruments the user can see, and a single booking linked from a readable session.

        Changes are limited to the user's own bookings and those on instruments they manage.
        """
        user = self.request.user
        queryset = InstrumentUsage.objects.all()
        if user.is_staff or user.is_superuser:
            return queryset
        if self.request.method not in SAFE_METHODS:
            return queryset.filter(Q(user=user) | instrument_manager_q(user, "instrument__")).distinct()
        visible_q = instrument_viewer_q(user, "instrument__")
        if reads_one_object(self):
            visible_q |= booking_in_readable_session_q(user)
        return queryset.filter(visible_q).distinct()

    def perform_create(self, serializer):
        """Only users who can book the instrument, and only when it accepts bookings, can create a booking."""
        instrument = serializer.validated_data.get("instrument")
        user = self.request.user
        if instrument is not None:
            if not instrument.user_can_book(user):
                raise PermissionDenied("You cannot book this instrument")
            if not instrument.accepts_bookings and not (user.is_staff or user.is_superuser):
                raise PermissionDenied("This instrument does not accept bookings")
        serializer.save(user=user)

    def perform_update(self, serializer):
        """Only the booker who can still book the instrument, its managers, or staff can change a booking."""
        if not serializer.instance.user_can_edit(self.request.user):
            raise PermissionDenied("You cannot change this booking")
        serializer.save()

    def perform_destroy(self, instance):
        """Only the booker who can still book the instrument, its managers, or staff can delete a booking."""
        if not instance.user_can_delete(self.request.user):
            raise PermissionDenied("You cannot delete this booking")
        super().perform_destroy(instance)

    @extend_schema(tags=["instrument-usage"], responses={200: InstrumentUsageSerializer(many=True)})
    @action(detail=False, methods=["get"])
    def my_usage(self, request):
        """Get current user's usage records."""
        user_usage = self.get_queryset().filter(user=request.user)

        page = self.paginate_queryset(user_usage)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(user_usage, many=True)
        return Response(serializer.data)


class MaintenanceLogViewSet(BaseViewSet):
    """ViewSet for MaintenanceLog model."""

    queryset = MaintenanceLog.objects.all()
    serializer_class = MaintenanceLogSerializer
    filterset_fields = ["maintenance_type", "status", "instrument", "created_by", "is_template"]
    search_fields = ["maintenance_description", "maintenance_notes"]
    ordering_fields = ["maintenance_date", "maintenance_type", "status", "created_at"]
    ordering = ["-maintenance_date"]

    def get_queryset(self):
        """
        Filter maintenance logs based on instrument permission system.
        Users can see logs they created, logs for instruments they own,
        or logs for instruments they have manage permissions on.
        """
        user = self.request.user
        queryset = super().get_queryset()

        if user.is_staff or user.is_superuser:
            return queryset

        permitted_instrument_ids = InstrumentPermission.objects.filter(user=user, can_manage=True).values_list(
            "instrument_id", flat=True
        )

        return queryset.filter(
            Q(created_by=user) | Q(instrument__user=user) | Q(instrument_id__in=permitted_instrument_ids)
        )

    def perform_create(self, serializer):
        """
        Create maintenance log.
        Requires can_manage permission on the instrument or staff/superuser.
        """
        user = self.request.user
        instrument = serializer.validated_data.get("instrument")

        if not instrument:
            raise PermissionDenied("Instrument is required for maintenance logs")

        if not (user.is_staff or user.is_superuser or instrument.user_can_manage(user)):
            raise PermissionDenied("Only staff or users with manage permissions can create maintenance logs")

        serializer.save(created_by=user)

    def perform_update(self, serializer):
        """
        Update maintenance log.
        Uses instrument permission system.
        """
        maintenance_log = serializer.instance

        if not maintenance_log.user_can_edit(self.request.user):
            raise PermissionDenied("You do not have permission to edit this maintenance log")

        serializer.save()

    def perform_destroy(self, instance):
        """
        Delete maintenance log.
        Uses instrument permission system.
        """
        if not instance.user_can_delete(self.request.user):
            raise PermissionDenied("You do not have permission to delete this maintenance log")

        instance.delete()


class StorageObjectViewSet(BaseViewSet):
    """ViewSet for StorageObject model."""

    queryset = StorageObject.objects.select_related("stored_at", "user", "remote_host").all()
    serializer_class = StorageObjectSerializer
    filterset_fields = {
        "object_type": ["exact"],
        "stored_at": ["exact", "isnull"],
        "can_delete": ["exact"],
        "is_vaulted": ["exact"],
        "user": ["exact"],
    }
    search_fields = ["object_name", "object_description"]
    ordering_fields = ["object_name", "object_type", "created_at", "updated_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        """Filter storage objects by user access."""
        user = self.request.user

        if user.is_staff or user.is_superuser:
            return self.queryset

        accessible_ids = set()
        all_storage_objects = StorageObject.objects.prefetch_related("access_lab_groups", "stored_at").all()

        for storage_obj in all_storage_objects:
            if storage_obj.can_access(user):
                accessible_ids.add(storage_obj.id)

        return self.queryset.filter(Q(id__in=accessible_ids) | Q(user=user))

    def perform_create(self, serializer):
        """Set the user when creating a storage object."""
        serializer.save(user=self.request.user)


class ReagentViewSet(BaseViewSet):
    """ViewSet for Reagent model."""

    queryset = Reagent.objects.all()
    serializer_class = ReagentSerializer
    filterset_fields = ["unit", "name"]
    search_fields = ["name", "unit"]
    ordering_fields = ["name", "unit", "created_at"]
    ordering = ["name"]


class StoredReagentViewSet(DeletionLogMixin, BaseViewSet):
    """ViewSet for StoredReagent model."""

    queryset = StoredReagent.objects.all()
    serializer_class = StoredReagentSerializer
    filterset_fields = {
        "reagent": ["exact"],
        "quantity": ["exact", "gte", "lte", "gt", "lt"],
        "molecular_weight": ["exact", "gte", "lte", "gt", "lt", "isnull"],
        "expiration_date": ["exact", "gte", "lte", "gt", "lt", "isnull"],
        "updated_at": ["gte", "lte"],
    }
    search_fields = ["reagent__name", "notes", "reagent__unit", "barcode"]
    ordering_fields = ["quantity", "molecular_weight", "expiration_date", "created_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        """
        Filter stored reagents by access control, with optional sub-storage inclusion.

        Query parameters:
        - storage_object: Filter by storage object ID
        - include_sub_storage: If 'true', include reagents from all nested child storage objects
        """
        user = self.request.user

        if user.is_staff or user.is_superuser:
            queryset = StoredReagent.objects.all()
        else:
            accessible_ids = {reagent.id for reagent in StoredReagent.objects.all() if reagent.can_access(user)}
            accessible_q = Q(id__in=accessible_ids)
            if reads_one_object(self):
                accessible_q |= session_reader_q(user, "reagent_actions__session__")
            queryset = StoredReagent.objects.filter(accessible_q).distinct()

        storage_object_id = self.request.query_params.get("storage_object")
        include_sub_storage = self.request.query_params.get("include_sub_storage", "").lower() == "true"

        if storage_object_id:
            try:
                storage_obj = StorageObject.objects.get(id=storage_object_id)

                if include_sub_storage:

                    def get_all_sub_storage_ids(storage):
                        """Recursively get all child storage object IDs."""
                        ids = [storage.id]
                        for child in StorageObject.objects.filter(stored_at=storage):
                            ids.extend(get_all_sub_storage_ids(child))
                        return ids

                    all_storage_ids = get_all_sub_storage_ids(storage_obj)
                    queryset = queryset.filter(storage_object_id__in=all_storage_ids)
                else:
                    queryset = queryset.filter(storage_object_id=storage_object_id)
            except StorageObject.DoesNotExist:
                queryset = queryset.none()

        return queryset

    def perform_create(self, serializer):
        """Set the user when creating a stored reagent."""
        serializer.save(user=self.request.user)

    @extend_schema(tags=["stored-reagents"], responses={200: StoredReagentSerializer(many=True)})
    @action(detail=False, methods=["get"], pagination_class=None)
    def low_stock(self, request):
        """Get stored reagents with low stock based on individual threshold."""
        low_stock_reagents = self.get_queryset().filter(
            quantity__lte=models.F("low_stock_threshold"), low_stock_threshold__isnull=False, quantity__gt=0
        )

        serializer = self.get_serializer(low_stock_reagents, many=True)
        return Response(serializer.data)

    @extend_schema(
        tags=["stored-reagents"],
        request=ReagentTestNotificationSerializer,
        responses={
            200: TestNotificationSentSerializer,
            400: ErrorSerializer,
            403: ErrorSerializer,
            404: ErrorSerializer,
            500: ErrorSerializer,
        },
    )
    @action(detail=True, methods=["post"], permission_classes=[IsAuthenticated])
    def send_test_notification(self, request, pk=None):
        """
        Send a test notification for this stored reagent.
        Only accessible by staff or admin users.

        Request body should contain:
        - notification_type: One of 'low_stock', 'expired', 'expiring_soon'
        - recipient_id: Optional user ID to send to (defaults to current user)
        """
        if not (request.user.is_staff or request.user.is_superuser):
            return Response(
                {"error": "Only staff or admin users can send test notifications"},
                status=status.HTTP_403_FORBIDDEN,
            )

        stored_reagent = self.get_object()

        notification_type = request.data.get("notification_type", "low_stock")
        recipient_id = request.data.get("recipient_id")

        valid_types = ["low_stock", "expired", "expiring_soon"]
        if notification_type not in valid_types:
            return Response(
                {"error": f"Invalid notification_type. Must be one of: {', '.join(valid_types)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Determine recipient
        if recipient_id:
            User = get_user_model()
            try:
                recipient = User.objects.get(pk=recipient_id)
            except User.DoesNotExist:
                return Response({"error": "Recipient user not found"}, status=status.HTTP_404_NOT_FOUND)
        else:
            recipient = request.user

        # Send test notification
        success = send_reagent_alert(
            stored_reagent=stored_reagent, alert_type=notification_type, notify_users=[recipient]
        )

        if success:
            return Response(
                {
                    "success": True,
                    "message": f"Test notification sent to {recipient.username}",
                    "notification_type": notification_type,
                }
            )
        else:
            return Response(
                {"error": "Failed to send notification. CCMC may not be available."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @extend_schema(tags=["stored-reagents"], responses={200: MetadataTableSerializer, 404: ErrorSerializer})
    @action(detail=True, methods=["get"])
    def metadata(self, request, pk=None):
        """Get metadata table details for this stored reagent."""
        stored_reagent = self.get_object()

        if not stored_reagent.metadata_table:
            return Response(
                {"error": "No metadata table found for this stored reagent"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = MetadataTableSerializer(stored_reagent.metadata_table, context={"request": request})
        return Response(serializer.data)

    @extend_schema(
        tags=["stored-reagents"],
        request=MetadataColumnFieldsSerializer,
        responses={
            201: MetadataColumnAddedSerializer,
            400: ErrorSerializer,
            404: ErrorSerializer,
            500: ErrorSerializer,
        },
    )
    @action(detail=True, methods=["post"])
    def add_metadata_column(self, request, pk=None):
        """Add a column to the stored reagent's metadata table."""
        stored_reagent = self.get_object()

        if not stored_reagent.metadata_table:
            return Response(
                {"error": "No metadata table found for this stored reagent"}, status=status.HTTP_404_NOT_FOUND
            )

        # Get column data from request
        column_data = request.data

        if not column_data.get("name"):
            return Response({"error": "name is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            # Create the column linked to this metadata table
            column = MetadataColumn.objects.create(
                metadata_table=stored_reagent.metadata_table,
                name=column_data["name"],
                type=column_data.get("type", "characteristics"),
                value=column_data.get("value", ""),
                ontology_type=column_data.get("ontology_type"),
                column_position=stored_reagent.metadata_table.get_column_count(),
                mandatory=column_data.get("mandatory", False),
                hidden=column_data.get("hidden", False),
                readonly=column_data.get("readonly", False),
                template_id=column_data_with_visible_template(
                    {"template_id": column_data.get("template_id")}, request.user
                ).get("template_id"),
            )

            serializer = MetadataColumnSerializer(column)
            return Response(
                {"message": "Column added successfully", "column": serializer.data}, status=status.HTTP_201_CREATED
            )

        except Exception as e:
            return Response(
                {"error": f"Failed to create column: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(
        tags=["stored-reagents"],
        parameters=[OpenApiParameter("column_id", int, OpenApiParameter.PATH)],
        responses={200: ActionMessageSerializer, 404: ErrorSerializer, 500: ErrorSerializer},
    )
    @action(detail=True, methods=["delete"], url_path="remove_metadata_column/(?P<column_id>[^/.]+)")
    def remove_metadata_column(self, request, pk=None, column_id=None):
        """Remove a column from the stored reagent's metadata table."""
        stored_reagent = self.get_object()

        if not stored_reagent.metadata_table:
            return Response(
                {"error": "No metadata table found for this stored reagent"}, status=status.HTTP_404_NOT_FOUND
            )

        try:
            column = get_object_or_404(MetadataColumn, id=column_id, metadata_table=stored_reagent.metadata_table)

            column_name = column.name
            column.delete()

            return Response({"message": f'Column "{column_name}" removed successfully'})

        except Exception as e:
            return Response(
                {"error": f"Failed to remove column: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(
        tags=["stored-reagents"],
        request=MetadataValueUpdateSerializer,
        responses={
            200: MetadataValueUpdatedSerializer,
            400: ErrorSerializer,
            404: ErrorSerializer,
            500: ErrorSerializer,
        },
    )
    @action(detail=True, methods=["patch"])
    def update_metadata_value(self, request, pk=None):
        """Update default values in the stored reagent's metadata table."""
        stored_reagent = self.get_object()

        if not stored_reagent.metadata_table:
            return Response(
                {"error": "No metadata table found for this stored reagent"}, status=status.HTTP_404_NOT_FOUND
            )

        column_id = request.data.get("column_id")
        new_value = request.data.get("value", "")

        if not column_id:
            return Response({"error": "column_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            column = get_object_or_404(MetadataColumn, id=column_id, metadata_table=stored_reagent.metadata_table)

            column.value = new_value
            column.save()

            return Response(
                {"message": "Metadata value updated successfully", "column_name": column.name, "new_value": new_value}
            )

        except Exception as e:
            return Response(
                {"error": f"Failed to update metadata value: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @extend_schema(
        tags=["stored-reagents"], responses={200: AnnotationFolderSerializer(many=True), 404: ErrorSerializer}
    )
    @action(detail=True, methods=["get"])
    def folders(self, request, pk=None):
        """Get annotation folders for this stored reagent."""
        stored_reagent = self.get_object()

        if not stored_reagent.user:
            return Response({"error": "StoredReagent has no user assigned"}, status=status.HTTP_404_NOT_FOUND)

        folders = AnnotationFolder.objects.filter(
            owner=stored_reagent.user,
            resource_type=ResourceType.FILE,
            folder_name__in=["MSDS", "Certificates", "Manuals"],
        )

        serializer = AnnotationFolderSerializer(folders, many=True)
        return Response(serializer.data)


class ExternalContactViewSet(BaseViewSet):
    """ViewSet for ExternalContact model. Staff/admin only."""

    queryset = ExternalContact.objects.all()
    serializer_class = ExternalContactSerializer
    filterset_fields = ["user"]
    search_fields = ["contact_name"]
    ordering_fields = ["contact_name", "created_at"]
    ordering = ["contact_name"]

    def get_queryset(self):
        """Only staff and admin users can view external contacts."""
        if self.request.user.is_staff or self.request.user.is_superuser:
            return self.queryset
        return self.queryset.none()

    def perform_create(self, serializer):
        """
        Set the user when creating an external contact.
        Only staff or admin users can create external contacts.
        """
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can create external contacts")
        serializer.save(user=self.request.user)

    def perform_update(self, serializer):
        """Only staff or admin users can update external contacts."""
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can update external contacts")
        serializer.save()

    def perform_destroy(self, instance):
        """Only staff or admin users can delete external contacts."""
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can delete external contacts")
        instance.delete()


class ExternalContactDetailsViewSet(BaseViewSet):
    """ViewSet for ExternalContactDetails model. Staff/admin only."""

    queryset = ExternalContactDetails.objects.all()
    serializer_class = ExternalContactDetailsSerializer
    filterset_fields = ["contact_type"]
    search_fields = ["contact_method_alt_name", "contact_value"]
    ordering_fields = ["contact_type", "created_at"]
    ordering = ["contact_type"]

    def get_queryset(self):
        """Only staff and admin users can view external contact details."""
        if self.request.user.is_staff or self.request.user.is_superuser:
            return self.queryset
        return self.queryset.none()

    def perform_create(self, serializer):
        """
        Create external contact details.
        Only staff or admin users can create external contact details.
        """
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can create external contact details")
        serializer.save()

    def perform_update(self, serializer):
        """Only staff or admin users can update external contact details."""
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can update external contact details")
        serializer.save()

    def perform_destroy(self, instance):
        """Only staff or admin users can delete external contact details."""
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can delete external contact details")
        instance.delete()


class SupportInformationViewSet(BaseViewSet):
    """ViewSet for SupportInformation model. Staff/admin only."""

    queryset = SupportInformation.objects.all()
    serializer_class = SupportInformationSerializer
    filterset_fields = ["vendor_name", "manufacturer_name", "location", "warranty_start_date", "warranty_end_date"]
    search_fields = ["vendor_name", "manufacturer_name", "serial_number"]
    ordering_fields = ["warranty_start_date", "warranty_end_date", "created_at"]
    ordering = ["-warranty_end_date"]

    def get_queryset(self):
        """Only staff and admin users can view support information."""
        if self.request.user.is_staff or self.request.user.is_superuser:
            return self.queryset
        return self.queryset.none()

    def perform_create(self, serializer):
        """
        Create support information.
        Only staff or admin users can create support information.
        """
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can create support information")
        serializer.save()

    def perform_update(self, serializer):
        """Only staff or admin users can update support information."""
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can update support information")
        serializer.save()

    def perform_destroy(self, instance):
        """Only staff or admin users can delete support information."""
        if not (self.request.user.is_staff or self.request.user.is_superuser):
            raise PermissionDenied("Only staff or admin users can delete support information")
        instance.delete()


class ReagentSubscriptionViewSet(BaseViewSet):
    """ViewSet for ReagentSubscription model."""

    queryset = ReagentSubscription.objects.all()
    serializer_class = ReagentSubscriptionSerializer
    filterset_fields = ["stored_reagent", "user", "notify_on_low_stock", "notify_on_expiry"]
    search_fields = ["stored_reagent__reagent__name", "user__username"]
    ordering_fields = ["created_at"]
    ordering = ["stored_reagent__reagent__name"]

    def perform_create(self, serializer):
        """Set the user when creating subscription."""
        serializer.save(user=self.request.user)

    @extend_schema(
        tags=["reagent-subscriptions"], filters=False, responses={200: ReagentSubscriptionSerializer(many=True)}
    )
    @action(detail=False, methods=["get"], pagination_class=None)
    def my_subscriptions(self, request):
        """Get current user's reagent subscriptions."""
        user_subscriptions = self.get_queryset().filter(user=request.user)

        serializer = self.get_serializer(user_subscriptions, many=True)
        return Response(serializer.data)


class ReagentActionViewSet(BaseViewSet):
    """ViewSet for ReagentAction model."""

    queryset = ReagentAction.objects.all()
    serializer_class = ReagentActionSerializer
    filterset_fields = ["reagent", "user", "action_type", "session", "step"]
    search_fields = ["reagent__reagent__name", "notes"]
    ordering_fields = ["quantity", "created_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        """Own actions, and actions of a session the user can read when reading one action or one session's actions."""
        queryset = super().get_queryset()
        user = self.request.user
        if user.is_staff or self.request.method not in SAFE_METHODS:
            return queryset
        if self.detail or self.request.query_params.get("session"):
            linked = ReagentAction.objects.filter(session_reader_q(user, "session__"))
            queryset = (queryset | linked).distinct()
        return queryset

    def perform_create(self, serializer):
        """Set the user when creating action record; the user must have access to the stored reagent."""
        stored_reagent = serializer.validated_data["reagent"]
        user = self.request.user
        if not (user.is_staff or user.is_superuser or stored_reagent.can_access(user)):
            raise PermissionDenied("You do not have access to this stored reagent")
        serializer.save(user=user)

    def perform_destroy(self, instance):
        """Only the booker within the deletion window, or staff, can delete a reagent action."""
        if not instance.user_can_delete(self.request.user):
            raise PermissionDenied("This reagent booking can no longer be deleted")
        instance.delete()

    @extend_schema(tags=["reagent-actions"], responses={200: ReagentActionSerializer(many=True)})
    @action(detail=False, methods=["get"])
    def my_actions(self, request):
        """Get current user's reagent actions."""
        user_actions = self.get_queryset().filter(user=request.user)

        page = self.paginate_queryset(user_actions)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(user_actions, many=True)
        return Response(serializer.data)


class InstrumentPermissionViewSet(BaseViewSet):
    """ViewSet for InstrumentPermission model."""

    queryset = InstrumentPermission.objects.all()
    serializer_class = InstrumentPermissionSerializer
    filterset_fields = ["instrument", "user", "can_view", "can_book", "can_manage"]
    search_fields = ["instrument__instrument_name", "user__username"]
    ordering_fields = ["created_at", "updated_at"]
    ordering = ["-created_at"]

    def get_queryset(self):
        """Staff see all permissions; others see their own and those of instruments they own or manage."""
        user = self.request.user
        if user.is_staff:
            return self.queryset
        managed_instruments = InstrumentPermission.objects.filter(user=user, can_manage=True).values("instrument_id")
        return self.queryset.filter(
            Q(user=user) | Q(instrument__user=user) | Q(instrument_id__in=managed_instruments)
        ).distinct()

    def _require_manage(self, instrument):
        if not instrument.user_can_manage(self.request.user):
            raise PermissionDenied("You don't have permission to manage access to this instrument")

    def perform_create(self, serializer):
        self._require_manage(serializer.validated_data["instrument"])
        serializer.save()

    def perform_update(self, serializer):
        self._require_manage(serializer.instance.instrument)
        new_instrument = serializer.validated_data.get("instrument")
        if new_instrument is not None and new_instrument != serializer.instance.instrument:
            self._require_manage(new_instrument)
        serializer.save()

    def perform_destroy(self, instance):
        self._require_manage(instance.instrument)
        instance.delete()


class InstrumentAnnotationFilter(django_filters.FilterSet):
    """Filter for InstrumentAnnotation with scratched support."""

    scratched = django_filters.BooleanFilter(field_name="annotation__scratched")

    class Meta:
        model = InstrumentAnnotation
        fields = ["instrument", "folder", "annotation", "scratched"]


class InstrumentAnnotationViewSet(BaseViewSet):
    """
    ViewSet for InstrumentAnnotation model.

    Permissions:
    - Maintenance documents: Only staff can view and edit
    - Other documents (Manuals, Certificates): Users with view rights can see,
      only managers can upload/edit/delete
    """

    queryset = InstrumentAnnotation.objects.all()
    serializer_class = InstrumentAnnotationSerializer
    filterset_class = InstrumentAnnotationFilter
    search_fields = ["annotation__annotation", "folder__folder_name"]
    ordering_fields = ["order", "created_at", "updated_at"]
    ordering = ["order"]

    def get_queryset(self):
        """Filter annotations by instrument access permissions and folder type."""
        user = self.request.user
        queryset = self.queryset.select_related("instrument", "folder")

        if user.is_staff:
            return queryset

        accessible_annotations = []
        for annotation_junction in queryset:
            instrument = annotation_junction.instrument
            folder = annotation_junction.folder

            # Maintenance documents are staff-only
            if folder.folder_name == "Maintenance":
                continue

            # For other documents, check if user can view the instrument
            if instrument.user_can_view(user):
                accessible_annotations.append(annotation_junction.id)

        return queryset.filter(id__in=accessible_annotations)

    def create(self, request, *args, **kwargs):
        """Create instrument annotation, handling annotation_data if provided."""
        annotation_data = request.data.get("annotation_data")

        if annotation_data:
            annotation_type = annotation_data.get("annotation_type", "text")
            annotation_text = annotation_data.get("annotation", "")

            if not annotation_text:
                return Response(
                    {"annotation_data": {"annotation": "This field is required for non-file annotations."}},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            folder_id = request.data.get("folder")

            folder = AnnotationFolder.objects.get(id=folder_id) if folder_id else None

            annotation = Annotation.objects.create(
                annotation=annotation_text,
                annotation_type=annotation_type,
                transcription=annotation_data.get("transcription"),
                language=annotation_data.get("language"),
                translation=annotation_data.get("translation"),
                scratched=annotation_data.get("scratched", False),
                folder=folder,
                owner=request.user,
            )

            data = request.data.copy()
            data["annotation"] = annotation.id
            if "annotation_data" in data:
                del data["annotation_data"]
            request._full_data = data

        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        """Update instrument annotation, handling annotation_data if provided."""
        annotation_data = request.data.get("annotation_data")

        if annotation_data:
            instance = self.get_object()
            if instance.annotation:
                if "annotation" in annotation_data:
                    instance.annotation.annotation = annotation_data["annotation"]
                if "transcription" in annotation_data:
                    instance.annotation.transcription = annotation_data["transcription"]
                if "language" in annotation_data:
                    instance.annotation.language = annotation_data["language"]
                if "translation" in annotation_data:
                    instance.annotation.translation = annotation_data["translation"]
                if "scratched" in annotation_data:
                    instance.annotation.scratched = annotation_data["scratched"]
                instance.annotation.save()

            data = request.data.copy()
            if "annotation_data" in data:
                del data["annotation_data"]
            request._full_data = data

        return super().update(request, *args, **kwargs)

    def perform_create(self, serializer):
        """Only managers can upload documents."""
        instrument = serializer.validated_data.get("instrument")
        if not instrument.user_can_manage(self.request.user):
            raise PermissionDenied("Only instrument managers can upload annotations")
        serializer.save()

    def perform_update(self, serializer):
        """Only managers can edit documents."""
        instrument = serializer.instance.instrument
        if not instrument.user_can_manage(self.request.user):
            raise PermissionDenied("Only instrument managers can edit annotations")
        serializer.save()

    def perform_destroy(self, instance):
        """Only managers can delete documents."""
        if not instance.instrument.user_can_manage(self.request.user):
            raise PermissionDenied("Only instrument managers can delete annotations")
        instance.delete()


class StoredReagentAnnotationFilter(django_filters.FilterSet):
    """Filter for StoredReagentAnnotation with scratched support."""

    scratched = django_filters.BooleanFilter(field_name="annotation__scratched")

    class Meta:
        model = StoredReagentAnnotation
        fields = ["stored_reagent", "folder", "annotation", "scratched"]


class StoredReagentAnnotationViewSet(BaseViewSet):
    """
    ViewSet for StoredReagentAnnotation model.

    Permissions:
    - View: Users who can access the storage object can view documents
    - Upload/Edit/Delete: Only staff or the original creator (stored_reagent.user)
    """

    queryset = StoredReagentAnnotation.objects.all()
    serializer_class = StoredReagentAnnotationSerializer
    filterset_class = StoredReagentAnnotationFilter
    search_fields = ["annotation__annotation", "folder__folder_name"]
    ordering_fields = ["order", "created_at", "updated_at"]
    ordering = ["order"]

    def get_queryset(self):
        """Filter annotations by stored reagent access permissions."""
        user = self.request.user
        queryset = self.queryset.select_related(
            "stored_reagent__storage_object", "stored_reagent__user", "annotation__owner"
        )

        if user.is_staff or user.is_superuser:
            return queryset

        accessible_annotations = []
        for annotation_junction in queryset:
            stored_reagent = annotation_junction.stored_reagent
            # Users who can access the storage can view documents
            if stored_reagent.storage_object and stored_reagent.storage_object.can_access(user):
                accessible_annotations.append(annotation_junction.id)

        return queryset.filter(id__in=accessible_annotations)

    def create(self, request, *args, **kwargs):
        """Create stored reagent annotation, handling annotation_data if provided."""
        annotation_data = request.data.get("annotation_data")

        if annotation_data:
            annotation_type = annotation_data.get("annotation_type", "text")
            annotation_text = annotation_data.get("annotation", "")

            if not annotation_text:
                return Response(
                    {"annotation_data": {"annotation": "This field is required for non-file annotations."}},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            folder_id = request.data.get("folder")

            folder = AnnotationFolder.objects.get(id=folder_id) if folder_id else None

            annotation = Annotation.objects.create(
                annotation=annotation_text,
                annotation_type=annotation_type,
                transcription=annotation_data.get("transcription"),
                language=annotation_data.get("language"),
                translation=annotation_data.get("translation"),
                scratched=annotation_data.get("scratched", False),
                folder=folder,
                owner=request.user,
            )

            data = request.data.copy()
            data["annotation"] = annotation.id
            if "annotation_data" in data:
                del data["annotation_data"]
            request._full_data = data

        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        """Update stored reagent annotation, handling annotation_data if provided."""
        annotation_data = request.data.get("annotation_data")

        if annotation_data:
            instance = self.get_object()
            if instance.annotation:
                if "annotation" in annotation_data:
                    instance.annotation.annotation = annotation_data["annotation"]
                if "transcription" in annotation_data:
                    instance.annotation.transcription = annotation_data["transcription"]
                if "language" in annotation_data:
                    instance.annotation.language = annotation_data["language"]
                if "translation" in annotation_data:
                    instance.annotation.translation = annotation_data["translation"]
                if "scratched" in annotation_data:
                    instance.annotation.scratched = annotation_data["scratched"]
                instance.annotation.save()

            data = request.data.copy()
            if "annotation_data" in data:
                del data["annotation_data"]
            request._full_data = data

        return super().update(request, *args, **kwargs)

    def perform_create(self, serializer):
        """Only staff or creator can upload documents."""
        stored_reagent = serializer.validated_data.get("stored_reagent")
        user = self.request.user

        if not (user.is_staff or user.is_superuser or stored_reagent.user == user):
            raise PermissionDenied("Only staff or the reagent creator can upload annotations")
        serializer.save()

    def perform_update(self, serializer):
        """Only staff or creator can edit documents."""
        stored_reagent = serializer.instance.stored_reagent
        user = self.request.user

        if not (user.is_staff or user.is_superuser or stored_reagent.user == user):
            raise PermissionDenied("Only staff or the reagent creator can edit annotations")
        serializer.save()

    def perform_destroy(self, instance):
        """Only staff or creator can delete documents."""
        stored_reagent = instance.stored_reagent
        user = self.request.user

        if not (user.is_staff or user.is_superuser or stored_reagent.user == user):
            raise PermissionDenied("Only staff or the reagent creator can delete annotations")
        instance.delete()


class MaintenanceLogAnnotationFilter(django_filters.FilterSet):
    """Filter for MaintenanceLogAnnotation with scratched support."""

    scratched = django_filters.BooleanFilter(field_name="annotation__scratched")

    class Meta:
        model = MaintenanceLogAnnotation
        fields = ["maintenance_log", "annotation", "scratched"]


class MaintenanceLogAnnotationViewSet(BaseViewSet):
    """ViewSet for MaintenanceLogAnnotation model."""

    queryset = MaintenanceLogAnnotation.objects.select_related(
        "maintenance_log", "maintenance_log__instrument", "annotation"
    ).all()
    serializer_class = MaintenanceLogAnnotationSerializer
    filterset_class = MaintenanceLogAnnotationFilter
    search_fields = ["annotation__annotation", "annotation__name"]
    ordering_fields = ["order", "created_at", "updated_at"]
    ordering = ["order", "created_at"]

    def get_queryset(self):
        """
        Filter maintenance log annotations based on instrument permission system.
        Users can see annotations for maintenance logs they created, logs for instruments they own,
        or logs for instruments they have manage permissions on.
        """
        user = self.request.user
        queryset = super().get_queryset()

        if user.is_staff or user.is_superuser:
            return queryset

        permitted_instrument_ids = InstrumentPermission.objects.filter(user=user, can_manage=True).values_list(
            "instrument_id", flat=True
        )

        return queryset.filter(
            Q(maintenance_log__created_by=user)
            | Q(maintenance_log__instrument__user=user)
            | Q(maintenance_log__instrument_id__in=permitted_instrument_ids)
        )

    def create(self, request, *args, **kwargs):
        """Create maintenance log annotation, handling annotation_data if provided."""
        annotation_data = request.data.get("annotation_data")

        if annotation_data:
            annotation_type = annotation_data.get("annotation_type", "text")
            annotation_text = annotation_data.get("annotation", "")

            if not annotation_text:
                return Response(
                    {"annotation_data": {"annotation": "This field is required for non-file annotations."}},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            annotation = Annotation.objects.create(
                annotation=annotation_text,
                annotation_type=annotation_type,
                transcription=annotation_data.get("transcription"),
                language=annotation_data.get("language"),
                translation=annotation_data.get("translation"),
                scratched=annotation_data.get("scratched", False),
                owner=request.user,
            )

            data = request.data.copy()
            data["annotation"] = annotation.id
            if "annotation_data" in data:
                del data["annotation_data"]
            request._full_data = data

        return super().create(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        """Update maintenance log annotation, handling annotation_data if provided."""
        annotation_data = request.data.get("annotation_data")

        if annotation_data:
            instance = self.get_object()
            if instance.annotation:
                if "annotation" in annotation_data:
                    instance.annotation.annotation = annotation_data["annotation"]
                if "transcription" in annotation_data:
                    instance.annotation.transcription = annotation_data["transcription"]
                if "language" in annotation_data:
                    instance.annotation.language = annotation_data["language"]
                if "translation" in annotation_data:
                    instance.annotation.translation = annotation_data["translation"]
                if "scratched" in annotation_data:
                    instance.annotation.scratched = annotation_data["scratched"]
                instance.annotation.save()

            data = request.data.copy()
            if "annotation_data" in data:
                del data["annotation_data"]
            request._full_data = data

        return super().update(request, *args, **kwargs)

    def perform_create(self, serializer):
        """
        Create maintenance log annotation.
        Requires can_manage permission on the instrument or staff/superuser.
        """
        user = self.request.user
        maintenance_log = serializer.validated_data.get("maintenance_log")

        if not maintenance_log:
            raise PermissionDenied("Maintenance log is required")

        if not maintenance_log.user_can_edit(user):
            raise PermissionDenied("You do not have permission to add annotations to this maintenance log")

        serializer.save()

    def perform_update(self, serializer):
        """
        Update maintenance log annotation.
        Uses instrument permission system through maintenance log.
        """
        maintenance_log_annotation = serializer.instance

        if not maintenance_log_annotation.can_edit(self.request.user):
            raise PermissionDenied("You do not have permission to edit this maintenance log annotation")

        serializer.save()

    def perform_destroy(self, instance):
        """
        Delete maintenance log annotation.
        Uses instrument permission system through maintenance log.
        """
        if not instance.can_delete(self.request.user):
            raise PermissionDenied("You do not have permission to delete this maintenance log annotation")

        instance.delete()


class InstrumentJobAnnotationViewSet(ModelViewSet):
    """ViewSet for InstrumentJobAnnotation model."""

    queryset = InstrumentJobAnnotation.objects.all()
    serializer_class = InstrumentJobAnnotationSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["instrument_job", "folder", "role", "annotation"]
    search_fields = ["instrument_job__job_name", "annotation__name"]
    ordering_fields = ["order", "created_at", "updated_at"]
    ordering = ["order"]

    def get_queryset(self):
        """Filter annotations by user access permissions."""
        user = self.request.user
        queryset = self.queryset.select_related("instrument_job", "annotation", "folder")

        if user.is_staff:
            return queryset

        accessible_annotations = []
        for annotation_junction in queryset:
            if annotation_junction.can_view(user):
                accessible_annotations.append(annotation_junction.id)

        return queryset.filter(id__in=accessible_annotations)

    def create(self, request, *args, **kwargs):
        """Create instrument job annotation, handling annotation_data if provided."""
        annotation_data = request.data.get("annotation_data")

        if annotation_data:
            annotation_type = annotation_data.get("annotation_type", "text")
            annotation_text = annotation_data.get("annotation", "")
            auto_transcribe = annotation_data.get("auto_transcribe", True)

            if not annotation_text:
                return Response(
                    {"annotation_data": {"annotation": "This field is required for non-file annotations."}},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            annotation = Annotation.objects.create(
                annotation=annotation_text,
                annotation_type=annotation_type,
                transcription=annotation_data.get("transcription"),
                language=annotation_data.get("language"),
                translation=annotation_data.get("translation"),
                scratched=annotation_data.get("scratched", False),
                owner=request.user,
            )

            queue_annotation_transcription(annotation, auto_transcribe)

            data = request.data.copy()
            data["annotation"] = annotation.id
            if "annotation_data" in data:
                del data["annotation_data"]
            request._full_data = data

        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        """
        Create instrument job annotation with permission checks.

        Automatically determines the role if not provided:
        - If user is job owner: role='user'
        - If user is assigned staff: role='staff'
        - If user is both, uses provided role or defaults to 'user'
        """
        instrument_job = serializer.validated_data.get("instrument_job")

        if not instrument_job:
            raise ValidationError({"instrument_job": "This field is required."})

        # Create a temporary instance to check permissions
        temp_instance = InstrumentJobAnnotation(instrument_job=instrument_job)
        if not temp_instance.can_create(self.request.user):
            raise PermissionDenied("You do not have permission to add annotations to this instrument job")

        # Auto-detect role if not provided
        role = serializer.validated_data.get("role")
        if not role:
            user = self.request.user
            is_owner = instrument_job.user == user
            is_staff = _can_edit_job_staff_only_columns(user, instrument_job)

            if is_owner and not is_staff:
                role = "user"
            elif is_staff and not is_owner:
                role = "staff"
            else:
                # User is both owner and staff, default to 'user'
                # They can explicitly set role='staff' if needed
                role = "user"

            serializer.validated_data["role"] = role

        serializer.save()

    def perform_update(self, serializer):
        """Update instrument job annotation with permission checks."""
        annotation_junction = serializer.instance

        if not annotation_junction.can_edit(self.request.user):
            raise PermissionDenied("You do not have permission to edit this annotation")

        serializer.save()

    def perform_destroy(self, instance):
        """
        Delete instrument job annotation with permission checks.

        If the annotation is a booking annotation, also delete any linked InstrumentUsage bookings.
        """
        if not instance.can_delete(self.request.user):
            raise PermissionDenied("You do not have permission to delete this annotation")

        if instance.annotation and instance.annotation.annotation_type == "booking":
            for usage_link in instance.instrument_usage_links.all():
                usage_link.instrument_usage.delete()

        instance.delete()

    @extend_schema(
        tags=["instrument-job-annotations"],
        request=None,
        responses={
            200: TranscriptionQueuedSerializer,
            400: ErrorSerializer,
            403: DetailSerializer,
            404: ErrorSerializer,
        },
    )
    @action(detail=True, methods=["post"])
    def retrigger_transcription(self, request, pk=None):
        """
        Retrigger transcription and translation for audio/video annotations.

        Staff and admin users can always retrigger. The annotation's author can request
        a transcription while the annotation has not been transcribed yet.
        Clears existing transcription data and queues a new transcription task.
        """
        instrument_job_annotation = self.get_object()
        annotation = instrument_job_annotation.annotation

        if not annotation:
            return Response({"error": "No annotation found"}, status=status.HTTP_404_NOT_FOUND)

        if not (request.user.is_staff or request.user.is_superuser):
            if not instrument_job_annotation.can_edit(request.user):
                raise PermissionDenied("You cannot request transcription for this annotation")
            if annotation.transcribed:
                raise PermissionDenied("Only staff and admin users can retrigger an existing transcription")

        if annotation.annotation_type not in ["audio", "video"]:
            return Response(
                {
                    "error": f"Cannot transcribe annotation of type '{annotation.annotation_type}'. Only 'audio' and 'video' types are supported."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not annotation.file:
            return Response({"error": "No file attached to this annotation"}, status=status.HTTP_400_BAD_REQUEST)

        annotation.transcribed = False
        annotation.transcription = None
        annotation.language = None
        annotation.translation = None
        annotation.save(update_fields=["transcribed", "transcription", "language", "translation"])

        queue_annotation_transcription(annotation, auto_transcribe=True)

        return Response(
            {"message": "Transcription task queued successfully", "annotation_id": annotation.id},
            status=status.HTTP_200_OK,
        )


class InstrumentUsageJobAnnotationViewSet(ModelViewSet):
    """ViewSet for InstrumentUsageJobAnnotation model."""

    queryset = InstrumentUsageJobAnnotation.objects.all()
    serializer_class = InstrumentUsageJobAnnotationSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["instrument_job_annotation", "instrument_usage"]
    search_fields = [
        "instrument_usage__instrument__instrument_name",
        "instrument_job_annotation__instrument_job__job_name",
    ]
    ordering_fields = ["order", "created_at", "updated_at"]
    ordering = ["order"]

    def get_queryset(self):
        """Filter instrument usage job annotations by user access permissions."""
        user = self.request.user
        queryset = self.queryset.select_related(
            "instrument_job_annotation__instrument_job", "instrument_usage__instrument"
        )

        if user.is_staff:
            return queryset

        accessible_links = []
        for link in queryset:
            if link.can_view(user):
                accessible_links.append(link.id)

        return queryset.filter(id__in=accessible_links)

    def perform_create(self, serializer):
        """Create instrument usage job annotation link with permission checks."""
        user = self.request.user
        instrument_job_annotation = serializer.validated_data.get("instrument_job_annotation")
        instrument_usage = serializer.validated_data.get("instrument_usage")

        if not instrument_job_annotation:
            raise PermissionDenied("Instrument job annotation is required")

        if not instrument_usage:
            raise PermissionDenied("Instrument usage is required")

        if not instrument_job_annotation.can_view(user):
            raise PermissionDenied("You do not have permission to link this job annotation")

        if not instrument_usage.user_can_view(user):
            raise PermissionDenied("You do not have permission to link this instrument usage")

        serializer.save()

    def perform_update(self, serializer):
        """Update instrument usage job annotation link with permission checks."""
        link = serializer.instance

        if not link.can_edit(self.request.user):
            raise PermissionDenied("You do not have permission to edit this link")

        serializer.save()

    def perform_destroy(self, instance):
        """Delete instrument usage job annotation link with permission checks."""
        if not instance.can_delete(self.request.user):
            raise PermissionDenied("You do not have permission to delete this link")

        instance.delete()
