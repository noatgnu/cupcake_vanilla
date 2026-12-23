import uuid
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from rest_framework.test import APITestCase

from ccc.models import Annotation
from ccrv.models import ProtocolModel, ProtocolSection, ProtocolStep, Session, SessionAnnotation, StepAnnotation
from tests.factories import UserFactory


class RetriggerTranscriptionTests(APITestCase):
    def setUp(self):
        self.owner = UserFactory.create_user()
        self.editor = UserFactory.create_user()
        self.viewer = UserFactory.create_user()
        self.staff = User.objects.create_user("staff_retrigger", "staff@example.com", "password", is_staff=True)
        protocol = ProtocolModel.objects.create(protocol_title="Lysis", owner=self.owner)
        section = ProtocolSection.objects.create(protocol=protocol, section_description="Prep")
        step = ProtocolStep.objects.create(protocol=protocol, step_section=section, step_description="Spin")
        self.session = Session.objects.create(
            unique_id=uuid.uuid4(), name="Run", owner=self.owner, visibility="private"
        )
        self.session.protocols.add(protocol)
        self.session.editors.add(self.editor)
        self.session.viewers.add(self.viewer)
        audio = SimpleUploadedFile("note.m4a", b"fake audio", content_type="audio/mp4")
        self.annotation = Annotation.objects.create(
            annotation="", annotation_type="audio", file=audio, owner=self.owner, transcribed=False
        )
        self.step_annotation = StepAnnotation.objects.create(
            session=self.session, step=step, annotation=self.annotation
        )
        self.url = reverse("ccrv:stepannotation-retrigger-transcription", args=[self.step_annotation.id])

    def post_as(self, user):
        self.client.force_authenticate(user=user)
        return self.client.post(self.url)

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_owner_can_request_pending_transcription(self, queue):
        response = self.post_as(self.owner)
        self.assertEqual(response.status_code, 200)
        queue.assert_called_once()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_editor_can_request_pending_transcription(self, queue):
        response = self.post_as(self.editor)
        self.assertEqual(response.status_code, 200)
        queue.assert_called_once()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_viewer_cannot_request_transcription(self, queue):
        response = self.post_as(self.viewer)
        self.assertIn(response.status_code, (403, 404))
        queue.assert_not_called()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_owner_cannot_wipe_existing_transcription(self, queue):
        self.annotation.transcribed = True
        self.annotation.transcription = "WEBVTT\n\n00:00.000 --> 00:02.000\nSpin at 14000 g"
        self.annotation.save()
        response = self.post_as(self.owner)
        self.assertEqual(response.status_code, 403)
        self.annotation.refresh_from_db()
        self.assertTrue(self.annotation.transcribed)
        self.assertIn("Spin", self.annotation.transcription)
        queue.assert_not_called()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_staff_can_retrigger_existing_transcription(self, queue):
        self.annotation.transcribed = True
        self.annotation.transcription = "WEBVTT"
        self.annotation.save()
        response = self.post_as(self.staff)
        self.assertEqual(response.status_code, 200)
        self.annotation.refresh_from_db()
        self.assertFalse(self.annotation.transcribed)
        queue.assert_called_once()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_device_transcript_marks_annotation_transcribed(self, queue):
        self.client.force_authenticate(user=self.editor)
        url = reverse("ccrv:stepannotation-detail", args=[self.step_annotation.id])
        response = self.client.patch(
            url,
            {"annotation_data": {"transcription": "WEBVTT\n\n00:00.000 --> 00:01.000\nSpin", "language": "fr"}},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.annotation.refresh_from_db()
        self.assertTrue(self.annotation.transcribed)
        self.assertEqual(self.annotation.language, "fr")
        retrigger = self.post_as(self.editor)
        self.assertEqual(retrigger.status_code, 403)
        queue.assert_not_called()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_top_level_device_transcript_marks_annotation_transcribed(self, queue):
        self.client.force_authenticate(user=self.editor)
        url = reverse("ccrv:stepannotation-detail", args=[self.step_annotation.id])
        response = self.client.patch(
            url, {"transcription": "WEBVTT\n\n00:00.000 --> 00:01.000\nSpin", "language": "fr"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.annotation.refresh_from_db()
        self.assertTrue(self.annotation.transcribed)
        self.assertEqual(self.post_as(self.editor).status_code, 403)
        queue.assert_not_called()


class SessionAnnotationRetriggerTranscriptionTests(APITestCase):
    def setUp(self):
        self.owner = UserFactory.create_user()
        self.editor = UserFactory.create_user()
        self.viewer = UserFactory.create_user()
        self.staff = User.objects.create_user(
            "staff_session_retrigger", "staff2@example.com", "password", is_staff=True
        )
        self.session = Session.objects.create(
            unique_id=uuid.uuid4(), name="Run", owner=self.owner, visibility="private"
        )
        self.session.editors.add(self.editor)
        self.session.viewers.add(self.viewer)
        audio = SimpleUploadedFile("note.m4a", b"fake audio", content_type="audio/mp4")
        self.annotation = Annotation.objects.create(
            annotation="", annotation_type="audio", file=audio, owner=self.owner, transcribed=False
        )
        self.session_annotation = SessionAnnotation.objects.create(session=self.session, annotation=self.annotation)
        self.url = reverse("ccrv:sessionannotation-retrigger-transcription", args=[self.session_annotation.id])

    def post_as(self, user):
        self.client.force_authenticate(user=user)
        return self.client.post(self.url)

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_owner_can_request_pending_transcription(self, queue):
        response = self.post_as(self.owner)
        self.assertEqual(response.status_code, 200)
        queue.assert_called_once()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_editor_can_request_pending_transcription(self, queue):
        response = self.post_as(self.editor)
        self.assertEqual(response.status_code, 200)
        queue.assert_called_once()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_viewer_cannot_request_transcription(self, queue):
        response = self.post_as(self.viewer)
        self.assertIn(response.status_code, (403, 404))
        queue.assert_not_called()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_owner_cannot_wipe_existing_transcription(self, queue):
        self.annotation.transcribed = True
        self.annotation.transcription = "WEBVTT\n\n00:00.000 --> 00:02.000\nSpin at 14000 g"
        self.annotation.save()
        response = self.post_as(self.owner)
        self.assertEqual(response.status_code, 403)
        self.annotation.refresh_from_db()
        self.assertIn("Spin", self.annotation.transcription)
        queue.assert_not_called()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_staff_can_retrigger_existing_transcription(self, queue):
        self.annotation.transcribed = True
        self.annotation.transcription = "WEBVTT"
        self.annotation.save()
        response = self.post_as(self.staff)
        self.assertEqual(response.status_code, 200)
        self.annotation.refresh_from_db()
        self.assertFalse(self.annotation.transcribed)
        queue.assert_called_once()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_text_annotation_is_rejected(self, queue):
        self.annotation.annotation_type = "text"
        self.annotation.save()
        response = self.post_as(self.owner)
        self.assertEqual(response.status_code, 400)
        queue.assert_not_called()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_device_transcript_marks_annotation_transcribed(self, queue):
        self.client.force_authenticate(user=self.editor)
        url = reverse("ccrv:sessionannotation-detail", args=[self.session_annotation.id])
        response = self.client.patch(
            url,
            {"annotation_data": {"transcription": "WEBVTT\n\n00:00.000 --> 00:01.000\nSpin", "language": "fr"}},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.annotation.refresh_from_db()
        self.assertTrue(self.annotation.transcribed)
        self.assertEqual(self.annotation.language, "fr")
        retrigger = self.post_as(self.editor)
        self.assertEqual(retrigger.status_code, 403)
        queue.assert_not_called()

    @patch("ccrv.viewsets.queue_annotation_transcription")
    def test_top_level_device_transcript_marks_annotation_transcribed(self, queue):
        self.client.force_authenticate(user=self.editor)
        url = reverse("ccrv:sessionannotation-detail", args=[self.session_annotation.id])
        response = self.client.patch(
            url, {"transcription": "WEBVTT\n\n00:00.000 --> 00:01.000\nSpin", "language": "fr"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.annotation.refresh_from_db()
        self.assertTrue(self.annotation.transcribed)
        self.assertEqual(self.post_as(self.editor).status_code, 403)
        queue.assert_not_called()
