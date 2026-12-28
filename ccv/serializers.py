"""
Django REST Framework serializers for CUPCAKE Vanilla metadata models.
"""

import re

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from ccc.models import AsyncTaskStatus, LabGroup
from ccv.vocabularies.access import can_manage_vocabulary

from .models import (
    BTOTerm,
    CellOntology,
    ChEBICompound,
    DataSourceVersion,
    DiseaseOntologyTerm,
    FavouriteMetadataOption,
    HumanDisease,
    MetadataColumn,
    MetadataColumnTemplate,
    MetadataColumnTemplateShare,
    MetadataTable,
    MetadataTableTemplate,
    MondoDisease,
    MSUniqueVocabularies,
    NCBITaxonomy,
    PSIMSOntology,
    SamplePool,
    Schema,
    Species,
    SubcellularLocation,
    Tissue,
    UberonAnatomy,
    Unimod,
    Vocabulary,
    VocabularyTerm,
)
from .ontology_registry import registry
from .utils import ANNOTATION_TOOL_PATTERN, DEFAULT_SCHEMA_NAMES


def validate_vocabulary_key(value, user=None, metadata_table=None):
    """Raise a validation error unless the value is empty or the key of a vocabulary the user can use in the table."""
    if not value:
        return value
    vocabularies = (
        Vocabulary.objects.visible_to(user, metadata_table) if user is not None else Vocabulary.objects.usable()
    )
    if not vocabularies.filter(key=value).exists():
        raise serializers.ValidationError(f"{value!r} is not an available vocabulary")
    return value


class MetadataColumnSerializer(serializers.ModelSerializer):
    """Serializer for MetadataColumn model."""

    metadata_table_name = serializers.CharField(
        source="metadata_table.name", read_only=True, allow_null=True, default=None
    )
    template_name = serializers.CharField(source="template.name", read_only=True, allow_null=True, default=None)
    validators = serializers.JSONField(source="template.validators", read_only=True, allow_null=True, default=list)
    input_type = serializers.CharField(source="template.input_type", read_only=True, allow_null=True, default=None)
    units = serializers.JSONField(source="template.units", read_only=True, allow_null=True, default=list)
    custom_validation_rules = serializers.JSONField(
        source="template.custom_validation_rules", read_only=True, allow_null=True, default=dict
    )
    display_name = serializers.SerializerMethodField()

    class Meta:
        model = MetadataColumn
        fields = [
            "id",
            "metadata_table",
            "metadata_table_name",
            "template",
            "template_name",
            "name",
            "display_name",
            "type",
            "column_position",
            "value",
            "not_applicable",
            "not_available",
            "mandatory",
            "hidden",
            "auto_generated",
            "readonly",
            "modifiers",
            "ontology_type",
            "ontology_options",
            "custom_ontology_filters",
            "suggested_values",
            "enable_typeahead",
            "possible_default_values",
            "validators",
            "input_type",
            "units",
            "custom_validation_rules",
            "staff_only",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "created_at",
            "updated_at",
            "suggested_values",
            "possible_default_values",
            "validators",
            "input_type",
            "units",
            "custom_validation_rules",
            "display_name",
        ]

    def validate_ontology_type(self, value):
        """The key of a vocabulary the requesting user can use in the column's table, or empty."""
        request = self.context.get("request")
        table = getattr(self.instance, "metadata_table", None)
        table_id = str(getattr(self, "initial_data", {}).get("metadata_table", "")) if table is None else ""
        if table_id.isdigit():
            table = MetadataTable.objects.filter(pk=int(table_id)).first()
        return validate_vocabulary_key(value, request.user if request else None, table)

    def get_display_name(self, obj) -> str:
        """
        Get display name from template.name if available, otherwise return column name.

        Returns the template's name (friendly display name) if column has a template.
        Otherwise returns the column's name field (technical SDRF name).
        """
        if obj.template and obj.template.name:
            return obj.template.name
        return obj.name

    def validate_modifiers(self, value):
        """Validate that modifiers is a valid JSON structure."""
        if value and not isinstance(value, list):
            raise serializers.ValidationError("Modifiers must be a valid JSON array.")
        return value


