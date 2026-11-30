"""Tests de sécurité de l'API : authentification par clé API et portée de la clé."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from api.models import APIKey, Notification
from chat.models import Channel, ChannelMember, Message

User = get_user_model()


class ApiKeyAuthTests(APITestCase):
    """Une clé API valide authentifie ; toute clé invalide est refusée."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="keyuser", email="keyuser@example.test", password="password123"
        )

    def _raw_key(self, name="clé de test"):
        _, raw_key = APIKey.create_for_user(user=self.user, name=name)
        return raw_key

    def test_anonyme_refuse(self):
        response = self.client.get("/api/notifications/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_cle_invalide_refusee(self):
        self.client.credentials(HTTP_X_API_KEY="sk_invalide")
        response = self.client.get("/api/notifications/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_cle_desactivee_refusee(self):
        raw_key = self._raw_key()
        APIKey.objects.filter(user=self.user).update(is_active=False)
        self.client.credentials(HTTP_X_API_KEY=raw_key)
        response = self.client.get("/api/notifications/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_cle_expiree_refusee(self):
        raw_key = self._raw_key()
        APIKey.objects.filter(user=self.user).update(
            expires_at=timezone.now() - timedelta(days=1)
        )
        self.client.credentials(HTTP_X_API_KEY=raw_key)
        response = self.client.get("/api/notifications/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_cle_supprimee_refusee(self):
        raw_key = self._raw_key()
        APIKey.objects.filter(user=self.user).delete()
        self.client.credentials(HTTP_X_API_KEY=raw_key)
        response = self.client.get("/api/notifications/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_utilisateur_desactive_refuse(self):
        raw_key = self._raw_key()
        self.user.is_active = False
        self.user.save()
        self.client.credentials(HTTP_X_API_KEY=raw_key)
        response = self.client.get("/api/notifications/")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


class ApiKeyScopeTests(APITestCase):
    """Une clé API valide identifie son propriétaire devant l'API publique : elle
    accède à ses ressources comme un JWT post-2FA, et uniquement aux siennes."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="keyuser", email="keyuser@example.test", password="password123"
        )
        self.other = User.objects.create_user(
            username="other", email="other@example.test", password="password123"
        )
        self.channel = Channel.objects.create(
            name="mon channel", type="GROUP", created_by=self.user
        )
        ChannelMember.objects.create(channel=self.channel, user=self.user)
        self.notification = Notification.objects.create(
            recipient=self.user, type=Notification.Type.MESSAGE
        )
        _, raw_key = APIKey.create_for_user(user=self.user, name="clé de test")
        self.key_headers = {"HTTP_X_API_KEY": raw_key}

    def test_cle_valide_accede_aux_notifications(self):
        self.client.credentials(**self.key_headers)
        response = self.client.get("/api/notifications/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)

    def test_cle_valide_accede_aux_channels(self):
        self.client.credentials(**self.key_headers)
        response = self.client.get("/api/channels/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual([c["id"] for c in response.data], [str(self.channel.id)])

    def test_cle_valide_accede_aux_friendships(self):
        self.client.credentials(**self.key_headers)
        response = self.client.get("/api/friendships/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_cle_valide_accede_aux_messages(self):
        Message.objects.create(channel=self.channel, sender=self.user, content="hello")
        self.client.credentials(**self.key_headers)
        response = self.client.get(f"/api/channels/{self.channel.id}/messages/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["content"], "hello")

    def test_cle_valide_ne_voit_que_les_donnees_de_son_proprietaire(self):
        other_channel = Channel.objects.create(
            name="autre", type="GROUP", created_by=self.other
        )
        ChannelMember.objects.create(channel=other_channel, user=self.other)
        self.client.credentials(**self.key_headers)
        response = self.client.get("/api/channels/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertNotIn(str(other_channel.id), [c["id"] for c in response.data])
        response = self.client.get("/api/notifications/")
        self.assertEqual(len(response.data), 1)

    def test_cle_valide_ne_peut_pas_lire_les_messages_d_un_autre_channel(self):
        other_channel = Channel.objects.create(
            name="autre", type="GROUP", created_by=self.other
        )
        ChannelMember.objects.create(channel=other_channel, user=self.other)
        self.client.credentials(**self.key_headers)
        response = self.client.get(f"/api/channels/{other_channel.id}/messages/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_cle_valide_ne_peut_pas_modifier_un_channel_d_autrui(self):
        other_channel = Channel.objects.create(
            name="autre", type="GROUP", created_by=self.other
        )
        ChannelMember.objects.create(channel=other_channel, user=self.other)
        self.client.credentials(**self.key_headers)
        response = self.client.patch(
            f"/api/channels/{other_channel.id}/", {"name": "piraté"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        other_channel.refresh_from_db()
        self.assertEqual(other_channel.name, "autre")


class ApiKeyManagementTests(APITestCase):
    """La gestion des clés (création, bascule, suppression) requiert un JWT :
    une clé ne doit jamais pouvoir s'auto-répliquer ni réactiver une clé révoquée."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="keyuser", email="keyuser@example.test", password="password123"
        )
        _, raw_key = APIKey.create_for_user(user=self.user, name="clé de test")
        self.api_key = APIKey.objects.get(user=self.user)
        self.key_headers = {"HTTP_X_API_KEY": raw_key}
        token = RefreshToken.for_user(self.user).access_token
        self.jwt_headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def test_jwt_peut_creer_une_cle(self):
        self.client.credentials(**self.jwt_headers)
        response = self.client.post("/api/api-keys/", {"name": "nouvelle clé"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("key", response.data)

    def test_une_cle_ne_peut_pas_creer_une_autre_cle(self):
        self.client.credentials(**self.key_headers)
        response = self.client.post("/api/api-keys/", {"name": "clé fille"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(APIKey.objects.filter(user=self.user).count(), 1)

    def test_une_cle_ne_peut_pas_reactiver_une_cle_desactivee(self):
        APIKey.objects.filter(pk=self.api_key.pk).update(is_active=False)
        _, second_raw = APIKey.create_for_user(user=self.user, name="seconde clé")
        self.client.credentials(HTTP_X_API_KEY=second_raw)
        response = self.client.post(f"/api/api-keys/{self.api_key.id}/toggle/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.api_key.refresh_from_db()
        self.assertFalse(self.api_key.is_active)

    def test_une_cle_ne_peut_pas_supprimer_une_cle(self):
        _, second_raw = APIKey.create_for_user(user=self.user, name="seconde clé")
        self.client.credentials(HTTP_X_API_KEY=second_raw)
        response = self.client.delete(f"/api/api-keys/{self.api_key.id}/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(APIKey.objects.filter(pk=self.api_key.pk).exists())

    def test_jwt_pending_2fa_ne_peut_pas_creer_une_cle(self):
        """Un JWT temporaire (2FA non validée) ne doit pas pouvoir forger une clé :
        la clé passerait ensuite Is2FADone et contournerait totalement la 2FA."""
        from users.jwt_utils import issue_tokens

        self.user.set_otp_secret("JBSWY3DPEHPK3PXP")
        self.user.two_fa_enabled = True
        self.user.two_fa_verified = True
        self.user.save()
        pending = issue_tokens(self.user, two_fa_pending=True)["access"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {pending}")
        response = self.client.post("/api/api-keys/", {"name": "clé forgée"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(APIKey.objects.filter(user=self.user).count(), 1)

    def test_jwt_pending_2fa_ne_peut_pas_lister_les_cles(self):
        from users.jwt_utils import issue_tokens

        self.user.set_otp_secret("JBSWY3DPEHPK3PXP")
        self.user.two_fa_enabled = True
        self.user.two_fa_verified = True
        self.user.save()
        pending = issue_tokens(self.user, two_fa_pending=True)["access"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {pending}")
        response = self.client.get("/api/api-keys/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_jwt_peut_lister_ses_cles(self):
        self.client.credentials(**self.jwt_headers)
        response = self.client.get("/api/api-keys/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertNotIn("key_hash", response.data[0])

    def test_jwt_peut_basculer_sa_cle(self):
        self.client.credentials(**self.jwt_headers)
        response = self.client.post(f"/api/api-keys/{self.api_key.id}/toggle/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.api_key.refresh_from_db()
        self.assertFalse(self.api_key.is_active)

    def test_jwt_peut_supprimer_sa_cle(self):
        self.client.credentials(**self.jwt_headers)
        response = self.client.delete(f"/api/api-keys/{self.api_key.id}/")
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(APIKey.objects.filter(pk=self.api_key.pk).exists())

    def test_utilisateur_ne_peut_pas_supprimer_la_cle_d_un_autre(self):
        other = User.objects.create_user(
            username="other", email="other@example.test", password="password123"
        )
        _, other_raw = APIKey.create_for_user(user=other, name="clé d'autrui")
        other_key = APIKey.objects.get(user=other)
        self.client.credentials(**self.jwt_headers)
        response = self.client.delete(f"/api/api-keys/{other_key.id}/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(APIKey.objects.filter(pk=other_key.pk).exists())
