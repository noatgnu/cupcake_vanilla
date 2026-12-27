"""
Chunked upload implementation for CUPCAKE Vanilla metadata files.
"""

import logging
import os
from typing import List

from drf_chunked_upload.serializers import ChunkedUploadSerializer
from drf_chunked_upload.views import ChunkedUploadView
from rest_framework import serializers, status
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ccc.chunked_upload import BaseChunkedUpload, ChunkedUploadSchema
from ccc.models import AsyncTaskStatus

from .models import MetadataTable
from .permissions import _effective_import_type
from .tasks.import_tasks import import_excel_task, import_sdrf_task
from .tasks.validation_tasks import validate_sdrf_file_task
from .utils import DEFAULT_SCHEMA_NAMES

logger = logging.getLogger(__name__)


def _parse_bool_param(data, key: str, default: bool = False) -> bool:
    """
    Coerce a multipart/form-data boolean-ish field to a real bool.

    Every value arrives as a string over multipart form data, so a raw ``data.get(key, default)``
    returns the literal string "false" for an unchecked/false value - which is truthy in Python and
    silently flips the field's real meaning. Delegates to DRF's own BooleanField for the same
    true/false string handling every serializer-validated endpoint in this app already gets for free.
    """
    if key not in data:
        return default
    try:
        return serializers.BooleanField().to_internal_value(data[key])
    except serializers.ValidationError:
        return default


class MetadataFileUpload(BaseChunkedUpload):
    """Custom chunked upload model for metadata files."""

    class Meta:
        app_label = "ccv"

    def get_allowed_extensions(self) -> List[str]:
        """Get list of allowed file extensions for metadata files."""
        return [".xlsx", ".xls", ".tsv", ".txt"]

    def get_allowed_mime_types(self) -> List[str]:
        """Get list of allowed MIME types for metadata files."""
        return [
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",  # .xlsx
            "application/vnd.ms-excel",  # .xls
            "text/tab-separated-values",  # .tsv
            "text/plain",  # .txt
            "application/octet-stream",  # Generic binary (fallback)
        ]


class MetadataFileUploadSerializer(ChunkedUploadSerializer):
    """Custom serializer for metadata file uploads."""

    class Meta:
        model = MetadataFileUpload
        fields = ("id", "file", "filename", "offset", "created_at", "status", "completed_at")
        read_only_fields = ("id", "created_at", "status", "completed_at")