class SamplePoolSerializer(serializers.ModelSerializer):
    """Serializer for SamplePool model."""

    metadata_table_name = serializers.CharField(source="metadata_table.name", read_only=True)
    total_samples = serializers.IntegerField(source="get_total_samples", read_only=True)
    all_sample_indices = serializers.ListField(source="get_all_sample_indices", read_only=True)
    metadata_columns = serializers.SerializerMethodField()
    sdrf_value = serializers.CharField(read_only=True)

    class Meta:
        model = SamplePool
        fields = [
            "id",
            "pool_name",
            "pool_description",
            "pooled_only_samples",
            "pooled_and_independent_samples",
            "is_reference",
            "sdrf_value",
            "metadata_table",
            "metadata_table_name",
            "total_samples",
            "all_sample_indices",
            "metadata_columns",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    @extend_schema_field(MetadataColumnSerializer(many=True))
    def get_metadata_columns(self, obj):
        """Get the metadata columns for this sample pool."""
        columns = obj.metadata_columns.select_related("template").order_by("column_position")
        return MetadataColumnSerializer(columns, many=True, context=self.context).data

    def validate_pooled_only_samples(self, value):
        """Validate that pooled_only_samples is a list of integers."""
        if not isinstance(value, list):
            raise serializers.ValidationError("Must be a list of sample indices.")
        for item in value:
            if not isinstance(item, int) or item < 1:
                raise serializers.ValidationError("Sample indices must be positive integers.")
        return value

    def validate_pooled_and_independent_samples(self, value):
        """Validate that pooled_and_independent_samples is a list of integers."""
        if not isinstance(value, list):
            raise serializers.ValidationError("Must be a list of sample indices.")
        for item in value:
            if not isinstance(item, int) or item < 1:
                raise serializers.ValidationError("Sample indices must be positive integers.")
        return value


class MetadataTableSerializer(serializers.ModelSerializer):
    """Serializer for MetadataTable model."""

    columns = serializers.SerializerMethodField()
    sample_pools = serializers.SerializerMethodField()
    column_count = serializers.IntegerField(source="get_column_count", read_only=True)
    sample_range = serializers.CharField(source="get_sample_range", read_only=True)
    owner_username = serializers.CharField(source="owner.username", read_only=True, allow_null=True, default=None)
    lab_group_name = serializers.CharField(source="lab_group.name", read_only=True, allow_null=True, default=None)
    can_edit = serializers.SerializerMethodField()

    # Field for confirming sample count changes that would remove data
    sample_count_confirmed = serializers.BooleanField(
        default=False,
        write_only=True,
        required=False,
        help_text="Confirmation that user understands reducing sample count will remove data",
    )

    class Meta:
        model = MetadataTable
        fields = [
            "id",
            "name",
            "description",
            "sample_count",
            "sample_count_confirmed",
            "version",
            "owner",
            "owner_username",
            "lab_group",
            "lab_group_name",
            "is_locked",
            "is_published",
            "content_type",
            "object_id",
            "columns",
            "sample_pools",
            "column_count",
            "sample_range",
            "can_edit",
            "source_app",
            "share_token",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at", "share_token"]

    @extend_schema_field(MetadataColumnSerializer(many=True))
    def get_columns(self, obj):
        """Get the columns for this metadata table."""
        columns = obj.columns.select_related("template").order_by("column_position")
        return MetadataColumnSerializer(columns, many=True, context=self.context).data

    @extend_schema_field(SamplePoolSerializer(many=True))
    def get_sample_pools(self, obj):
        """Get the sample pools for this metadata table."""
        sample_pools = obj.sample_pools.all().order_by("created_at")
        return SamplePoolSerializer(sample_pools, many=True, context=self.context).data

    def get_can_edit(self, obj) -> bool:
        """Check if current user can edit this table."""
        request = self.context.get("request")
        if request and request.user:
            return obj.can_edit(request.user)
        return False

    def validate(self, attrs):
        """Validate sample count changes and require confirmation if data will be removed."""
        # Check if sample_count is being updated
        if "sample_count" in attrs:
            new_sample_count = attrs["sample_count"]

            # If updating an existing instance
            if self.instance:
                current_sample_count = self.instance.sample_count

                # If reducing sample count, validate and require confirmation
                if new_sample_count < current_sample_count:
                    validation_result = self.instance.validate_sample_count_change(new_sample_count)

                    # If there are warnings (data will be removed) and no confirmation
                    if validation_result["warnings"] and not attrs.get("sample_count_confirmed", False):
                        # Provide detailed error with information about what will be affected
                        error_details = {
                            "current_sample_count": current_sample_count,
                            "new_sample_count": new_sample_count,
                            "requires_confirmation": True,
                            "validation_result": validation_result,
                        }

                        raise serializers.ValidationError(
                            {
                                "sample_count": (
                                    f"Reducing sample count from {current_sample_count} to {new_sample_count} "
                                    "will remove data. Set sample_count_confirmed=true to proceed."
                                ),
                                "sample_count_confirmation_details": error_details,
                            }
                        )

        return attrs

    def create(self, validated_data):
        """Handle creation with sample_count_confirmed field removal."""
        # Remove the confirmation field from validated_data since it's not a model field
        validated_data.pop("sample_count_confirmed", False)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        """Handle sample count updates with proper cleanup."""
        # Remove the confirmation field from validated_data since it's not a model field
        validated_data.pop("sample_count_confirmed", False)

        # Check if sample_count is being updated
        if "sample_count" in validated_data:
            new_sample_count = validated_data["sample_count"]

            # If reducing sample count, apply the change with cleanup
            if new_sample_count < instance.sample_count:
                # Remove sample_count from validated_data to handle it separately
                validated_data.pop("sample_count")

                # Update other fields first
                for attr, value in validated_data.items():
                    setattr(instance, attr, value)
                instance.save()

                # Apply sample count change with cleanup
                instance.apply_sample_count_change(new_sample_count)

                return instance

        # For normal updates (no sample count reduction), use default behavior
        return super().update(instance, validated_data)


class MetadataTableTemplateSerializer(serializers.ModelSerializer):
    """Serializer for MetadataTableTemplate model."""

    owner_username = serializers.CharField(source="owner.username", read_only=True, allow_null=True, default=None)
    user_columns = MetadataColumnSerializer(many=True, read_only=True)
    user_column_ids = serializers.ListField(
        child=serializers.IntegerField(),
        write_only=True,
        required=False,
        help_text="List of MetadataColumn IDs to associate with this template",
    )
    column_count = serializers.IntegerField(source="user_columns.count", read_only=True)
    can_edit = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()
    schema_names = serializers.SerializerMethodField()

    class Meta:
        model = MetadataTableTemplate
        fields = [
            "id",
            "name",
            "description",
            "owner",
            "owner_username",
            "lab_group",
            "user_columns",
            "user_column_ids",
            "field_mask_mapping",
            "visibility",
            "is_default",
            "column_count",
            "created_at",
            "updated_at",
            "can_edit",
            "can_delete",
            "schema_names",
        ]
        read_only_fields = ["created_at", "updated_at", "can_edit", "can_delete", "schema_names"]

    def get_schema_names(self, obj) -> list[str]:
        """Names of the schemas this template was created from, if any (empty for a blank template)."""
        return list(obj.schemas.values_list("name", flat=True))

    def get_can_edit(self, obj) -> bool:
        """Check if current user can edit this template."""
        request = self.context.get("request")
        if request and request.user:
            return obj.can_edit(request.user)
        return False

    def get_can_delete(self, obj) -> bool:
        """Check if current user can delete this template."""
        request = self.context.get("request")
        if request and request.user:
            return obj.can_delete(request.user)
        return False

    def create(self, validated_data):
        user_column_ids = validated_data.pop("user_column_ids", [])
        template = super().create(validated_data)

        if user_column_ids:
            user_columns = MetadataColumn.objects.filter(id__in=user_column_ids)
            template.user_columns.set(user_columns)

        return template

    def update(self, instance, validated_data):
        user_column_ids = validated_data.pop("user_column_ids", None)
        template = super().update(instance, validated_data)

        if user_column_ids is not None:
            user_columns = MetadataColumn.objects.filter(id__in=user_column_ids)
            template.user_columns.set(user_columns)

        return template

    def validate_field_mask_mapping(self, value):
        """Validate that field_mask_mapping is a valid JSON structure."""
        if value and not isinstance(value, dict):
            raise serializers.ValidationError("Field mask mapping must be a valid JSON object.")
        return value


class FavouriteMetadataOptionSerializer(serializers.ModelSerializer):
    """Serializer for FavouriteMetadataOption model."""

    lab_group_name = serializers.CharField(source="lab_group.name", read_only=True, allow_null=True, default=None)
    user_username = serializers.CharField(source="user.username", read_only=True, allow_null=True, default=None)

    class Meta:
        model = FavouriteMetadataOption
        fields = [
            "id",
            "name",
            "type",
            "column_template",
            "value",
            "display_value",
            "user",
            "user_username",
            "lab_group",
            "lab_group_name",
            "is_global",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def validate(self, data):
        """Validate that global options don't have user or lab_group."""
        if data.get("is_global"):
            if data.get("user") or data.get("lab_group"):
                raise serializers.ValidationError(
                    "Global options cannot be associated with a specific user or lab group."
                )
        return data


class MetadataExportSerializer(serializers.Serializer):
    """Serializer for metadata export requests."""

    metadata_table_id = serializers.IntegerField(help_text="ID of the MetadataTable to export")
    metadata_column_ids = serializers.ListField(
        child=serializers.IntegerField(),
        help_text="List of MetadataColumn IDs to export",
    )
    sample_number = serializers.IntegerField(min_value=1, help_text="Number of samples")
    export_format = serializers.ChoiceField(
        choices=["excel", "csv", "sdrf"], default="excel", help_text="Export format"
    )
    include_pools = serializers.BooleanField(default=False, help_text="Whether to include sample pools in export")
    async_processing = serializers.BooleanField(
        default=False, help_text="Whether to process the export asynchronously via task queue"
    )
    validate_sdrf = serializers.BooleanField(
        default=False, help_text="Validate the SDRF export and report the results in X-SDRF-Validation-* headers"
    )
    include_annotation_tool = serializers.BooleanField(
        default=False,
        help_text="Write the application and version into comment[sdrf annotation tool] on every row of an SDRF export",
    )
    annotation_tool = serializers.RegexField(
        regex=ANNOTATION_TOOL_PATTERN,
        required=False,
        help_text="The application and version to write, such as cupcake-ios v1.4.0; defaults to this server's Cupcake",
    )
    pool_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        help_text="List of SamplePool IDs to include (if include_pools is True)",
    )
    lab_group_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        help_text="List of lab group IDs for favourite options (can be empty for none, or multiple IDs)",
    )


class MetadataImportSerializer(serializers.Serializer):
    """Serializer for metadata import requests."""

    file = serializers.FileField(help_text="SDRF file to import")
    metadata_table_id = serializers.IntegerField(help_text="ID of the metadata table to import data into")
    import_type = serializers.ChoiceField(
        choices=["user_metadata", "staff_metadata", "both"],
        default="user_metadata",
        help_text=(
            "Which columns this import is allowed to create/overwrite: 'user_metadata' skips staff-only "
            "columns entirely (both on replace_existing delete and on value writes), 'staff_metadata'/'both' "
            "touch every column."
        ),
    )
    create_pools = serializers.BooleanField(default=True, help_text="Whether to create sample pools from SDRF data")
    replace_existing = serializers.BooleanField(default=False, help_text="Whether to replace existing metadata columns")
    override_sample_count = serializers.BooleanField(
        default=False,
        help_text="Set the table's sample count to the number of rows in the file instead of keeping the larger count",
    )
    apply_schema_templates = serializers.BooleanField(
        default=False,
        help_text=(
            "When true and the target table is empty, parse the schema declared in the SDRF file "
            "(comment[sdrf template] column or legacy #template= header) and pre-populate the "
            "table's columns from the matching Schema's MetadataColumnTemplate definitions."
        ),
    )
    async_processing = serializers.BooleanField(
        default=False, help_text="Whether to process the import asynchronously via task queue"
    )

    def validate_metadata_table_id(self, value):
        """Validate that the metadata table exists."""
        try:
            MetadataTable.objects.get(id=value)
        except MetadataTable.DoesNotExist:
            raise serializers.ValidationError("Invalid metadata table ID.")
        return value


class SuggestColumnMappingSerializer(serializers.Serializer):
    """Serializer for column mapping suggestion requests."""

    file = serializers.FileField()
    algorithm = serializers.ChoiceField(choices=["name", "position", "none"], default="name")


class ColumnOverrideImportSerializer(serializers.Serializer):
    """Serializer for column override preview and commit requests."""

    file = serializers.FileField()
    column_mapping = serializers.JSONField()
    update_value = serializers.BooleanField(default=True)
    update_modifiers = serializers.BooleanField(default=True)
    normalize_ontology = serializers.BooleanField(default=True)


class ChunkedImportSerializer(serializers.Serializer):
    """Serializer for chunked import requests."""

    chunked_upload_id = serializers.UUIDField(help_text="ID of the completed chunked upload")
    metadata_table_id = serializers.IntegerField(help_text="ID of the metadata table to import data into")
    replace_existing = serializers.BooleanField(default=False, help_text="Whether to replace existing metadata columns")
    validate_ontologies = serializers.BooleanField(default=True, help_text="Whether to validate ontology terms")
    create_pools = serializers.BooleanField(
        default=True, help_text="Whether to create sample pools from detected patterns"
    )

    def validate_metadata_table_id(self, value):
        """Validate that the metadata table exists."""
        try:
            MetadataTable.objects.get(id=value)
        except MetadataTable.DoesNotExist:
            raise serializers.ValidationError("Invalid metadata table ID.")
        return value

    def validate_chunked_upload_id(self, value):
        """Validate that the chunked upload exists and is complete."""
        try:
            from ccv.chunked_upload import MetadataFileUpload

            upload = MetadataFileUpload.objects.get(id=value)
            if upload.status != upload.COMPLETE:
                raise serializers.ValidationError("Chunked upload is not complete.")
        except MetadataFileUpload.DoesNotExist:
            raise serializers.ValidationError("Invalid chunked upload ID.")
        return value


class MetadataCollectionSerializer(serializers.Serializer):
    """Serializer for metadata collection requests."""

    metadata_table_id = serializers.IntegerField(help_text="ID of the metadata table to collect data from")
    metadata_names = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        help_text="Specific metadata names to filter (optional)",
    )
    unique_values_only = serializers.BooleanField(
        default=False, help_text="Return only unique values for filtered metadata"
    )

    def validate_metadata_table_id(self, value):
        """Validate that the metadata table exists."""
        try:
            MetadataTable.objects.get(id=value)
        except MetadataTable.DoesNotExist:
            raise serializers.ValidationError("Invalid metadata table ID.")
        return value


