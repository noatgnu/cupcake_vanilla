import hashlib
import shutil
import tempfile
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from rest_framework import status
from rest_framework.test import APITestCase

from ccc.device_token.model import DeviceToken
from ccc.models import Annotation, LabGroup
from ccm.models import InstrumentJob, InstrumentJobAnnotation
from tests.factories import UserFactory


class JobNotesDeviceTokenTests(APITestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()
        self.requester = UserFactory.create_user()
        self.core_staff = UserFactory.create_user()
        self.outsider = UserFactory.create_user()
        self.job = InstrumentJob.objects.create(
            user=self.requester, job_name="LRRK2 pulldown", job_type="lcms", status="submitted"
        )
        self.job.staff.add(self.core_staff)

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def use_device(self, user, permission=DeviceToken.PERMISSION_WRITE):
        token = DeviceToken.objects.create(label=f"phone-{user.username}", permission=permission, user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f"DeviceToken {token.token}")

    def add_text_note(self, text="Column swapped before the run"):
        return self.client.post(
            "/api/v1/instrument-job-annotations/",
            {"instrument_job": self.job.id, "annotation_data": {"annotation": text, "annotation_type": "text"}},
            format="json",
        )

    def upload_recording(self, auto_transcribe="false"):
        data = b"fake m4a bytes"
        return self.client.post(
            "/api/v1/upload/instrument-job-annotation-chunks/",
            {
                "instrument_job_id": str(self.job.id),
                "annotation_type": "audio",
                "auto_transcribe": auto_transcribe,
                "sha256": hashlib.sha256(data).hexdigest(),
                "filename": "memo.m4a",
                "file": SimpleUploadedFile("memo.m4a", data, content_type="audio/mp4"),
            },
            format="multipart",
        )

    def test_requester_adds_and_lists_a_text_note_with_a_device_token(self):
        self.use_device(self.requester)

        created = self.add_text_note()
        listed = self.client.get(f"/api/v1/instrument-job-annotations/?instrument_job={self.job.id}")

        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        self.assertEqual(created.data["role"], "user")
        self.assertEqual([row["annotation_text"] for row in listed.data["results"]], ["Column swapped before the run"])
        self.assertTrue(listed.data["results"][0]["can_edit"])
        self.assertEqual(listed.data["results"][0]["annotation_user"], self.requester.username)

    def test_assigned_staff_note_is_marked_as_staff(self):
        self.use_device(self.core_staff)

        created = self.add_text_note("Recalibrated before injection")

        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        self.assertEqual(created.data["role"], "staff")

    def test_staff_uploads_a_recording_in_one_request(self):
        self.use_device(self.core_staff)

        response = self.upload_recording()

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        link = InstrumentJobAnnotation.objects.get(id=response.data["instrument_job_annotation_id"])
        self.assertEqual(link.role, "staff")
        self.assertEqual(link.annotation.annotation_type, "audio")
        self.assertTrue(link.annotation.file)

    def test_upload_with_auto_transcribe_off_does_not_queue_transcription(self):
        self.use_device(self.requester)

        with patch("ccm.annotation_chunked_upload.queue_annotation_transcription") as queue:
            self.upload_recording(auto_transcribe="false")

        queue.assert_called_once()
        self.assertFalse(queue.call_args.args[1])

    def test_author_scratches_edits_the_transcript_and_deletes(self):
        self.use_device(self.requester)
        note_id = self.add_text_note().data["id"]

        scratched = self.client.patch(
            f"/api/v1/instrument-job-annotations/{note_id}/", {"scratched": True}, format="json"
        )
        transcribed = self.client.patch(
            f"/api/v1/instrument-job-annotations/{note_id}/",
            {"annotation_data": {"transcription": "WEBVTT\n\n00:00.000 --> 00:01.000\nHello", "language": "en"}},
            format="json",
        )
        deleted = self.client.delete(f"/api/v1/instrument-job-annotations/{note_id}/")

        self.assertEqual(scratched.status_code, status.HTTP_200_OK)
        self.assertTrue(scratched.data["scratched"])
        self.assertEqual(transcribed.status_code, status.HTTP_200_OK)
        self.assertIn("Hello", transcribed.data["transcription"])
        self.assertEqual(deleted.status_code, status.HTTP_204_NO_CONTENT)

    def test_other_people_cannot_change_someone_elses_note(self):
        self.use_device(self.requester)
        note_id = self.add_text_note().data["id"]
        self.use_device(self.core_staff)

        scratched = self.client.patch(
            f"/api/v1/instrument-job-annotations/{note_id}/", {"scratched": True}, format="json"
        )
        deleted = self.client.delete(f"/api/v1/instrument-job-annotations/{note_id}/")

        self.assertEqual(scratched.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(deleted.status_code, status.HTTP_403_FORBIDDEN)

    def test_outsider_cannot_add_or_see_notes(self):
        self.use_device(self.requester)
        self.add_text_note()
        self.use_device(self.outsider)

        created = self.add_text_note()
        uploaded = self.upload_recording()
        listed = self.client.get(f"/api/v1/instrument-job-annotations/?instrument_job={self.job.id}")

        self.assertEqual(created.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(uploaded.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(listed.data["results"], [])

    def test_lab_group_member_can_add_when_no_staff_is_assigned(self):
        lab = LabGroup.objects.create(name="Proteomics core", creator=self.requester)
        lab.members.add(self.outsider)
        self.job.staff.clear()
        self.job.lab_group = lab
        self.job.save()
        self.use_device(self.outsider)

        created = self.add_text_note()

        self.assertEqual(created.status_code, status.HTTP_201_CREATED)

    def test_read_only_device_token_cannot_add_notes(self):
        self.use_device(self.requester, permission=DeviceToken.PERMISSION_READ)

        created = self.add_text_note()

        self.assertEqual(created.status_code, status.HTTP_403_FORBIDDEN)

    def test_author_can_request_a_first_transcription_but_not_redo_one(self):
        self.use_device(self.requester)
        note_id = self.upload_recording().data["instrument_job_annotation_id"]

        with patch("ccm.viewsets.queue_annotation_transcription") as queue:
            first = self.client.post(f"/api/v1/instrument-job-annotations/{note_id}/retrigger_transcription/")
        Annotation.objects.filter(instrument_job_attachments__id=note_id).update(transcribed=True)
        again = self.client.post(f"/api/v1/instrument-job-annotations/{note_id}/retrigger_transcription/")

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        queue.assert_called_once()
        self.assertEqual(again.status_code, status.HTTP_403_FORBIDDEN)

    def test_others_cannot_request_transcription_of_someone_elses_recording(self):
        self.use_device(self.requester)
        note_id = self.upload_recording().data["instrument_job_annotation_id"]
        self.use_device(self.core_staff)

        response = self.client.post(f"/api/v1/instrument-job-annotations/{note_id}/retrigger_transcription/")

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
