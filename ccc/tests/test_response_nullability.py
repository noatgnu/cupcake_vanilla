"""Values the API returns that its OpenAPI schema must allow: annotation resource types and billable item content types."""

from django.contrib.auth.models import User
from django.test import TestCase

from drf_spectacular.generators import SchemaGenerator
from rest_framework.test import APITestCase

from ccc.models import Annotation, ResourceType
from ccsc.models import BillableItemType


class AnnotationResourceTypeTests(TestCase):
    def test_an_annotation_saved_without_a_resource_type_is_a_file(self):
        owner = User.objects.create_user("annotator", password="pw")
        annotation = Annotation.objects.create(annotation="Gel image", owner=owner)
        self.assertEqual(annotation.resource_type, ResourceType.FILE)


class BillableItemTypeContentTypeTests(APITestCase):
    def test_an_item_type_without_a_content_type_returns_nulls_the_schema_allows(self):
        BillableItemType.objects.create(name="Bench time")
        self.client.force_authenticate(User.objects.create_user("billing", password="pw", is_staff=True))
        item = next(
            row
            for row in self.client.get("/api/v1/billable-item-types/", {"limit": 10}).data["results"]
            if row["name"] == "Bench time"
        )
        self.assertIsNone(item["content_type_display"])
        self.assertIsNone(item["app_label"])
        fields = SchemaGenerator().get_schema(request=None, public=True)["components"]["schemas"]["BillableItemType"][
            "properties"
        ]
        self.assertTrue(fields["content_type_display"].get("nullable"))
        self.assertTrue(fields["app_label"].get("nullable"))
