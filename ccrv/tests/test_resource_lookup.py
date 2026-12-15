import uuid

from django.contrib.auth import get_user_model
from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccc.models import LabGroup
from ccm.models import Reagent
from ccrv.models import ProtocolModel, ProtocolStep, Session, StepReagent

User = get_user_model()


class RedVelvetResourceLookupTests(APITestCase):
    def setUp(self):
        self.jane = User.objects.create_user(username="jane.doe", password="testpass123")
        self.john = User.objects.create_user(username="john.doe", password="testpass123")
        self.staff = User.objects.create_user(username="staff.doe", password="testpass123", is_staff=True)
        self.lookup_url = reverse("ccc:deleted-resource-lookup")
        self.availability_url = reverse("ccc:resource-availability")

    def _post(self, url, user, items):
        self.client.force_authenticate(user=user)
        response = self.client.post(url, {"items": items}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data["results"]

    def _available(self, user, items):
        return {(row["type"], row["id"]): row for row in self._post(self.availability_url, user, items)}

    def _session(self, **kwargs):
        return Session.objects.create(name="Run", owner=self.jane, unique_id=uuid.uuid4(), **kwargs)

    def _delete_session_as_jane(self):
        session = self._session()
        self.client.force_authenticate(user=self.jane)
        response = self.client.delete(reverse("ccrv:session-detail", args=[session.id]))
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        return session.id

    def test_owner_and_staff_see_who_deleted_a_session_and_others_do_not(self):
        session_id = self._delete_session_as_jane()
        items = [{"type": "session", "id": session_id}]

        for user in (self.jane, self.staff):
            rows = self._post(self.lookup_url, user, items)
            self.assertEqual([(row["id"], row["deleted_by"]) for row in rows], [(session_id, "jane.doe")])
            self.assertIsNotNone(rows[0]["deleted_at"])
        self.assertEqual(self._post(self.lookup_url, self.john, items), [])

    def test_lab_group_member_sees_deletion_of_a_group_session(self):
        group = LabGroup.objects.create(name="Lab")
        group.members.add(self.john)
        session = self._session(lab_group=group)
        session_id = session.id
        session.delete()

        rows = self._post(self.lookup_url, self.john, [{"type": "session", "id": session_id}])

        self.assertEqual([row["id"] for row in rows], [session_id])

    def test_live_and_unknown_sessions_are_not_reported_as_deleted(self):
        live = self._session()

        rows = self._post(
            self.lookup_url, self.jane, [{"type": "session", "id": live.id}, {"type": "session", "id": 999999}]
        )

        self.assertEqual(rows, [])

    def test_cascaded_step_and_step_reagent_deletions_follow_their_protocol(self):
        protocol = ProtocolModel.objects.create(protocol_title="P", owner=self.jane)
        step = ProtocolStep.objects.create(protocol=protocol, step_description="Mix")
        step_reagent = StepReagent.objects.create(
            step=step, reagent=Reagent.objects.create(name="Tris", unit="mM"), quantity=1
        )
        step_id, step_reagent_id = step.id, step_reagent.id
        protocol.delete()
        items = [{"type": "step", "id": step_id}, {"type": "step_reagent", "id": step_reagent_id}]

        jane_ids = {(row["type"], row["id"]) for row in self._post(self.lookup_url, self.jane, items)}

        self.assertEqual(jane_ids, {("step", step_id), ("step_reagent", step_reagent_id)})
        self.assertEqual(self._post(self.lookup_url, self.john, items), [])

    def test_availability_reports_live_deleted_and_unknown_sessions(self):
        live = self._session()
        gone_id = self._delete_session_as_jane()

        rows = self._available(
            self.jane,
            [{"type": "session", "id": live.id}, {"type": "session", "id": gone_id}, {"type": "session", "id": 999999}],
        )

        self.assertEqual(
            (rows[("session", live.id)]["status"], rows[("session", live.id)]["can_change"]), ("available", True)
        )
        self.assertEqual(
            (rows[("session", gone_id)]["status"], rows[("session", gone_id)]["deleted_by"]), ("deleted", "jane.doe")
        )
        self.assertEqual(rows[("session", 999999)]["status"], "unavailable")

    def test_availability_names_the_owner_of_live_and_deleted_sessions_only_to_those_who_may_see_them(self):
        live = self._session()
        gone_id = self._delete_session_as_jane()
        items = [{"type": "session", "id": live.id}, {"type": "session", "id": gone_id}]

        rows = self._available(self.jane, items)
        self.assertEqual(rows[("session", live.id)]["owner_id"], self.jane.id)
        self.assertEqual(rows[("session", gone_id)]["owner_id"], self.jane.id)

        for row in self._available(self.john, items).values():
            self.assertIsNone(row["owner_id"])

    def test_session_viewer_can_see_but_not_add_and_editor_can_add(self):
        session = self._session()
        session.viewers.add(self.john)
        items = [{"type": "session", "id": session.id}]

        row = self._available(self.john, items)[("session", session.id)]
        self.assertEqual((row["status"], row["can_change"]), ("available", False))

        session.editors.add(self.john)
        row = self._available(self.john, items)[("session", session.id)]
        self.assertEqual((row["status"], row["can_change"]), ("available", True))

    def test_unrelated_user_learns_only_that_sessions_are_unavailable(self):
        live = self._session()
        gone = self._session()
        gone_id = gone.id
        gone.delete()

        rows = self._available(self.john, [{"type": "session", "id": live.id}, {"type": "session", "id": gone_id}])

        for row in rows.values():
            self.assertEqual((row["status"], row["can_change"], row["deleted_by"]), ("unavailable", False, None))

    def test_steps_and_step_reagents_follow_protocol_editors(self):
        protocol = ProtocolModel.objects.create(protocol_title="P", owner=self.jane)
        step = ProtocolStep.objects.create(protocol=protocol, step_description="Mix")
        step_reagent = StepReagent.objects.create(
            step=step, reagent=Reagent.objects.create(name="Tris", unit="mM"), quantity=1
        )
        items = [{"type": "step", "id": step.id}, {"type": "step_reagent", "id": step_reagent.id}]

        for row in self._available(self.john, items).values():
            self.assertEqual((row["status"], row["can_change"]), ("unavailable", False))

        protocol.viewers.add(self.john)
        for row in self._available(self.john, items).values():
            self.assertEqual((row["status"], row["can_change"]), ("available", False))

        protocol.editors.add(self.john)
        for row in self._available(self.john, items).values():
            self.assertEqual((row["status"], row["can_change"]), ("available", True))
