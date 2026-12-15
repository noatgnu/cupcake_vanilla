from django.contrib.auth import get_user_model
from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccm.models import Reagent

User = get_user_model()


class MacaronResourceLookupTests(APITestCase):
    def setUp(self):
        self.john = User.objects.create_user(username="john.doe", password="testpass123")
        self.client.force_authenticate(user=self.john)

    def _post(self, name, items):
        response = self.client.post(reverse(f"ccc:{name}"), {"items": items}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data["results"]

    def test_catalog_reagents_are_public_whether_live_or_deleted(self):
        live = Reagent.objects.create(name="NaCl", unit="mM")
        gone = Reagent.objects.create(name="Tris", unit="mM")
        gone_id = gone.id
        gone.delete()
        items = [{"type": "reagent", "id": live.id}, {"type": "reagent", "id": gone_id}]

        self.assertEqual([row["id"] for row in self._post("deleted-resource-lookup", items)], [gone_id])
        statuses = {row["id"]: row["status"] for row in self._post("resource-availability", items)}
        self.assertEqual(statuses, {live.id: "available", gone_id: "deleted"})