class MetadataChunkedUploadView(ChunkedUploadView):
    """
    Chunked upload view for metadata files (SDRF, Excel, TSV).
    Supports large file uploads with progress tracking.
    """

    schema = ChunkedUploadSchema()

    model = MetadataFileUpload
    serializer_class = MetadataFileUploadSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser]

    def on_completion(self, uploaded_file, request):
        """Handle completion of file upload and metadata processing."""
        try:
            # Get processing parameters from request
            metadata_table_id = request.data.get("metadata_table_id")
            replace_existing = _parse_bool_param(request.data, "replace_existing")
            override_sample_count = _parse_bool_param(request.data, "override_sample_count")
            validate_only = _parse_bool_param(request.data, "validate_only")
            apply_schema_templates = _parse_bool_param(request.data, "apply_schema_templates")

            filename = uploaded_file.filename or uploaded_file.file.name
            file_ext = os.path.splitext(filename.lower())[1]

            if validate_only:
                if file_ext not in [".tsv", ".txt"]:
                    return Response(
                        {
                            "error": f"Unsupported file type for validation: {file_ext}. Only .tsv and .txt are supported."
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                schema_names_raw = request.data.get("schema_names", "default")
                if isinstance(schema_names_raw, str):
                    schema_names = [s.strip() for s in schema_names_raw.split(",") if s.strip()]
                else:
                    schema_names = list(schema_names_raw)

                validation_options = {
                    "schema_names": schema_names or DEFAULT_SCHEMA_NAMES,
                    "skip_ontology": _parse_bool_param(request.data, "skip_ontology"),
                    "use_ols_cache_only": _parse_bool_param(request.data, "use_ols_cache_only"),
                }

                task_status = AsyncTaskStatus.objects.create(
                    task_type="VALIDATE_SDRF_FILE",
                    user=request.user,
                    parameters={
                        "filename": filename,
                        "file_size": uploaded_file.file.size,
                        "validation_options": validation_options,
                    },
                )

                with open(uploaded_file.file.path, "rt", encoding="utf-8") as f:
                    file_content = f.read()

                job = validate_sdrf_file_task.delay(
                    file_content=file_content,
                    user_id=request.user.id,
                    validation_options=validation_options,
                    task_id=str(task_status.id),
                    chunked_upload_id=str(uploaded_file.id),
                )

                if job:
                    task_status.rq_job_id = job.id
                    task_status.save(update_fields=["rq_job_id"])

                return Response(
                    {"task_id": str(task_status.id), "message": "SDRF validation task queued successfully"},
                    status=status.HTTP_202_ACCEPTED,
                )

            if metadata_table_id:
                # Get target metadata table
                try:
                    metadata_table = MetadataTable.objects.get(id=metadata_table_id)

                    # Check permissions
                    if not metadata_table.can_edit(request.user):
                        return Response(
                            {"error": "Permission denied: cannot edit this metadata table"},
                            status=status.HTTP_403_FORBIDDEN,
                        )
                    import_type = _effective_import_type(
                        request.data.get("import_type", "both"), request.user, metadata_table
                    )
                    if file_ext in [".xlsx", ".xls"]:
                        task_type = "IMPORT_EXCEL"
                        task_status = AsyncTaskStatus.objects.create(
                            task_type=task_type,
                            user=request.user,
                            metadata_table=metadata_table,
                            parameters={
                                "filename": filename,
                                "replace_existing": replace_existing,
                                "file_size": uploaded_file.file.size,
                            },
                        )

                        with open(uploaded_file.file.path, "rb") as f:
                            file_content = f.read()

                        job = import_excel_task.delay(
                            metadata_table_id=metadata_table_id,
                            user_id=request.user.id,
                            file_data=file_content,
                            replace_existing=replace_existing,
                            task_id=str(task_status.id),
                            chunked_upload_id=str(uploaded_file.id),
                            override_sample_count=override_sample_count,
                            import_type=import_type,
                        )

                        # Update task with RQ job ID (if job was returned)
                        if job:
                            task_status.rq_job_id = job.id
                            task_status.save(update_fields=["rq_job_id"])

                    elif file_ext in [".tsv", ".txt"]:
                        task_type = "IMPORT_SDRF"
                        task_status = AsyncTaskStatus.objects.create(
                            task_type=task_type,
                            user=request.user,
                            metadata_table=metadata_table,
                            parameters={
                                "filename": filename,
                                "replace_existing": replace_existing,
                                "apply_schema_templates": apply_schema_templates,
                                "file_size": uploaded_file.file.size,
                            },
                        )

                        with open(uploaded_file.file.path, "rt") as f:
                            file_content = f.read()

                        job = import_sdrf_task.delay(
                            metadata_table_id=metadata_table_id,
                            user_id=request.user.id,
                            file_content=file_content,
                            replace_existing=replace_existing,
                            apply_schema_templates=apply_schema_templates,
                            task_id=str(task_status.id),
                            chunked_upload_id=str(uploaded_file.id),
                            override_sample_count=override_sample_count,
                            import_type=import_type,
                        )

                        # Update task with RQ job ID (if job was returned)
                        if job:
                            task_status.rq_job_id = job.id
                            task_status.save(update_fields=["rq_job_id"])

                    else:
                        return Response(
                            {"error": f"Unsupported file type: {file_ext}"}, status=status.HTTP_400_BAD_REQUEST
                        )

                    return Response(
                        {
                            "task_id": str(task_status.id),
                            "message": f"{task_type.replace('_', ' ').title()} task queued successfully",
                        },
                        status=status.HTTP_202_ACCEPTED,
                    )

                except MetadataTable.DoesNotExist:
                    result = {"error": "Invalid metadata_table_id"}
                    return Response(result, status=status.HTTP_400_BAD_REQUEST)
            else:
                # No metadata table specified - just return success
                result = {"message": "File uploaded successfully", "filename": uploaded_file.filename}
                return Response(result, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"Failed to process metadata file: {str(e)}")
            result = {"warning": f"File uploaded but processing failed: {str(e)}"}
            return Response(result, status=status.HTTP_200_OK)