# ===================================================================
# ONTOLOGY AND CONTROLLED VOCABULARY SERIALIZERS
# ===================================================================


class SpeciesSerializer(serializers.ModelSerializer):
    """Serializer for Species model."""

    class Meta:
        model = Species
        fields = ["code", "taxon", "official_name", "common_name", "synonym"]
        read_only_fields = ["code", "taxon", "official_name", "common_name", "synonym"]


class TissueSerializer(serializers.ModelSerializer):
    """Serializer for Tissue model."""

    class Meta:
        model = Tissue
        fields = ["identifier", "accession", "synonyms", "cross_references"]
        read_only_fields = ["identifier", "accession", "synonyms", "cross_references"]


class HumanDiseaseSerializer(serializers.ModelSerializer):
    """Serializer for HumanDisease model."""

    class Meta:
        model = HumanDisease
        fields = [
            "identifier",
            "acronym",
            "accession",
            "definition",
            "synonyms",
            "cross_references",
            "keywords",
        ]
        read_only_fields = [
            "identifier",
            "acronym",
            "accession",
            "definition",
            "synonyms",
            "cross_references",
            "keywords",
        ]


class SubcellularLocationSerializer(serializers.ModelSerializer):
    """Serializer for SubcellularLocation model."""

    class Meta:
        model = SubcellularLocation
        fields = [
            "accession",
            "location_identifier",
            "topology_identifier",
            "orientation_identifier",
            "definition",
            "synonyms",
            "content",
            "is_a",
            "part_of",
            "keyword",
            "gene_ontology",
            "annotation",
            "references",
            "links",
        ]
        read_only_fields = [
            "accession",
            "location_identifier",
            "topology_identifier",
            "orientation_identifier",
            "definition",
            "synonyms",
            "content",
            "is_a",
            "part_of",
            "keyword",
            "gene_ontology",
            "annotation",
            "references",
            "links",
        ]


