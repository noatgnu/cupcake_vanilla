from uuid import uuid4

from django.contrib.auth.models import User

from rest_framework.test import APITestCase

from ccc.models import Annotation
from ccm.models import InstrumentJob
from ccrv.models import Project, Session, SessionAnnotation
from ccv.models import MetadataColumn, MetadataTable


class ProjectColumnValuesTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user("requester")
        self.other = User.objects.create_user("other")
        self.project = Project.objects.create(owner=self.user, project_name="Current project")
        self.other_project = Project.objects.create(owner=self.user, project_name="Other project")
        self.client.force_authenticate(self.user)

    def table(self, owner, value):
        table = MetadataTable.objects.create(owner=owner, name="Samples", sample_count=1)
        MetadataColumn.objects.create(metadata_table=table, name="organism", value=value)
        return table

    def annotation(self, project, owner, value, *, scratched=False, hidden=False, staff_only=False):
        session = Session.objects.create(owner=owner, name=value, unique_id=uuid4())
        project.sessions.add(session)
        annotation = Annotation.objects.create(
            owner=owner, annotation=value, annotation_type="text", scratched=scratched
        )
        table = self.table(owner, value)
        MetadataColumn.objects.filter(metadata_table=table).update(hidden=hidden, staff_only=staff_only)
        SessionAnnotation.objects.create(session=session, annotation=annotation, metadata_table=table)
        return session

    def test_project_history_only_includes_visible_sources(self):
        job = InstrumentJob.objects.create(
            user=self.user, project=self.project, metadata_table=self.table(self.user, "Previous job")
        )
        InstrumentJob.objects.create(
            user=self.other, project=self.project, metadata_table=self.table(self.other, "Private job")
        )
        self.annotation(self.project, self.user, "Homo sapiens")
        self.annotation(self.project, self.user, "Homo sapiens")
        shared = self.annotation(self.project, self.other, "Shared session")
        shared.viewers.add(self.user)
        self.annotation(self.project, self.other, "Private session")
        self.annotation(self.other_project, self.user, "Other project")

        response = self.client.get(
            "/api/v1/instrument-jobs/project_column_values/",
            {"project_id": self.project.pk, "column_name": "ORGANISM"},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertCountEqual(response.data["session_annotation_values"], ["Homo sapiens", "Shared session"])
        self.assertCountEqual(response.data["values"], ["Homo sapiens", "Shared session", "Previous job"])

        job_response = self.client.get(
            "/api/v1/instrument-jobs/project_column_values/",
            {"job_id": job.pk, "column_name": "organism"},
        )
        self.assertEqual(job_response.status_code, 200, job_response.data)
        self.assertEqual(job_response.data, response.data)

    def test_hidden_and_scratched_values_are_excluded_but_staff_only_values_are_readable(self):
        job = InstrumentJob.objects.create(user=self.user, project=self.project)
        self.annotation(self.project, self.user, "Hidden", hidden=True)
        self.annotation(self.project, self.user, "Scratched", scratched=True)
        self.annotation(self.project, self.user, "Staff only", staff_only=True)
        response = self.client.get(
            "/api/v1/instrument-jobs/project_column_values/", {"job_id": job.pk, "column_name": "organism"}
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["values"], ["Staff only"])

    def test_requires_exactly_one_lookup_id(self):
        url = "/api/v1/instrument-jobs/project_column_values/"
        for params in ({}, {"job_id": 1, "project_id": self.project.pk}, {"job_id": "bad"}):
            with self.subTest(params=params):
                response = self.client.get(url, {"column_name": "organism", **params})
                self.assertEqual(response.status_code, 400)

    def test_unassigned_job_has_no_history_and_invisible_job_is_forbidden(self):
        url = "/api/v1/instrument-jobs/project_column_values/"
        own = InstrumentJob.objects.create(user=self.user)
        private = InstrumentJob.objects.create(user=self.other, project=self.project)
        response = self.client.get(url, {"column_name": "organism", "job_id": own.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"values": [], "session_annotation_values": []})
        response = self.client.get(url, {"column_name": "organism", "job_id": private.pk})
        self.assertEqual(response.status_code, 403)
