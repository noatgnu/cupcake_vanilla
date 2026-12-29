from django.urls import reverse

from rest_framework.test import APITestCase

from ccc.models import LabGroup, LabGroupPermission
from tests.factories import UserFactory


class LabGroupPermissionVisibilityTests(APITestCase):
    def setUp(self):
        self.creator = UserFactory.create_user(username="creator")
        self.manager = UserFactory.create_user(username="manager")
        self.member = UserFactory.create_user(username="member")
        self.outsider = UserFactory.create_user(username="outsider")
        self.lab_group = LabGroup.objects.create(name="Lab", creator=self.creator)
        self.lab_group.members.add(self.manager, self.member)
        LabGroupPermission.objects.create(user=self.manager, lab_group=self.lab_group, can_view=True, can_manage=True)
        self.member_permission = LabGroupPermission.objects.create(
            user=self.member, lab_group=self.lab_group, can_view=True
        )
        self.list_url = reverse("ccc:labgrouppermission-list")

    def usernames(self, user):
        self.client.force_authenticate(user=user)
        response = self.client.get(self.list_url, {"lab_group": self.lab_group.pk})
        self.assertEqual(response.status_code, 200)
        return sorted(item["user_username"] for item in response.data["results"])

    def test_a_manager_who_did_not_create_the_group_sees_its_permissions(self):
        self.assertEqual(self.usernames(self.manager), ["creator", "manager", "member"])

    def test_the_creator_still_sees_its_permissions(self):
        self.assertEqual(self.usernames(self.creator), ["creator", "manager", "member"])

    def test_members_without_manage_and_outsiders_see_none(self):
        self.assertEqual(self.usernames(self.member), [])
        self.assertEqual(self.usernames(self.outsider), [])

    def test_a_manager_can_update_an_existing_permission_found_by_lookup(self):
        self.client.force_authenticate(user=self.manager)
        lookup = self.client.get(self.list_url, {"lab_group": self.lab_group.pk, "user": self.member.pk}).data
        self.assertEqual([item["id"] for item in lookup["results"]], [self.member_permission.pk])
        url = reverse("ccc:labgrouppermission-detail", kwargs={"pk": self.member_permission.pk})
        response = self.client.patch(
            url, {"can_view": True, "can_invite": True, "can_manage": False, "can_process_jobs": False}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.member_permission.refresh_from_db()
        self.assertTrue(self.member_permission.can_invite)

    def test_a_manager_who_is_not_staff_cannot_change_process_jobs(self):
        self.client.force_authenticate(user=self.manager)
        url = reverse("ccc:labgrouppermission-detail", kwargs={"pk": self.member_permission.pk})
        response = self.client.patch(url, {"can_process_jobs": True}, format="json")
        self.assertEqual(response.status_code, 400)
        self.member_permission.refresh_from_db()
        self.assertFalse(self.member_permission.can_process_jobs)

    def test_losing_manage_hides_the_group_permissions_again(self):
        LabGroupPermission.objects.filter(user=self.manager, lab_group=self.lab_group).update(can_manage=False)
        self.assertEqual(self.usernames(self.manager), [])

    def test_managing_one_group_does_not_reveal_another(self):
        other = LabGroup.objects.create(name="Other", creator=self.outsider)
        self.client.force_authenticate(user=self.manager)
        response = self.client.get(self.list_url, {"lab_group": other.pk})
        self.assertEqual(response.data["results"], [])
