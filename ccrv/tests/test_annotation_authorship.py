"""Tests that session and step annotation responses name who wrote each note."""

import uuid

from rest_framework.test import APITestCase

from ccc.models import Annotation
from ccrv.models import ProtocolModel, ProtocolSection, ProtocolStep, Session, SessionAnnotation, StepAnnotation
from tests.factories import UserFactory


class AnnotationAuthorshipTestCase(APITestCase):
    """A collaborator sees the author of every note in a shared session."""

    def setUp(self):
        """Create a shared session with one note from each collaborator."""
        self.jane = UserFactory.create_user(username="jane.doe")
        self.john = UserFactory.create_user(username="john.doe")
        protocol = ProtocolModel.objects.create(protocol_title="Lysis", owner=self.jane)
        section = ProtocolSection.objects.create(protocol=protocol, section_description="Prep", order=0)
        self.step = ProtocolStep.objects.create(
            protocol=protocol, step_section=section, step_description="Spin", order=0
        )
        self.session = Session.objects.create(unique_id=uuid.uuid4(), name="Run 1", owner=self.jane)
        self.session.protocols.add(protocol)
        self.session.editors.add(self.john)
        self.jane_note = StepAnnotation.objects.create(
            session=self.session,
            step=self.step,
            annotation=Annotation.objects.create(annotation="Spun", annotation_type="text", owner=self.jane),
        )
        self.john_note = SessionAnnotation.objects.create(
            session=self.session,
            annotation=Annotation.objects.create(annotation="Done", annotation_type="text", owner=self.john),
        )

    def test_step_and_session_notes_name_their_authors(self):
        """Each note carries its author's id and username, whoever is asking."""
        self.client.force_authenticate(user=self.john)

        step_notes = self.client.get(f"/api/v1/step-annotations/?session={self.session.id}").json()["results"]
        self.assertEqual(
            [(note["id"], note["annotation_owner"], note["annotation_owner_username"]) for note in step_notes],
            [(self.jane_note.id, self.jane.id, "jane.doe")],
        )

        session_notes = self.client.get(f"/api/v1/session-annotations/?session={self.session.id}").json()["results"]
        self.assertEqual(
            [(note["id"], note["annotation_owner"], note["annotation_owner_username"]) for note in session_notes],
            [(self.john_note.id, self.john.id, "john.doe")],
        )

    def test_a_note_without_an_owner_reports_no_author(self):
        """An annotation with no owner returns null instead of failing."""
        Annotation.objects.filter(pk=self.jane_note.annotation_id).update(owner=None)
        self.client.force_authenticate(user=self.jane)

        note = self.client.get(f"/api/v1/step-annotations/{self.jane_note.id}/").json()

        self.assertIsNone(note["annotation_owner"])
        self.assertIsNone(note["annotation_owner_username"])
