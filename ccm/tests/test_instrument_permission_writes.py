from django.contrib.auth.models import User
from django.urls import reverse

from rest_framework import status
from rest_framework.test import APITestCase

from ccm.models import Instrument, InstrumentPermission


class InstrumentPermissionWriteTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner")
        self.manager = User.objects.create_user(username="manager")
        self.booker = User.objects.create_user(username="booker")
        self.outsider = User.objects.create_user(username="outsider")
        self.staff = User.objects.create_user(username="staff", is_staff=True)
        self.instrument = Instrument.objects.create(instrument_name="Orbitrap", user=self.owner)
        self.other_instrument = Instrument.objects.create(instrument_name="Exploris", user=self.outsider)
        InstrumentPermission.objects.create(
            user=self.manager, instrument=self.instrument, can_view=True, can_manage=True
        )
        self.book = InstrumentPermission.objects.create(
            user=self.booker, instrument=self.instrument, can_view=True, can_book=True
        )

    def grant(self, as_user, target_user, instrument, manage=False):
        self.client.force_authenticate(user=as_user)
        return self.client.post(
            reverse("ccm:instrumentpermission-list"),
            {
                "user": target_user.id,
                "instrument": instrument.id,
                "can_view": True,
                "can_book": True,
                "can_manage": manage,
            },
            format="json",
        )

    def test_users_cannot_grant_themselves_access_to_an_instrument_they_do_not_manage(self):
        response = self.grant(self.outsider, self.outsider, self.instrument, manage=True)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(InstrumentPermission.objects.filter(user=self.outsider, instrument=self.instrument).exists())

    def test_bookers_cannot_promote_themselves(self):
        self.client.force_authenticate(user=self.booker)
        response = self.client.patch(
            reverse("ccm:instrumentpermission-detail", args=[self.book.id]), {"can_manage": True}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.book.refresh_from_db()
        self.assertFalse(self.book.can_manage)

    def test_bookers_cannot_revoke_permissions(self):
        self.client.force_authenticate(user=self.booker)
        response = self.client.delete(reverse("ccm:instrumentpermission-detail", args=[self.book.id]))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(InstrumentPermission.objects.filter(id=self.book.id).exists())

    def test_managers_cannot_move_a_permission_to_an_instrument_they_do_not_manage(self):
        self.client.force_authenticate(user=self.manager)
        response = self.client.patch(
            reverse("ccm:instrumentpermission-detail", args=[self.book.id]),
            {"instrument": self.other_instrument.id},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.book.refresh_from_db()
        self.assertEqual(self.book.instrument, self.instrument)

    def test_owners_managers_and_staff_can_grant_update_and_revoke(self):
        for actor in (self.owner, self.manager, self.staff):
            with self.subTest(actor=actor.username):
                response = self.grant(actor, self.outsider, self.instrument)
                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
                detail = reverse("ccm:instrumentpermission-detail", args=[response.data["id"]])

                updated = self.client.patch(detail, {"can_book": False}, format="json")
                self.assertEqual(updated.status_code, status.HTTP_200_OK)
                self.assertFalse(updated.data["can_book"])

                self.assertEqual(self.client.delete(detail).status_code, status.HTTP_204_NO_CONTENT)