class MSUniqueVocabulariesSerializer(serializers.ModelSerializer):
    """Serializer for MSUniqueVocabularies model."""

    class Meta:
        model = MSUniqueVocabularies
        fields = ["accession", "name", "definition", "term_type"]
        read_only_fields = ["accession", "name", "definition", "term_type"]


class UnimodSerializer(serializers.ModelSerializer):
    """Serializer for Unimod model."""

    class Meta:
        model = Unimod
        fields = ["accession", "name", "definition", "additional_data"]
        read_only_fields = ["accession", "name", "definition", "additional_data"]


class MetadataColumnTemplateSerializer(serializers.ModelSerializer):
    """Serializer for MetadataColumnTemplate model."""

    owner_username = serializers.CharField(source="owner.username", read_only=True, allow_null=True, default=None)
    lab_group_name = serializers.CharField(source="lab_group.name", read_only=True, allow_null=True, default=None)
    schema_name = serializers.CharField(source="schema.name", read_only=True, allow_null=True, default=None)
    can_edit = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()

    class Meta:
        model = MetadataColumnTemplate
        fields = [
            "id",
            "name",
            "description",
            "column_name",
            "column_type",
            "default_value",
            "default_position",
            "ontology_type",
            "custom_ontology_filters",
            "enable_typeahead",
            "not_available",
            "excel_validation",
            "custom_validation_rules",
            "api_enhancements",
            "visibility",
            "owner",
            "owner_username",
            "lab_group",
            "lab_group_name",
            "schema",
            "schema_name",
            "source_schema",
            "is_system_template",
            "is_active",
            "usage_count",
            "tags",
            "category",
            "created_at",
            "updated_at",
            "last_used_at",
            "can_edit",
            "can_delete",
            "validators",
            "input_type",
            "units",
            "possible_default_values",
            "ontology_options",
            "not_applicable",
            "base_column",
        ]
        read_only_fields = [
            "owner",
            "owner_username",
            "usage_count",
            "created_at",
            "updated_at",
            "last_used_at",
            "can_edit",
            "can_delete",
            "base_column",
        ]

    def validate_ontology_type(self, value):
        """The key of a vocabulary the requesting user can use, or empty."""
        request = self.context.get("request")
        return validate_vocabulary_key(value, request.user if request else None)

    def get_can_edit(self, obj) -> bool:
        """Check if current user can edit this template."""
        request = self.context.get("request")
        if request and request.user:
            return obj.can_edit(request.user)
        return False

    def get_can_delete(self, obj) -> bool:
        """Check if current user can delete this template."""
        request = self.context.get("request")
        if request and request.user:
            return obj.can_delete(request.user)
        return False

    def validate(self, attrs):
        """Custom validation for template data."""
        # Validate visibility and lab_group relationship
        visibility = attrs.get("visibility", self.instance.visibility if self.instance else "private")
        lab_group = attrs.get("lab_group", self.instance.lab_group if self.instance else None)

        if visibility == "lab_group" and not lab_group:
            raise serializers.ValidationError({"lab_group": "Lab group is required when visibility is 'lab_group'"})

        if visibility == "global":
            request = self.context.get("request")
            if not (request and request.user and request.user.is_staff):
                raise serializers.ValidationError({"visibility": "Only staff can create global templates"})

        return attrs

    def create(self, validated_data):
        """Create a new template with proper creator assignment."""
        request = self.context.get("request")
        if request and request.user:
            validated_data["owner"] = request.user

        # Set is_system_template for global templates created by staff
        if validated_data.get("visibility") == "global":
            validated_data["is_system_template"] = True

        return super().create(validated_data)


class MetadataColumnTemplateShareSerializer(serializers.ModelSerializer):
    """Serializer for MetadataColumnTemplateShare model."""

    template_name = serializers.CharField(source="template.name", read_only=True)
    user_username = serializers.CharField(source="user.username", read_only=True)
    shared_by_username = serializers.CharField(source="shared_by.username", read_only=True)

    class Meta:
        model = MetadataColumnTemplateShare
        fields = [
            "id",
            "template",
            "template_name",
            "user",
            "user_username",
            "shared_by",
            "shared_by_username",
            "permission_level",
            "shared_at",
            "last_accessed_at",
        ]
        read_only_fields = [
            "template_name",
            "user_username",
            "shared_by",
            "shared_by_username",
            "shared_at",
            "last_accessed_at",
        ]

    def create(self, validated_data):
        """Create a new template share with proper shared_by assignment."""
        request = self.context.get("request")
        if request and request.user:
            validated_data["shared_by"] = request.user
        return super().create(validated_data)


# ===================================================================
# COMPREHENSIVE ONTOLOGY SERIALIZERS FOR SDRF VALIDATION
# ===================================================================


