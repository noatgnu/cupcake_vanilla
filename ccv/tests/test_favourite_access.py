"""Who may see and change favourites: personal for their owner, lab group for its people, global for staff."""

from django.contrib.auth.models import User

from rest_framework.test import APITestCase

from ccc.models import LabGroup
from ccm.models import InstrumentJob
from ccv.models import FavouriteMetadataOption


class FavouriteAccessTests(APITestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada", password="pw")
        self.grace = User.objects.create_user("grace", password="pw")
        self.staff = User.objects.create_user("staff", password="pw", is_staff=True)
        self.core = LabGroup.objects.create(name="Proteomics core", creator=self.grace)
        self.core.members.add(self.grace)
        self.mine = FavouriteMetadataOption.objects.create(
            name="organism", value="homo sapiens", display_value="human", user=self.ada
        )
        self.hers = FavouriteMetadataOption.objects.create(
            name="organism", value="danio rerio", display_value="zebrafish", user=self.grace
        )
        self.groups = FavouriteMetadataOption.objects.create(
            name="organism", value="mus musculus", display_value="mouse", lab_group=self.core
        )
        self.sites = FavouriteMetadataOption.objects.create(
            name="organism", value="rattus norvegicus", display_value="rat", is_global=True
        )

    def visible_to(self, user):
        self.client.force_authenticate(user)
        return {
            item["display_value"]
            for item in self.client.get("/api/v1/favourite-options/", {"limit": 10}).data["results"]
        }

    def create_as(self, creator, **scope):
        self.client.force_authenticate(creator)
        return self.client.post(
            "/api/v1/favourite-options/",
            {
                "name": "organism",
                "type": "characteristics[organism]",
                "value": "gallus gallus",
                "display_value": "chicken",
                **scope,
            },
            format="json",
        )

    def test_people_see_their_own_their_groups_and_the_sites_favourites(self):
        self.assertEqual(self.visible_to(self.ada), {"human", "rat"})
        self.assertEqual(self.visible_to(self.grace), {"zebrafish", "mouse", "rat"})
        self.assertEqual(self.visible_to(self.staff), {"mouse", "rat"})

    def test_a_job_submitter_sees_the_favourites_of_the_group_processing_their_job(self):
        InstrumentJob.objects.create(user=self.ada, job_name="HEp-3 dormancy", lab_group=self.core)
        self.assertEqual(self.visible_to(self.ada), {"human", "mouse", "rat"})

    def test_only_staff_make_global_favourites(self):
        self.assertEqual(self.create_as(self.ada, is_global=True).status_code, 403)
        self.assertEqual(self.create_as(self.staff, is_global=True).status_code, 201)

    def test_only_people_part_of_a_group_make_its_favourites(self):
        self.assertEqual(self.create_as(self.ada, lab_group=self.core.id).status_code, 403)
        self.assertEqual(self.create_as(self.grace, lab_group=self.core.id).status_code, 201)

    def test_a_personal_favourite_belongs_to_whoever_makes_it(self):
        response = self.create_as(self.ada, user=self.grace.id)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(FavouriteMetadataOption.objects.get(id=response.data["id"]).user, self.ada)

    def test_others_cannot_change_or_delete_a_groups_or_the_sites_favourites(self):
        InstrumentJob.objects.create(user=self.ada, job_name="HEp-3 dormancy", lab_group=self.core)
        self.client.force_authenticate(self.ada)
        self.assertEqual(
            self.client.patch(
                f"/api/v1/favourite-options/{self.groups.id}/", {"value": "x"}, format="json"
            ).status_code,
            403,
        )
        self.assertEqual(self.client.delete(f"/api/v1/favourite-options/{self.sites.id}/").status_code, 403)
        self.assertIn(self.client.delete(f"/api/v1/favourite-options/{self.hers.id}/").status_code, (403, 404))

    def test_staff_cannot_see_or_change_someone_elses_personal_favourite(self):
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.get(f"/api/v1/favourite-options/{self.mine.id}/").status_code, 404)
        response = self.client.patch(
            f"/api/v1/favourite-options/{self.mine.id}/", {"display_value": "Homo sapiens"}, format="json"
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.delete(f"/api/v1/favourite-options/{self.mine.id}/").status_code, 404)
        self.mine.refresh_from_db()
        self.assertEqual((self.mine.user, self.mine.display_value), (self.ada, "human"))
