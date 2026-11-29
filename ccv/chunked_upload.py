"""
Chunked upload implementation for CUPCAKE Vanilla metadata files.
"""

import logging
import os
from typing import Any, Dict, List

from drf_chunked_upload.serializers import ChunkedUploadSerializer
from drf_chunked_upload.views import ChunkedUploadView
from openpyxl import load_workbook
from rest_framework import serializers, status
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ccc.chunked_upload import BaseChunkedUpload, ChunkedUploadSchema
from ccc.models import AsyncTaskStatus

from .models import MetadataColumn, MetadataTable, SamplePool
from .tasks.import_tasks import import_excel_task, import_sdrf_task
from .tasks.validation_tasks import validate_sdrf_file_task
from .utils import DEFAULT_SCHEMA_NAMES, apply_ontology_mapping_to_column, detect_pooled_samples, parse_sn_source_names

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
                            import_type="both",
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
                            import_type="both",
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

    def _process_excel_file(
        self,
        file_path: str,
        metadata_table: MetadataTable,
        create_pools: bool,
        replace_existing: bool,
        user: Any,
    ) -> Dict[str, Any]:
        """Process Excel file and extract metadata."""

        # Load Excel workbook
        wb = load_workbook(file_path, data_only=True)

        # Process main worksheet
        main_ws = wb["main"] if "main" in wb.sheetnames else wb.active

        # Convert to list of lists
        data = []
        for row in main_ws.iter_rows(values_only=True):
            if row and any(cell is not None for cell in row):  # Skip empty rows
                data.append([str(cell) if cell is not None else "" for cell in row])

        if not data:
            return {"error": "No data found in Excel file"}

        headers = data[0]
        data_rows = data[1:]

        return self._create_metadata_from_data(headers, data_rows, metadata_table, create_pools, replace_existing, user)

    def _process_text_file(
        self,
        file_path: str,
        metadata_table: MetadataTable,
        create_pools: bool,
        replace_existing: bool,
        user: Any,
    ) -> Dict[str, Any]:
        """Process text/TSV/SDRF file and extract metadata."""

        # Read file content
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read().strip()

        if not content:
            return {"error": "Empty file"}

        # Split into lines and parse
        lines = content.split("\n")

        # Detect delimiter (tab is preferred for SDRF)
        first_line = lines[0]
        delimiter = "\t" if "\t" in first_line else "," if "," in first_line else "\t"

        # Parse data
        headers = lines[0].split(delimiter)
        data_rows = [line.split(delimiter) for line in lines[1:] if line.strip()]

        return self._create_metadata_from_data(headers, data_rows, metadata_table, create_pools, replace_existing, user)

    def _create_metadata_from_data(
        self,
        headers: List[str],
        data_rows: List[List[str]],
        metadata_table: MetadataTable,
        create_pools: bool,
        replace_existing: bool,
        user: Any,
    ) -> Dict[str, Any]:
        """Create metadata columns and pools from parsed data."""

        created_columns = []
        created_pools = []

        # Clear existing columns if replace_existing is True
        if replace_existing:
            metadata_table.columns.all().delete()
            metadata_table.sample_pools.all().delete()

        # Update sample count based on data
        if data_rows:
            metadata_table.sample_count = len(data_rows)
            metadata_table.save(update_fields=["sample_count"])

        # Create metadata columns
        for i, header in enumerate(headers):
            # Parse header format: name[type] or just name
            if "[" in header and "]" in header:
                name = header.split("[")[0].strip()
                metadata_type = header.split("[")[1].rstrip("]").strip()
            else:
                name = header.strip()
                metadata_type = "characteristics"  # Default type

            if not name:  # Skip empty headers
                continue

            # Determine default value from first few non-empty rows
            default_value = ""
            for row in data_rows[:5]:  # Check first 5 rows
                if i < len(row) and row[i].strip():
                    default_value = row[i].strip()
                    break

            # Create metadata column first
            metadata_column = MetadataColumn.objects.create(
                metadata_table=metadata_table,
                name=name,
                type=metadata_type,
                column_position=i,
                value=default_value,
            )

            apply_ontology_mapping_to_column(metadata_column)

            # Convert value using SDRF conventions via MetadataColumn instance method
            if default_value:
                converted_value = metadata_column.convert_sdrf_to_metadata(default_value)
                if converted_value is not None:
                    metadata_column.value = converted_value
                    metadata_column.save(update_fields=["value"])

            created_columns.append(metadata_column)

        # Detect and create pools if requested
        if create_pools:
            pooled_column_index, sn_rows, pooled_rows = detect_pooled_samples(data_rows, headers)

            if pooled_column_index is not None:
                # Create pools from detected data
                import_pools_data = []

                # Process SN= rows (reference pools)
                for sn_row_idx in sn_rows:
                    if sn_row_idx < len(data_rows):
                        row = data_rows[sn_row_idx]
                        if pooled_column_index < len(row):
                            sdrf_value = row[pooled_column_index].strip()

                            if sdrf_value.startswith("SN="):
                                source_names = parse_sn_source_names(sdrf_value)

                                # Find source name column
                                source_name_column_index = None
                                for j, h in enumerate(headers):
                                    if "source name" in h.lower():
                                        source_name_column_index = j
                                        break

                                pool_name = (
                                    row[source_name_column_index]
                                    if source_name_column_index and source_name_column_index < len(row)
                                    else f"Pool {len(import_pools_data) + 1}"
                                )

                                # Find matching samples
                                pooled_only_samples = []
                                for sample_idx, sample_row in enumerate(data_rows):
                                    if (
                                        source_name_column_index
                                        and source_name_column_index < len(sample_row)
                                        and sample_row[source_name_column_index].strip() in source_names
                                    ):
                                        pooled_only_samples.append(sample_idx + 1)

                                import_pools_data.append(
                                    {
                                        "pool_name": pool_name,
                                        "pooled_only_samples": pooled_only_samples,
                                        "pooled_and_independent_samples": [],
                                        "is_reference": True,
                                        "sdrf_value": sdrf_value,
                                    }
                                )

                # Create SamplePool objects
                for pool_data in import_pools_data:
                    sample_pool, _ = SamplePool.objects.get_or_create(
                        metadata_table=metadata_table,
                        pool_name=pool_data["pool_name"],
                        defaults={
                            "pooled_only_samples": pool_data["pooled_only_samples"],
                            "pooled_and_independent_samples": pool_data["pooled_and_independent_samples"],
                            "is_reference": pool_data["is_reference"],
                            "created_by": metadata_table.creator,
                        },
                    )
                    created_pools.append(sample_pool)

        return {
            "message": "File processed successfully",
            "created_columns": len(created_columns),
            "created_pools": len(created_pools),
            "sample_rows": len(data_rows),
            "metadata_columns": [
                {
                    "id": col.id,
                    "name": col.name,
                    "type": col.type,
                    "position": col.column_position,
                }
                for col in created_columns
            ],
            "sample_pools": [
                {
                    "id": pool.id,
                    "name": pool.pool_name,
                    "total_samples": pool.get_total_samples(),
                    "is_reference": pool.is_reference,
                }
                for pool in created_pools
            ],
        }
