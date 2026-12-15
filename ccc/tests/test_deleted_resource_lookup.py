from django.contrib.auth import get_user_model
from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccc.models import Annotation
from ccc.resource_types import ResourceTypeRegistry

User = get_user_model()


class ResourceTypeRegistryTests(APITestCase):
    def test_registering_a_name_for_another_model_is_refused(self):
        registry = ResourceTypeRegistry()
        registry.register("thing", "ccc.Annotation", min)
        registry.register("thing", "ccc.Annotation", min)

        with self.assertRaises(ValueError):
            registry.register("thing", "ccc.LabGroup", min)
        self.assertEqual(registry.names(), ["thing"])


class CoreResourceLookupTests(APITestCase):
    def setUp(self):
        self.jane = User.objects.create_user(username="jane.doe", password="testpass123")
        self.john = User.objects.create_user(username="john.doe", password="testpass123")
        self.staff = User.objects.create_user(username="staff.doe", password="testpass123", is_staff=True)
        self.lookup_url = reverse("ccc:deleted-resource-lookup")
        self.availability_url = reverse("ccc:resource-availability")

    def _post(self, url, user, items):
        self.client.force_authenticate(user=user)
        return self.client.post(url, {"items": items}, format="json")

    def _deleted_annotation_id(self):
        annotation = Annotation.objects.create(annotation="Note", annotation_type="text", owner=self.jane)
        annotation_id = annotation.id
        annotation.delete()
        return annotation_id

    def test_owner_and_staff_see_a_deleted_annotation_and_others_do_not(self):
        annotation_id = self._deleted_annotation_id()
        items = [{"type": "annotation", "id": annotation_id}]

        for user in (self.jane, self.staff):
            rows = self._post(self.lookup_url, user, items).data["results"]
            self.assertEqual([(row["type"], row["id"]) for row in rows], [("annotation", annotation_id)])
        self.assertEqual(self._post(self.lookup_url, self.john, items).data["results"], [])

    def test_availability_reports_live_deleted_and_hidden_annotations(self):
        live = Annotation.objects.create(annotation="Live", annotation_type="text", owner=self.jane)
        gone_id = self._deleted_annotation_id()
        items = [{"type": "annotation", "id": live.id}, {"type": "annotation", "id": gone_id}]

        owner_rows = {row["id"]: row for row in self._post(self.availability_url, self.jane, items).data["results"]}
        other_rows = {row["id"]: row for row in self._post(self.availability_url, self.john, items).data["results"]}

        self.assertEqual((owner_rows[live.id]["status"], owner_rows[live.id]["can_change"]), ("available", True))
        self.assertEqual(owner_rows[gone_id]["status"], "deleted")
        self.assertIsNotNone(owner_rows[gone_id]["deleted_at"])
        for row in other_rows.values():
            self.assertEqual((row["status"], row["can_change"], row["deleted_by"]), ("unavailable", False, None))

    def test_rejects_unregistered_types_and_oversized_batches(self):
        for url in (self.lookup_url, self.availability_url):
            self.assertEqual(
                self._post(url, self.jane, [{"type": "user", "id": 1}]).status_code, status.HTTP_400_BAD_REQUEST
            )
            too_many = [{"type": "annotation", "id": i} for i in range(1, 202)]
            self.assertEqual(self._post(url, self.jane, too_many).status_code, status.HTTP_400_BAD_REQUEST)

    def test_requires_authentication(self):
        for url in (self.lookup_url, self.availability_url):
            response = self.client.post(url, {"items": [{"type": "annotation", "id": 1}]}, format="json")
            self.assertIn(response.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))
