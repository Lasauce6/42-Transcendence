from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from authentication.views import oauth_jwt_redirect
from rest_framework_simplejwt.tokens import AccessToken

User = get_user_model()


class OAuthJwtRedirectTests(TestCase):
    """Le JWT émis après un login OAuth (42 / Google / GitHub) doit respecter la 2FA."""

    def _user(self, with_2fa=False):
        import pyotp

        user = User.objects.create_user(
            username="oauthuser", email="oauth@example.test", password="password123"
        )
        if with_2fa:
            user.set_otp_secret(pyotp.random_base32())
            user.two_fa_enabled = True
            user.two_fa_verified = True
            user.save()
        return user

    def _call(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("oauth_jwt_redirect"))

    def _access_token(self, response):
        query = parse_qs(urlparse(response.url).query)
        return query["access"][0]

    def test_sans_2fa_le_jwt_est_complet(self):
        response = self._call(self._user(with_2fa=False))
        self.assertEqual(response.status_code, 302)
        token = AccessToken(self._access_token(response))
        self.assertFalse(token.get("two_fa_pending", False))

    def test_avec_2fa_le_jwt_est_pending(self):
        response = self._call(self._user(with_2fa=True))
        self.assertEqual(response.status_code, 302)
        token = AccessToken(self._access_token(response))
        self.assertTrue(token.get("two_fa_pending"))
