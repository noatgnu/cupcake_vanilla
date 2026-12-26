import os
import shutil
import tempfile
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings

from ccc.models import Annotation, AnnotationFolder
from ccm.models import Reagent
from ccrv.models import (
    Project,
    ProtocolModel,
    ProtocolSection,
    ProtocolStep,
    Session,
    SessionAnnotation,
    SessionAnnotationFolder,
    StepAnnotation,
    StepReagent,
    TranscriptionTerm,
)
from ccrv.tasks.transcribe_tasks import transcribe_audio
from ccrv.transcription_vocabulary import _apply_spoken_forms, _build_prompt, _vocabulary_for_annotation
from tests.factories import UserFactory

VTT = "WEBVTT\n\n1\n00:00:00.000 --> 00:00:04.000\nThe lark two blot used rab eight a lysate.\n"


class VocabularyTestBase(TestCase):
    def setUp(self):
        self.owner = UserFactory.create_user()
        self.other = UserFactory.create_user()
        self.protocol = ProtocolModel.objects.create(protocol_title="Rab10 prep", owner=self.owner)
        section = ProtocolSection.objects.create(protocol=self.protocol, section_description="Lysis")
        self.step = ProtocolStep.objects.create(protocol=self.protocol, step_section=section, step_description="Lyse")
        StepReagent.objects.create(step=self.step, reagent=Reagent.objects.create(name="Phos-tag"), quantity=1)
        StepReagent.objects.create(step=self.step, reagent=Reagent.objects.create(name="RAB8A"), quantity=1)
        self.session = Session.objects.create(unique_id=uuid.uuid4(), name="Batch 12", owner=self.owner)
        self.session.protocols.add(self.protocol)
        self.project = Project.objects.create(project_name="Dormancy", owner=self.owner)
        self.project.sessions.add(self.session)

        unrelated_protocol = ProtocolModel.objects.create(protocol_title="Other", owner=self.other)
        unrelated_project = Project.objects.create(project_name="Elsewhere", owner=self.other)
        TranscriptionTerm.objects.create(
            text="NotHere", scope="protocol", protocol=unrelated_protocol, owner=self.other
        )
        TranscriptionTerm.objects.create(text="NorHere", scope="project", project=unrelated_project, owner=self.other)
        TranscriptionTerm.objects.create(text="SomeoneElse", scope="global", owner=self.other)

        TranscriptionTerm.objects.create(text="HEK293", scope="global", owner=self.owner)
        TranscriptionTerm.objects.create(
            text="LRRK2", spoken_form="lark two", scope="project", project=self.project, owner=self.owner
        )
        TranscriptionTerm.objects.create(
            text="RAB8A", spoken_form="rab eight a", scope="protocol", protocol=self.protocol, owner=self.other
        )

        self.annotation = Annotation.objects.create(annotation="", annotation_type="audio", owner=self.owner)


class VocabularyForAnnotationTests(VocabularyTestBase):
    def test_step_recording_uses_protocol_then_project_then_own_terms_then_reagents(self):
        StepAnnotation.objects.create(session=self.session, step=self.step, annotation=self.annotation)

        words, spoken_forms = _vocabulary_for_annotation(self.annotation)

        self.assertEqual(words, ["RAB8A", "LRRK2", "HEK293", "Phos-tag"])
        self.assertEqual(spoken_forms, {"rab eight a": "RAB8A", "lark two": "LRRK2"})

    def test_session_note_uses_the_same_terms(self):
        SessionAnnotation.objects.create(session=self.session, annotation=self.annotation)

        words, _ = _vocabulary_for_annotation(self.annotation)

        self.assertEqual(words[:3], ["RAB8A", "LRRK2", "HEK293"])

    def test_recording_in_a_session_folder_uses_the_session_terms(self):
        folder = AnnotationFolder.objects.create(folder_name="Run notes", owner=self.owner)
        SessionAnnotationFolder.objects.create(session=self.session, folder=folder)
        self.annotation.folder = folder
        self.annotation.save()

        words, _ = _vocabulary_for_annotation(self.annotation)

        self.assertIn("LRRK2", words)

    def test_recording_outside_any_session_only_uses_the_owner_terms(self):
        words, spoken_forms = _vocabulary_for_annotation(self.annotation)

        self.assertEqual(words, ["HEK293"])
        self.assertEqual(spoken_forms, {})


