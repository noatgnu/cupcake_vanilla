from django.contrib.auth.models import User

from rest_framework.test import APITestCase

from ccc.models import LabGroup
from ccmc.models import Notification


class SystemOnlyNotificationTests(APITestCase):
    def setUp(self):
        self.ada = User.objects.create_user("ada", password="pw")
        self.grace = User.objects.create_user("grace", password="pw")
        self.staff = User.objects.create_user("staff-sender", password="pw", is_staff=True)
        group = LabGroup.objects.create(name="Proteomics core", creator=self.ada)
        group.members.add(self.ada, self.grace)
        self.alert = Notification.objects.create(
            title="Low stock: Trypsin", message="2 vials left", notification_type="inventory", recipient=self.ada
        )
        self.maintenance = Notification.objects.create(
            title="Maintenance due", message="Orbitrap calibration", notification_type="maintenance", recipient=self.ada
        )
        self.from_grace = Notification.objects.create(
            title="Hello",
            message="Samples arrive Tuesday",
            notification_type="user",
            recipient=self.ada,
            sender=self.grace,
        )
        self.from_staff = Notification.objects.create(
            title="Announcement",
            message="Core closed Friday",
            notification_type="system",
            recipient=self.ada,
            sender=self.staff,
        )
        self.sent_by_ada = Notification.objects.create(
            title="Reply", message="Thanks", notification_type="user", recipient=self.grace, sender=self.ada
        )
        self.client.force_authenticate(self.ada)

    def ids(self, response):
        body = response.json()
        rows = body["results"] if isinstance(body, dict) else body
        return {row["id"] for row in rows}

    def test_list_keeps_only_notifications_without_a_sender(self):
        response = self.client.get("/api/v1/notifications/", {"system_only": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.ids(response), {str(self.alert.id), str(self.maintenance.id)})

    def test_without_the_option_everything_is_listed(self):
        response = self.client.get("/api/v1/notifications/")
        self.assertEqual(len(self.ids(response)), 5)

    def test_unread_and_stats_follow_the_option(self):
        self.maintenance.mark_as_read()
        unread = self.client.get("/api/v1/notifications/unread/", {"system_only": "1"})
        self.assertEqual(self.ids(unread), {str(self.alert.id)})
        stats = self.client.get("/api/v1/notifications/stats/", {"system_only": "true"}).json()
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["unread"], 1)

    def test_mark_all_read_leaves_messages_from_people_unread(self):
        response = self.client.post("/api/v1/notifications/mark_all_read/?system_only=true")
        self.assertEqual(response.status_code, 200)
        for notification in (self.alert, self.maintenance, self.from_grace, self.from_staff):
            notification.refresh_from_db()
        self.assertIsNotNone(self.alert.read_at)
        self.assertIsNotNone(self.maintenance.read_at)
        self.assertIsNone(self.from_grace.read_at)
        self.assertIsNone(self.from_staff.read_at)

    def test_mark_all_read_without_the_option_marks_everything(self):
        self.client.post("/api/v1/notifications/mark_all_read/")
        self.from_grace.refresh_from_db()
        self.assertIsNotNone(self.from_grace.read_at)
