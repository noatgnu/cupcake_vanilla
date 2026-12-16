"""Tests that stored reagent document responses name who added each document."""

from rest_framework.test import APITestCase

from ccc.models import Annotation, AnnotationFolder
from ccm.models import Reagent, StorageObject, StoredReagent, StoredReagentAnnotation
from tests.factories import UserFactory


class StoredReagentAnnotationAuthorshipTestCase(APITestCase):
    """A user with access to the storage location sees who added each document."""

    def test_documents_name_their_authors(self):
        """The response carries the document author's id and username."""
        jane = UserFactory.create_user(username="jane.doe")
        john = UserFactory.create_user(username="john.doe")
        stored = StoredReagent.objects.create(
            reagent=Reagent.objects.create(name="Tris", unit="mL"),
            storage_object=StorageObject.objects.create(object_name="Fridge 1", object_type="fridge", user=john),
            quantity=10.0,
            user=jane,
            shareable=True,
        )
        stored.access_users.add(john)
        stored.create_default_folders()
        folder = AnnotationFolder.objects.get(folder_name="MSDS", owner=jane)
        document = StoredReagentAnnotation.objects.create(
            stored_reagent=stored,
            folder=folder,
            annotation=Annotation.objects.create(
                annotation="Safety sheet", annotation_type="document", folder=folder, owner=jane
            ),
        )
        self.client.force_authenticate(user=john)

        response = self.client.get(f"/api/v1/stored-reagent-annotations/{document.id}/").json()

        self.assertEqual(response["annotation_owner"], jane.id)
        self.assertEqual(response["annotation_owner_username"], "jane.doe")