class VocabularyVisibilityTests(VocabularyTestBase):
    def test_terms_the_recorder_cannot_see_are_left_out(self):
        outsider = UserFactory.create_user()
        TranscriptionTerm.objects.create(text="Outsider term", scope="global", owner=outsider)
        recording = Annotation.objects.create(annotation="", annotation_type="audio", owner=outsider)
        SessionAnnotation.objects.create(session=self.session, annotation=recording)

        words, spoken_forms = _vocabulary_for_annotation(recording)

        self.assertEqual(words, ["Outsider term"])
        self.assertEqual(spoken_forms, {})


class PromptAndSpokenFormTests(TestCase):
    def test_prompt_lists_terms_and_stops_at_the_limit(self):
        self.assertEqual(_build_prompt(["RAB8A", "LRRK2"]), "RAB8A, LRRK2.")
        self.assertEqual(_build_prompt([]), "")
        self.assertEqual(_build_prompt(["A" * 10, "B" * 10, "C" * 10], limit=25), "AAAAAAAAAA, BBBBBBBBBB.")

    def test_spoken_forms_are_replaced_in_cue_text_only(self):
        vtt = "WEBVTT\n\nNOTE lark two\n\n1\n00:00:00.000 --> 00:00:04.000\nThe Lark  Two blot, not larktwo.\n"

        result = _apply_spoken_forms(vtt, {"lark two": "LRRK2"})

        self.assertIn("NOTE lark two", result)
        self.assertIn("The LRRK2 blot, not larktwo.", result)
        self.assertIn("00:00:00.000 --> 00:00:04.000", result)

    def test_longer_spoken_forms_win(self):
        result = _apply_spoken_forms("rab eight a and rab eight", {"rab eight": "RAB8", "rab eight a": "RAB8A"})

        self.assertEqual(result, "RAB8A and RAB8")


@override_settings(WHISPERCPP_PATH="/usr/bin/whisper-cli", WHISPERCPP_THREAD_COUNT="2")
class TranscribeTaskUsesTermsTests(VocabularyTestBase):
    def setUp(self):
        super().setUp()
        self.directory = tempfile.mkdtemp()
        self.audio_path = os.path.join(self.directory, "note.m4a")
        StepAnnotation.objects.create(session=self.session, step=self.step, annotation=self.annotation)

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def run_task(self):
        commands = []

        def fake_run(cmd, **kwargs):
            commands.append(cmd)
            if "-ovtt" in cmd:
                with open(os.path.join(self.directory, "note.wav.vtt"), "w", encoding="utf-8") as vtt:
                    vtt.write(VTT)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("ccrv.tasks.transcribe_tasks.subprocess.run", side_effect=fake_run), patch(
            "ccrv.tasks.transcribe_tasks.ccrv_notification_service"
        ):
            transcribe_audio(audio_path=self.audio_path, model_path="model.bin", annotation_id=self.annotation.id)
        return commands

    def test_whisper_gets_the_terms_as_its_prompt(self):
        whisper = self.run_task()[-1]

        self.assertEqual(whisper[whisper.index("--prompt") + 1], "RAB8A, LRRK2, HEK293, Phos-tag.")

    def test_saved_transcription_uses_the_written_terms(self):
        self.run_task()

        self.annotation.refresh_from_db()
        self.assertIn("The LRRK2 blot used RAB8A lysate.", self.annotation.transcription)
        self.assertTrue(self.annotation.transcribed)

    def test_no_prompt_without_terms(self):
        TranscriptionTerm.objects.all().delete()
        StepReagent.objects.all().delete()

        whisper = self.run_task()[-1]

        self.assertNotIn("--prompt", whisper)
