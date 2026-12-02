from rest_framework.test import APITestCase


class TokenHeaderTest(APITestCase):
    def test_a_token_header_does_not_sign_in(self):
        response = self.client.get("/api/v1/lab-groups/", HTTP_AUTHORIZATION="Token 0123456789abcdef")
        self.assertEqual(response.status_code, 401, response.content[:300])