class MondoDiseaseSerializer(serializers.ModelSerializer):
    """Serializer for MONDO Disease Ontology model."""

    synonyms_list = serializers.SerializerMethodField()
    parent_terms_list = serializers.SerializerMethodField()
    xrefs_list = serializers.SerializerMethodField()

    class Meta:
        model = MondoDisease
        fields = [
            "identifier",
            "name",
            "definition",
            "synonyms",
            "synonyms_list",
            "xrefs",
            "xrefs_list",
            "parent_terms",
            "parent_terms_list",
            "obsolete",
            "replacement_term",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_synonyms_list(self, obj) -> list[str]:
        """Return synonyms as a list."""
        return [s.strip() for s in obj.synonyms.split(";") if s.strip()] if obj.synonyms else []

    def get_parent_terms_list(self, obj) -> list[str]:
        """Return parent terms as a list."""
        return [s.strip() for s in obj.parent_terms.split(";") if s.strip()] if obj.parent_terms else []

    def get_xrefs_list(self, obj) -> list[str]:
        """Return cross-references as a list."""
        return [s.strip() for s in obj.xrefs.split(";") if s.strip()] if obj.xrefs else []


class UberonAnatomySerializer(serializers.ModelSerializer):
    """Serializer for UBERON Anatomy Ontology model."""

    synonyms_list = serializers.SerializerMethodField()
    parent_terms_list = serializers.SerializerMethodField()
    part_of_list = serializers.SerializerMethodField()
    xrefs_list = serializers.SerializerMethodField()

    class Meta:
        model = UberonAnatomy
        fields = [
            "identifier",
            "name",
            "definition",
            "synonyms",
            "synonyms_list",
            "xrefs",
            "xrefs_list",
            "parent_terms",
            "parent_terms_list",
            "part_of",
            "part_of_list",
            "develops_from",
            "obsolete",
            "replacement_term",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_synonyms_list(self, obj) -> list[str]:
        """Return synonyms as a list."""
        return [s.strip() for s in obj.synonyms.split(";") if s.strip()] if obj.synonyms else []

    def get_parent_terms_list(self, obj) -> list[str]:
        """Return parent terms as a list."""
        return [s.strip() for s in obj.parent_terms.split(";") if s.strip()] if obj.parent_terms else []

    def get_part_of_list(self, obj) -> list[str]:
        """Return part_of relationships as a list."""
        return [s.strip() for s in obj.part_of.split(";") if s.strip()] if obj.part_of else []

    def get_xrefs_list(self, obj) -> list[str]:
        """Return cross-references as a list."""
        return [s.strip() for s in obj.xrefs.split(";") if s.strip()] if obj.xrefs else []


class NCBITaxonomySerializer(serializers.ModelSerializer):
    """Serializer for NCBI Taxonomy model."""

    synonyms_list = serializers.SerializerMethodField()
    display_name = serializers.SerializerMethodField()

    class Meta:
        model = NCBITaxonomy
        fields = [
            "tax_id",
            "scientific_name",
            "common_name",
            "display_name",
            "synonyms",
            "synonyms_list",
            "rank",
            "parent_tax_id",
            "lineage",
            "genetic_code",
            "mitochondrial_genetic_code",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_synonyms_list(self, obj) -> list[str]:
        """Return synonyms as a list."""
        return [s.strip() for s in obj.synonyms.split(";") if s.strip()] if obj.synonyms else []

    def get_display_name(self, obj) -> str:
        """Return formatted display name."""
        if obj.common_name:
            return f"{obj.scientific_name} ({obj.common_name})"
        return obj.scientific_name


class ChEBICompoundSerializer(serializers.ModelSerializer):
    """Serializer for ChEBI Compound model."""

    synonyms_list = serializers.SerializerMethodField()
    parent_terms_list = serializers.SerializerMethodField()
    roles_list = serializers.SerializerMethodField()

    class Meta:
        model = ChEBICompound
        fields = [
            "identifier",
            "name",
            "definition",
            "synonyms",
            "synonyms_list",
            "formula",
            "mass",
            "charge",
            "inchi",
            "smiles",
            "parent_terms",
            "parent_terms_list",
            "roles",
            "roles_list",
            "obsolete",
            "replacement_term",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_synonyms_list(self, obj) -> list[str]:
        """Return synonyms as a list."""
        return [s.strip() for s in obj.synonyms.split(";") if s.strip()] if obj.synonyms else []

    def get_parent_terms_list(self, obj) -> list[str]:
        """Return parent terms as a list."""
        return [s.strip() for s in obj.parent_terms.split(";") if s.strip()] if obj.parent_terms else []

    def get_roles_list(self, obj) -> list[str]:
        """Return roles as a list."""
        return [s.strip() for s in obj.roles.split(";") if s.strip()] if obj.roles else []


class PSIMSOntologySerializer(serializers.ModelSerializer):
    """Serializer for PSI-MS Ontology model."""

    synonyms_list = serializers.SerializerMethodField()
    parent_terms_list = serializers.SerializerMethodField()

    class Meta:
        model = PSIMSOntology
        fields = [
            "identifier",
            "name",
            "definition",
            "synonyms",
            "synonyms_list",
            "parent_terms",
            "parent_terms_list",
            "category",
            "obsolete",
            "replacement_term",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_synonyms_list(self, obj) -> list[str]:
        """Return synonyms as a list."""
        return [s.strip() for s in obj.synonyms.split(";") if s.strip()] if obj.synonyms else []

    def get_parent_terms_list(self, obj) -> list[str]:
        """Return parent terms as a list."""
        return [s.strip() for s in obj.parent_terms.split(";") if s.strip()] if obj.parent_terms else []


class CellOntologySerializer(serializers.ModelSerializer):
    """Serializer for Cell Ontology model."""

    synonyms_list = serializers.SerializerMethodField()
    parent_terms_list = serializers.SerializerMethodField()
    part_of_list = serializers.SerializerMethodField()
    develops_from_list = serializers.SerializerMethodField()
    cell_type_display = serializers.SerializerMethodField()

    class Meta:
        model = CellOntology
        fields = [
            "identifier",
            "name",
            "definition",
            "synonyms",
            "synonyms_list",
            "accession",
            "cell_line",
            "cell_type_display",
            "organism",
            "tissue_origin",
            "disease_context",
            "parent_terms",
            "parent_terms_list",
            "part_of",
            "part_of_list",
            "develops_from",
            "develops_from_list",
            "source",
            "obsolete",
            "replacement_term",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_synonyms_list(self, obj) -> list[str]:
        """Return synonyms as a list."""
        return [s.strip() for s in obj.synonyms.split(";") if s.strip()] if obj.synonyms else []

    def get_parent_terms_list(self, obj) -> list[str]:
        """Return parent terms as a list."""
        return [s.strip() for s in obj.parent_terms.split(";") if s.strip()] if obj.parent_terms else []

    def get_part_of_list(self, obj) -> list[str]:
        """Return part_of relationships as a list."""
        return [s.strip() for s in obj.part_of.split(";") if s.strip()] if obj.part_of else []

    def get_develops_from_list(self, obj) -> list[str]:
        """Return develops_from relationships as a list."""
        return [s.strip() for s in obj.develops_from.split(";") if s.strip()] if obj.develops_from else []

    def get_cell_type_display(self, obj) -> str:
        """Return human-readable cell type."""
        return "Cell Line" if obj.cell_line else "Cell Type"


class BTOTermSerializer(serializers.ModelSerializer):
    """Serializer for BRENDA Tissue Ontology (BTO) terms."""

    synonyms_list = serializers.SerializerMethodField()
    parent_terms_list = serializers.SerializerMethodField()
    part_of_list = serializers.SerializerMethodField()
    xrefs_list = serializers.SerializerMethodField()

    class Meta:
        model = BTOTerm
        fields = [
            "identifier",
            "name",
            "definition",
            "synonyms",
            "synonyms_list",
            "xrefs",
            "xrefs_list",
            "parent_terms",
            "parent_terms_list",
            "part_of",
            "part_of_list",
            "obsolete",
            "replacement_term",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_synonyms_list(self, obj) -> list[str]:
        """Return synonyms as a list."""
        return [s.strip() for s in obj.synonyms.split(";") if s.strip()] if obj.synonyms else []

    def get_parent_terms_list(self, obj) -> list[str]:
        """Return parent terms as a list."""
        return [s.strip() for s in obj.parent_terms.split(";") if s.strip()] if obj.parent_terms else []

    def get_part_of_list(self, obj) -> list[str]:
        """Return part_of relationships as a list."""
        return [s.strip() for s in obj.part_of.split(";") if s.strip()] if obj.part_of else []

    def get_xrefs_list(self, obj) -> list[str]:
        """Return cross-references as a list."""
        return [s.strip() for s in obj.xrefs.split(";") if s.strip()] if obj.xrefs else []


class DiseaseOntologyTermSerializer(serializers.ModelSerializer):
    """Serializer for Disease Ontology (DOID) terms."""

    synonyms_list = serializers.SerializerMethodField()
    parent_terms_list = serializers.SerializerMethodField()
    xrefs_list = serializers.SerializerMethodField()

    class Meta:
        model = DiseaseOntologyTerm
        fields = [
            "identifier",
            "name",
            "definition",
            "synonyms",
            "synonyms_list",
            "xrefs",
            "xrefs_list",
            "parent_terms",
            "parent_terms_list",
            "obsolete",
            "replacement_term",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_synonyms_list(self, obj) -> list[str]:
        """Return synonyms as a list."""
        return [s.strip() for s in obj.synonyms.split(";") if s.strip()] if obj.synonyms else []

    def get_parent_terms_list(self, obj) -> list[str]:
        """Return parent terms as a list."""
        return [s.strip() for s in obj.parent_terms.split(";") if s.strip()] if obj.parent_terms else []

    def get_xrefs_list(self, obj) -> list[str]:
        """Return cross-references as a list."""
        return [s.strip() for s in obj.xrefs.split(";") if s.strip()] if obj.xrefs else []


# ===================================================================
# ONTOLOGY SUGGESTION SERIALIZERS FOR SDRF VALIDATION
# ===================================================================


# ===================================================================
# SITE CONFIGURATION SERIALIZERS
# ===================================================================


# ===================================================================
# SCHEMA SERIALIZERS
# ===================================================================


class SchemaSerializer(serializers.ModelSerializer):
    """Serializer for Schema model."""

    creator_username = serializers.CharField(source="creator.username", read_only=True, allow_null=True, default=None)
    file_size_kb = serializers.SerializerMethodField()
    schema_file_url = serializers.SerializerMethodField()

    class Meta:
        model = Schema
        fields = [
            "id",
            "name",
            "display_name",
            "description",
            "schema_file",
            "schema_file_url",
            "is_builtin",
            "version",
            "extends",
            "usable_alone",
            "layer",
            "requires",
            "excludes",
            "tags",
            "file_size",
            "file_size_kb",
            "file_hash",
            "usage_count",
            "creator",
            "creator_username",
            "is_active",
            "is_public",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "file_size",
            "file_hash",
            "usage_count",
            "created_at",
            "updated_at",
        ]

    def get_file_size_kb(self, obj) -> float:
        """Return file size in KB."""
        if obj.file_size:
            return round(obj.file_size / 1024, 1)
        return 0

    def get_schema_file_url(self, obj) -> str | None:
        """Return the URL for the schema file."""
        if obj.schema_file:
            request = self.context.get("request")
            if request:
                return request.build_absolute_uri(obj.schema_file.url)
            return obj.schema_file.url
        return None


class SchemaColumnSerializer(serializers.ModelSerializer):
    """Lightweight serializer for schema column info used for ontology-aware field hints."""

    class Meta:
        model = MetadataColumnTemplate
        fields = [
            "id",
            "column_name",
            "column_type",
            "name",
            "ontology_type",
            "ontology_options",
            "custom_ontology_filters",
            "enable_typeahead",
            "input_type",
            "possible_default_values",
            "units",
            "not_applicable",
            "not_available",
            "validators",
        ]


class OntologySuggestionSerializer(serializers.Serializer):
    """Serializer for ontology suggestions with correct field mappings per ontology type."""

    id = serializers.CharField()
    value = serializers.CharField()
    display_name = serializers.CharField()
    description = serializers.CharField(required=False, allow_blank=True)
    ontology_type = serializers.CharField()
    full_data = serializers.DictField(required=False)

    def to_representation(self, instance):
        """Convert raw ontology model data to standardized suggestion format."""
        if isinstance(instance, dict):
            data = instance
        else:
            data = {field.name: getattr(instance, field.name) for field in instance._meta.fields}

        ontology_type = self.context.get("ontology_type", "unknown")
        return registry.serialize(ontology_type, data)


class AsyncTaskStatusSerializer(serializers.ModelSerializer):
    """Serializer for AsyncTaskStatus model."""

    user_username = serializers.CharField(source="user.username", read_only=True)
    metadata_table_name = serializers.CharField(
        source="metadata_table.name", read_only=True, allow_null=True, default=None
    )
    task_type_display = serializers.CharField(source="get_task_type_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    duration = serializers.SerializerMethodField()
    progress_percentage = serializers.SerializerMethodField()

    class Meta:
        model = AsyncTaskStatus
        fields = [
            "id",
            "task_type",
            "task_type_display",
            "status",
            "status_display",
            "user",
            "user_username",
            "metadata_table",
            "metadata_table_name",
            "parameters",
            "result",
            "progress_current",
            "progress_total",
            "progress_percentage",
            "progress_description",
            "created_at",
            "started_at",
            "completed_at",
            "duration",
            "error_message",
            "rq_job_id",
            "queue_name",
        ]
        read_only_fields = [
            "id",
            "user_username",
            "created_at",
            "started_at",
            "completed_at",
            "duration",
            "progress_percentage",
            "task_type_display",
            "status_display",
            "metadata_table_name",
        ]

    def get_duration(self, obj) -> float | None:
        """Return task duration in seconds."""
        return obj.duration

    def get_progress_percentage(self, obj) -> float:
        """Return progress as percentage."""
        return obj.progress_percentage


class AsyncTaskListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for listing async tasks."""

    user_username = serializers.CharField(source="user.username", read_only=True)
    metadata_table_name = serializers.CharField(
        source="metadata_table.name", read_only=True, allow_null=True, default=None
    )
    task_type_display = serializers.CharField(source="get_task_type_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    duration = serializers.SerializerMethodField()
    progress_percentage = serializers.SerializerMethodField()

    class Meta:
        model = AsyncTaskStatus
        fields = [
            "id",
            "task_type",
            "task_type_display",
            "status",
            "status_display",
            "user",
            "user_username",
            "metadata_table",
            "metadata_table_name",
            "progress_percentage",
            "progress_description",
            "created_at",
            "started_at",
            "completed_at",
            "duration",
            "error_message",
        ]
        read_only_fields = [
            "id",
            "user_username",
            "task_type",
            "task_type_display",
            "status",
            "status_display",
            "metadata_table",
            "metadata_table_name",
            "progress_percentage",
            "progress_description",
            "created_at",
            "started_at",
            "completed_at",
            "duration",
            "error_message",
        ]

    def get_duration(self, obj) -> float | None:
        """Return task duration in seconds."""
        return obj.duration

    def get_progress_percentage(self, obj) -> float:
        """Return progress as percentage."""
        return obj.progress_percentage


class BulkExportSerializer(serializers.Serializer):
    """Serializer for bulk metadata export requests."""

    metadata_table_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        min_length=1,
        max_length=50,
        help_text="List of MetadataTable IDs to export (max 50 tables)",
    )
    include_pools = serializers.BooleanField(default=True, help_text="Whether to include sample pools in export")
    validate_sdrf = serializers.BooleanField(default=False, help_text="Whether to validate SDRF format")
    include_annotation_tool = serializers.BooleanField(
        default=False,
        help_text="Write the application and version into comment[sdrf annotation tool] on every row of each SDRF file",
    )
    annotation_tool = serializers.RegexField(
        regex=ANNOTATION_TOOL_PATTERN,
        required=False,
        help_text="The application and version to write, such as cupcake-ios v1.4.0; defaults to this server's Cupcake",
    )


class MetadataValidationSerializer(serializers.Serializer):
    """Serializer for metadata table validation requests."""

    metadata_table_id = serializers.IntegerField(help_text="ID of the metadata table to validate")
    validate_sdrf_format = serializers.BooleanField(
        default=True, help_text="Whether to validate SDRF format compliance"
    )
    validate_ontologies = serializers.BooleanField(default=True, help_text="Whether to validate ontology terms")
    validate_structure = serializers.BooleanField(default=True, help_text="Whether to validate table structure")
    include_pools = serializers.BooleanField(default=True, help_text="Whether to include sample pools in validation")
    async_processing = serializers.BooleanField(
        default=False, help_text="Whether to process the validation asynchronously via task queue"
    )
    schema_names = serializers.ListField(
        child=serializers.CharField(max_length=100),
        required=False,
        default=DEFAULT_SCHEMA_NAMES,
        help_text="List of schema names to validate against (e.g., ['default', 'human', 'cell_lines'])",
    )
    skip_ontology = serializers.BooleanField(
        default=False, help_text="Whether to skip ontology term validation for faster results"
    )

    def validate_metadata_table_id(self, value):
        """Validate that the metadata table exists."""
        try:
            MetadataTable.objects.get(id=value)
            return value
        except MetadataTable.DoesNotExist:
            raise serializers.ValidationError("Metadata table not found.")


class BulkExcelExportSerializer(serializers.Serializer):
    """Serializer for bulk Excel template export requests."""

    metadata_table_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        min_length=1,
        max_length=50,
        help_text="List of MetadataTable IDs to export (max 50 tables)",
    )
    metadata_column_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        help_text="Optional list of specific column IDs to export",
    )
    include_pools = serializers.BooleanField(default=True, help_text="Whether to include sample pools in export")
    lab_group_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        help_text="Optional list of lab group IDs for favourites",
    )


class TaskCreateResponseSerializer(serializers.Serializer):
    """Serializer for task creation responses."""

    task_id = serializers.UUIDField(help_text="ID of the created task")
    message = serializers.CharField(help_text="Success message")


class SampleCountValidationSerializer(serializers.Serializer):
    """Serializer for validating sample count changes."""

    new_sample_count = serializers.IntegerField(min_value=0, help_text="New sample count for the table")


class SampleCountUpdateSerializer(serializers.Serializer):
    """Serializer for updating sample count with confirmation."""

    new_sample_count = serializers.IntegerField(min_value=0, help_text="New sample count for the table")
    confirmed = serializers.BooleanField(
        default=False, help_text="User confirmation that they understand data will be removed"
    )


class RemoveSamplesSerializer(serializers.Serializer):
    """The samples to remove from a metadata table."""

    sample_indices = serializers.ListField(
        child=serializers.IntegerField(min_value=1), allow_empty=False, help_text="1-based indices of the samples"
    )


class SamplesRemovedSerializer(serializers.Serializer):
    """The sample count of a metadata table before and after samples were removed."""

    old_sample_count = serializers.IntegerField()
    new_sample_count = serializers.IntegerField()
    removed = serializers.ListField(child=serializers.IntegerField())


class ExcelLaunchCreateSerializer(serializers.Serializer):
    """Serializer for creating an Excel launch code."""

    table_id = serializers.IntegerField(required=True)
    table_name = serializers.CharField(required=False, allow_blank=True)


class ExcelLaunchCodeSerializer(serializers.Serializer):
    """Serializer for the Excel launch code response."""

    code = serializers.CharField()
    table_id = serializers.IntegerField()
    table_name = serializers.CharField()
    expires_in = serializers.IntegerField()


class ExcelLaunchClaimSerializer(serializers.Serializer):
    """Serializer for claiming an Excel launch code."""

    code = serializers.CharField(required=True)


class ExcelLaunchUserSerializer(serializers.Serializer):
    """The user a launch code was issued to."""

    id = serializers.IntegerField()
    username = serializers.CharField()
    email = serializers.EmailField(allow_blank=True)


class ExcelLaunchClaimResponseSerializer(serializers.Serializer):
    """Serializer for the claim response containing JWT tokens and table info."""

    access_token = serializers.CharField()
    refresh_token = serializers.CharField()
    table_id = serializers.IntegerField()
    table_name = serializers.CharField()
    user = ExcelLaunchUserSerializer()


class VocabularyFilterPresetSerializer(serializers.Serializer):
    """A named search filter offered as its own choice."""

    label = serializers.CharField()
    filters = serializers.DictField(child=serializers.CharField())


class VocabularySourceVersionSerializer(serializers.ModelSerializer):
    """The upstream release a vocabulary was loaded from."""

    class Meta:
        model = DataSourceVersion
        fields = ["version", "released", "source_url", "retrieved_at"]


class VocabularySerializer(serializers.ModelSerializer):
    """A vocabulary columns can use as their ontology type."""

    lab_group_name = serializers.CharField(source="lab_group.name", read_only=True, allow_null=True, default=None)
    owner_username = serializers.CharField(source="owner.username", read_only=True, allow_null=True, default=None)
    plugin_name = serializers.CharField(source="plugin.name", read_only=True, allow_null=True, default=None)
    live_search = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    filter_presets = VocabularyFilterPresetSerializer(many=True, read_only=True)
    source_version = VocabularySourceVersionSerializer(read_only=True, allow_null=True)

    class Meta:
        model = Vocabulary
        fields = [
            "id",
            "key",
            "label",
            "kind",
            "description",
            "provider",
            "storage",
            "status",
            "approved",
            "lab_group",
            "lab_group_name",
            "owner",
            "owner_username",
            "plugin",
            "plugin_name",
            "sdrf_short_name",
            "min_term_length",
            "filter_presets",
            "live_search",
            "can_manage",
            "term_count",
            "last_loaded_at",
            "last_error",
            "source_version",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_live_search(self, obj) -> bool:
        """Whether searches also ask the vocabulary's platform for terms."""
        return bool(obj.live_search_adapter)

    def get_can_manage(self, obj) -> bool:
        """Whether the requesting user can change the vocabulary and its terms."""
        request = self.context.get("request")
        return bool(request) and can_manage_vocabulary(request.user, obj)


class VocabularyCreateSerializer(serializers.Serializer):
    """A new custom vocabulary, global (staff) or for one lab group (its managers)."""

    slug = serializers.RegexField(
        r"^[a-z0-9][a-z0-9_]{1,59}$",
        required=False,
        help_text="Lower-case letters, digits and underscores; the key becomes custom.<slug>. Made from the label when omitted.",
    )
    label = serializers.CharField(max_length=255)
    kind = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    description = serializers.CharField(required=False, allow_blank=True, default="")
    lab_group = serializers.PrimaryKeyRelatedField(
        queryset=LabGroup.objects.all(), required=False, allow_null=True, default=None
    )
    sdrf_short_name = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        """Derive the key from the slug or label and refuse keys already in use."""
        slug = attrs.get("slug") or re.sub(r"[^a-z0-9]+", "_", attrs["label"].lower()).strip("_")[:60]
        if len(slug) < 2:
            raise serializers.ValidationError({"slug": "Give a slug of at least two letters or digits"})
        attrs["key"] = f"custom.{slug}"
        if Vocabulary.objects.filter(key=attrs["key"]).exists():
            raise serializers.ValidationError({"slug": f"The key {attrs['key']} is already in use"})
        return attrs


class VocabularyUpdateSerializer(serializers.ModelSerializer):
    """Changes to a custom vocabulary."""

    status = serializers.ChoiceField(
        choices=[Vocabulary.STATUS_ACTIVE, Vocabulary.STATUS_UNAVAILABLE],
        required=False,
        help_text="unavailable keeps existing columns working but hides the vocabulary from new ones",
    )

    class Meta:
        model = Vocabulary
        fields = ["label", "kind", "description", "sdrf_short_name", "status"]


class VocabularyImportSerializer(serializers.Serializer):
    """A vocabulary file to import, with the CSV or TSV columns to read."""

    file = serializers.FileField()
    format = serializers.ChoiceField(
        choices=["obo", "owl", "csv", "tsv"], required=False, help_text="Taken from the file extension when omitted"
    )
    mode = serializers.ChoiceField(
        choices=["merge", "replace"], default="merge", help_text="replace removes terms that are not in the file"
    )
    name_column = serializers.CharField(required=False, allow_blank=True, default="")
    id_column = serializers.CharField(
        required=False, allow_blank=True, default="", help_text="Names are used as ids when empty"
    )
    description_column = serializers.CharField(required=False, allow_blank=True, default="")
    synonyms_column = serializers.CharField(required=False, allow_blank=True, default="")
    synonym_separator = serializers.CharField(required=False, allow_blank=True, default=";", max_length=5)


class VocabularyPreviewRequestSerializer(serializers.Serializer):
    """A CSV or TSV file to preview."""

    file = serializers.FileField()
    format = serializers.ChoiceField(choices=["csv", "tsv"], required=False)


class VocabularyPreviewSerializer(serializers.Serializer):
    """The columns and first rows of a CSV or TSV file."""

    columns = serializers.ListField(child=serializers.CharField())
    rows = serializers.ListField(child=serializers.ListField(child=serializers.CharField()))


class VocabularyTermSerializer(serializers.ModelSerializer):
    """A term of a vocabulary kept in the vocabulary terms table."""

    vocabulary = serializers.SlugRelatedField(slug_field="key", queryset=Vocabulary.objects.all())
    synonyms = serializers.ListField(child=serializers.CharField(), required=False, default=list)

    class Meta:
        model = VocabularyTerm
        fields = [
            "id",
            "vocabulary",
            "external_id",
            "name",
            "description",
            "synonyms",
            "obsolete",
            "data",
            "fetched_at",
        ]
        read_only_fields = ["id", "fetched_at"]

    def to_representation(self, instance):
        """Synonyms as a list."""
        data = super().to_representation(instance)
        data["synonyms"] = [part for part in (instance.synonyms or "").split(";") if part]
        return data

    def to_internal_value(self, data):
        """Synonyms stored semicolon-separated."""
        values = super().to_internal_value(data)
        if "synonyms" in values:
            values["synonyms"] = ";".join(part.strip() for part in values["synonyms"] if part.strip())
        return values


class PluginVocabularySerializer(serializers.ModelSerializer):
    """A vocabulary of the calling plugin, as the plugin sees it."""

    local_key = serializers.SerializerMethodField()

    class Meta:
        model = Vocabulary
        fields = [
            "key",
            "local_key",
            "label",
            "approved",
            "status",
            "term_count",
            "last_loaded_at",
            "last_error",
        ]
        read_only_fields = fields

    def get_local_key(self, obj) -> str:
        """The key the plugin's manifest declares."""
        return obj.key.split(".", 2)[-1]


class PluginTermSerializer(serializers.Serializer):
    """One term a plugin sends."""

    id = serializers.CharField(max_length=255)
    name = serializers.CharField()
    description = serializers.CharField(required=False, allow_blank=True, default="")
    synonyms = serializers.ListField(child=serializers.CharField(allow_blank=True), required=False, default=list)
    obsolete = serializers.BooleanField(required=False, default=False)
    data = serializers.DictField(required=False, default=dict)


class PluginTermsSerializer(serializers.Serializer):
    """A batch of terms a plugin sends for one of its vocabularies."""

    terms = serializers.ListField(child=PluginTermSerializer(), min_length=1, max_length=1000)


class PluginTermsStoredSerializer(serializers.Serializer):
    """The result of storing a batch of plugin terms."""

    stored = serializers.IntegerField()
    received_at = serializers.DateTimeField(help_text="Time recorded on the stored terms")


class PluginLoadFinishSerializer(serializers.Serializer):
    """The end of a plugin's load of one of its vocabularies."""

    replace_before = serializers.DateTimeField(
        required=False, allow_null=True, default=None, help_text="Remove the terms last sent before this time"
    )
    version = serializers.CharField(required=False, allow_blank=True, default="", max_length=100)
    source = serializers.CharField(required=False, allow_blank=True, default="", max_length=500)


class PluginLoadFinishedSerializer(PluginVocabularySerializer):
    """The vocabulary after a finished load, with the number of removed terms."""

    removed = serializers.IntegerField(read_only=True)

    class Meta(PluginVocabularySerializer.Meta):
        fields = PluginVocabularySerializer.Meta.fields + ["removed"]
        read_only_fields = fields


class VocabularyApprovalSerializer(serializers.Serializer):
    """Whether users can see and use a plugin vocabulary."""

    approved = serializers.BooleanField()
