import uuid

from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccc.models import DeletionLog, LabGroup
from ccrv.models import Project, ProtocolModel, Session, TranscriptionTerm
from tests.factories import UserFactory


class TranscriptionTermTestCase(APITestCase):
    def setUp(self):
        self.jane = UserFactory.create_user(username="jane.doe")
        self.john = UserFactory.create_user(username="john.doe")
        self.member = UserFactory.create_user(username="member")
        self.session_viewer = UserFactory.create_user(username="session_viewer")
        self.stranger = UserFactory.create_user(username="stranger")
        lab_group = LabGroup.objects.create(name="Lab", creator=self.jane)
        lab_group.members.add(self.member)

        self.protocol = ProtocolModel.objects.create(protocol_title="Rab10 purification", owner=self.jane)
        self.protocol.editors.add(self.john)
        self.protocol.viewers.add(self.member)
        self.project = Project.objects.create(project_name="LRRK2", owner=self.jane, lab_group=lab_group)
        session = Session.objects.create(unique_id=uuid.uuid4(), name="Run 1", owner=self.jane)
        session.viewers.add(self.session_viewer)
        self.project.sessions.add(session)

        self.list_url = reverse("ccrv:transcriptionterm-list")

    def detail_url(self, term):
        return reverse("ccrv:transcriptionterm-detail", kwargs={"pk": term.pk})

    def visible_texts(self, user):
        self.client.force_authenticate(user)
        response = self.client.get(self.list_url, {"limit": 100})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.data["results"] if isinstance(response.data, dict) else response.data
        return sorted(item["text"] for item in results)

    def test_global_terms_are_private_to_their_owner(self):
        self.client.force_authenticate(self.jane)
        response = self.client.post(self.list_url, {"text": " RAB8A ", "spoken_form": "rab eight a", "scope": "global"})
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["text"], "RAB8A")
        self.assertTrue(response.data["can_edit"])
        term = TranscriptionTerm.objects.get(pk=response.data["id"])

        self.assertEqual(self.visible_texts(self.jane), ["RAB8A"])
        self.assertEqual(self.visible_texts(self.john), [])
        self.client.force_authenticate(self.john)
        self.assertEqual(self.client.patch(self.detail_url(term), {"text": "x"}).status_code, status.HTTP_404_NOT_FOUND)

    def test_project_terms_follow_project_access(self):
        self.client.force_authenticate(self.jane)
        response = self.client.post(self.list_url, {"text": "LRRK2", "scope": "project", "project": self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        self.assertEqual(self.visible_texts(self.member), ["LRRK2"])
        self.assertEqual(self.visible_texts(self.session_viewer), ["LRRK2"])
        self.assertEqual(self.visible_texts(self.stranger), [])

        self.client.force_authenticate(self.stranger)
        response = self.client.post(self.list_url, {"text": "RAB32", "scope": "project", "project": self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_protocol_terms_are_editable_by_protocol_editors_only(self):
        self.client.force_authenticate(self.john)
        response = self.client.post(
            self.list_url, {"text": "Superdex 75", "scope": "protocol", "protocol": self.protocol.pk}
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        term = TranscriptionTerm.objects.get(pk=response.data["id"])

        self.assertEqual(self.visible_texts(self.member), ["Superdex 75"])
        self.client.force_authenticate(self.member)
        response = self.client.get(self.list_url, {"protocol": self.protocol.pk})
        results = response.data["results"] if isinstance(response.data, dict) else response.data
        self.assertFalse(results[0]["can_edit"])
        self.assertEqual(self.client.patch(self.detail_url(term), {"text": "x"}).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.delete(self.detail_url(term)).status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.jane)
        self.assertEqual(self.client.delete(self.detail_url(term)).status_code, status.HTTP_204_NO_CONTENT)
        self.assertTrue(DeletionLog.objects.filter(object_id=term.pk, deleted_by=self.jane).exists())

    def test_scope_and_parent_must_match_and_cannot_change(self):
        self.client.force_authenticate(self.jane)
        bad = [
            {"text": "A", "scope": "global", "project": self.project.pk},
            {"text": "A", "scope": "project"},
            {"text": "A", "scope": "protocol", "protocol": self.protocol.pk, "project": self.project.pk},
            {"text": "   ", "scope": "global"},
        ]
        for payload in bad:
            self.assertEqual(self.client.post(self.list_url, payload).status_code, status.HTTP_400_BAD_REQUEST, payload)

        term = TranscriptionTerm.objects.create(text="RAB32", scope="global", owner=self.jane)
        response = self.client.patch(self.detail_url(term), {"scope": "project", "project": self.project.pk})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        response = self.client.patch(self.detail_url(term), {"spoken_form": "rab thirty two"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["spoken_form"], "rab thirty two")

    def test_list_filters_by_scope(self):
        TranscriptionTerm.objects.create(text="Mine", scope="global", owner=self.jane)
        TranscriptionTerm.objects.create(text="Proj", scope="project", project=self.project, owner=self.jane)
        TranscriptionTerm.objects.create(text="Prot", scope="protocol", protocol=self.protocol, owner=self.jane)
        self.client.force_authenticate(self.jane)
        for scope, expected in (("global", "Mine"), ("project", "Proj"), ("protocol", "Prot")):
            response = self.client.get(self.list_url, {"scope": scope})
            results = response.data["results"] if isinstance(response.data, dict) else response.data
            self.assertEqual([item["text"] for item in results], [expected])
