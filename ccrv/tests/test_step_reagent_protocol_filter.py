from rest_framework import status
from rest_framework.test import APITestCase

from ccm.models import Reagent
from ccrv.models import ProtocolModel, ProtocolSection, ProtocolStep, StepReagent
from tests.factories import UserFactory


class StepReagentProtocolFilterTests(APITestCase):
    def setUp(self):
        self.owner = UserFactory.create_user(username="owner")
        self.stranger = UserFactory.create_user(username="stranger")
        self.reagent = Reagent.objects.create(name="Trypsin", unit="ug")
        self.protocol = self._protocol("Rab10")
        self.other_protocol = self._protocol("Other")
        self.first = self._step_reagent(self.protocol, "Lyse")
        self.second = self._step_reagent(self.protocol, "Spin")
        self.elsewhere = self._step_reagent(self.other_protocol, "Wash")

    def _protocol(self, title):
        return ProtocolModel.objects.create(protocol_title=title, owner=self.owner, enabled=False)

    def _step_reagent(self, protocol, description):
        section = ProtocolSection.objects.create(protocol=protocol, section_description="Section")
        step = ProtocolStep.objects.create(protocol=protocol, step_section=section, step_description=description)
        return StepReagent.objects.create(step=step, reagent=self.reagent, quantity=1)

    def _ids(self, user, protocol):
        self.client.force_authenticate(user=user)
        response = self.client.get("/api/v1/step-reagents/", {"protocol": protocol.id, "limit": 100})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return sorted(item["id"] for item in response.data["results"])

    def test_one_request_returns_the_reagents_of_every_step_of_the_protocol(self):
        self.assertEqual(self._ids(self.owner, self.protocol), sorted([self.first.id, self.second.id]))

    def test_the_filter_does_not_show_reagents_of_a_protocol_the_user_cannot_see(self):
        self.assertEqual(self._ids(self.stranger, self.protocol), [])
