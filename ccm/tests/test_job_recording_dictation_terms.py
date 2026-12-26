import os
import shutil
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings

from ccc.models import Annotation
from ccm.models import InstrumentJob, InstrumentJobAnnotation
from ccm.tasks.transcribe_tasks import transcribe_audio
from ccrv.models import Project, TranscriptionTerm
from ccrv.transcription_vocabulary import _vocabulary_for_annotation
from tests.factories import UserFactory

VTT = "WEBVTT\n\n1\n00:00:00.000 --> 00:00:03.000\nRan the lark two digest on the orbi.\n"


class JobRecordingTermsTestBase(TestCase):
    def setUp(self):
        self.requester = UserFactory.create_user()
        self.core_staff = UserFactory.create_user()
        self.project = Project.objects.create(project_name="Kinase screen", owner=self.requester)
        self.job = InstrumentJob.objects.create(
            user=self.requester, job_name="LRRK2 pulldown", job_type="lcms", status="submitted", project=self.project
        )
        self.job.staff.add(self.core_staff)
        TranscriptionTerm.objects.create(
            text="LRRK2", spoken_form="lark two", scope="project", project=self.project, owner=self.requester
        )
        TranscriptionTerm.objects.create(text="pRab10", scope="global", owner=self.requester)
        TranscriptionTerm.objects.create(
            text="Orbitrap Ascend", spoken_form="the orbi", scope="global", owner=self.core_staff
        )

    def recording_by(self, user):
        annotation = Annotation.objects.create(annotation="", annotation_type="audio", owner=user)
        InstrumentJobAnnotation.objects.create(instrument_job=self.job, annotation=annotation)
        return annotation


class JobRecordingVocabularyTests(JobRecordingTermsTestBase):
    def test_requester_gets_the_project_terms_then_their_own(self):
        words, spoken_forms = _vocabulary_for_annotation(self.recording_by(self.requester))

        self.assertEqual(words, ["LRRK2", "pRab10"])
        self.assertEqual(spoken_forms, {"lark two": "LRRK2"})

    def test_core_staff_who_cannot_see_the_project_only_get_their_own_terms(self):
        words, spoken_forms = _vocabulary_for_annotation(self.recording_by(self.core_staff))

        self.assertEqual(words, ["Orbitrap Ascend"])
        self.assertEqual(spoken_forms, {"the orbi": "Orbitrap Ascend"})

    def test_job_without_a_project_only_uses_the_recorder_terms(self):
        self.job.project = None
        self.job.save()

        words, _ = _vocabulary_for_annotation(self.recording_by(self.requester))

        self.assertEqual(words, ["pRab10"])


@override_settings(WHISPERCPP_PATH="/usr/bin/whisper-cli", WHISPERCPP_THREAD_COUNT="2")
class JobTranscribeTaskTests(JobRecordingTermsTestBase):
    def setUp(self):
        super().setUp()
        self.directory = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def transcribe(self, annotation):
        commands = []

        def fake_run(cmd, **kwargs):
            commands.append(cmd)
            if "-ovtt" in cmd:
                with open(os.path.join(self.directory, "memo.wav.vtt"), "w", encoding="utf-8") as vtt:
                    vtt.write(VTT)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("ccm.tasks.transcribe_tasks.subprocess.run", side_effect=fake_run), patch(
            "ccm.tasks.transcribe_tasks.ccm_notification_service"
        ):
            transcribe_audio(
                audio_path=os.path.join(self.directory, "memo.m4a"), model_path="model.bin", annotation_id=annotation.id
            )
        return commands[-1]

    def test_core_staff_recording_uses_only_their_terms(self):
        annotation = self.recording_by(self.core_staff)

        whisper = self.transcribe(annotation)

        self.assertEqual(whisper[whisper.index("--prompt") + 1], "Orbitrap Ascend.")
        annotation.refresh_from_db()
        self.assertIn("Ran the lark two digest on Orbitrap Ascend.", annotation.transcription)

    def test_requester_recording_uses_the_project_terms(self):
        annotation = self.recording_by(self.requester)

        whisper = self.transcribe(annotation)

        self.assertEqual(whisper[whisper.index("--prompt") + 1], "LRRK2, pRab10.")
        annotation.refresh_from_db()
        self.assertIn("Ran the LRRK2 digest", annotation.transcription)
