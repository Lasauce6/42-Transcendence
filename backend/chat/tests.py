from channels.testing import WebsocketCommunicator
from core.asgi import application
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

import asyncio
import json

from channels.db import database_sync_to_async
from users.tests import clear_login_throttle

User = get_user_model()


class ChatTests(APITestCase):
    def setUp(self):
        self.username = "testuser"
        self.password = "password123"
        self.user = User.objects.create_user(
            username=self.username, password=self.password
        )

    def test_obtain_jwt_token(self):
        # Le throttle login (5/min) est partagé via Redis avec les autres tests.
        clear_login_throttle()
        url = reverse("token_obtain_pair")
        response = self.client.post(
            url, {"username": self.username, "password": self.password}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("access", response.data)


class WebSocketConnectTests(TransactionTestCase):
    """Tests async des websockets.

    TransactionTestCase : un test async qui touche la base via database_sync_to_async
    ne peut pas partager la transaction ouverte par setUp sous APITestCase, sinon la
    connexion PostgreSQL est fermée et les tests suivants échouent ("connection already closed").
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser", password="password123"
        )

    async def test_websocket_connect_success(self):
        refresh = RefreshToken.for_user(self.user)
        access_token = str(refresh.access_token)

        communicator = WebsocketCommunicator(
            application, f"ws/notifications/?token={access_token}"
        )
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        await communicator.disconnect()

    async def test_websocket_connect_rejects_invalid_token(self):
        communicator = WebsocketCommunicator(
            application, "ws/notifications/?token=token_invalide"
        )
        connected, _ = await communicator.connect()
        self.assertFalse(connected)
        await communicator.disconnect()


class WebSocketTwoFaTests(TransactionTestCase):
    """Un JWT temporaire (2FA non validée) ne doit ouvrir aucune socket."""

    def setUp(self):
        import pyotp

        from chat.models import Channel, ChannelMember
        from users.jwt_utils import issue_tokens

        self.owner = User.objects.create_user(
            username="owner", email="owner@example.test", password="password123"
        )
        # Bob a la 2FA active : son login renvoie d'abord un JWT two_fa_pending.
        self.bob = User.objects.create_user(
            username="bob", email="bob@example.test", password="password123"
        )
        self.bob.set_otp_secret(pyotp.random_base32())
        self.bob.two_fa_enabled = True
        self.bob.two_fa_verified = True
        self.bob.save()
        self.channel = Channel.objects.create(name="c", type="GROUP", created_by=self.owner)
        ChannelMember.objects.create(channel=self.channel, user=self.owner, role="ADMIN")
        ChannelMember.objects.create(channel=self.channel, user=self.bob)
        self.pending_token = issue_tokens(self.bob, two_fa_pending=True)["access"]

    async def _try_connect(self, path):
        communicator = WebsocketCommunicator(application, path)
        connected, _ = await communicator.connect()
        if connected:
            await communicator.disconnect()
        return connected

    async def test_jwt_pending_refuse_sur_le_chat(self):
        connected = await self._try_connect(f"/ws/chat/{self.channel.id}/?token={self.pending_token}")
        self.assertFalse(connected)

    async def test_jwt_pending_refuse_sur_les_notifications(self):
        connected = await self._try_connect(f"/ws/notifications/?token={self.pending_token}")
        self.assertFalse(connected)

    async def test_jwt_valide_accepte_sur_le_chat(self):
        """Contrôle : le même utilisateur avec un JWT 2FA-validée se connecte."""
        token = str(RefreshToken.for_user(self.bob).access_token)
        connected = await self._try_connect(f"/ws/chat/{self.channel.id}/?token={token}")
        self.assertTrue(connected)


class WebSocketMessageValidationTests(TransactionTestCase):
    """La WebSocket applique les mêmes règles que l'API sur le contenu des messages."""

    def setUp(self):
        from chat.models import Channel, ChannelMember

        self.user = User.objects.create_user(
            username="wsuser", email="wsuser@example.test", password="password123"
        )
        self.channel = Channel.objects.create(name="c", type="GROUP", created_by=self.user)
        ChannelMember.objects.create(channel=self.channel, user=self.user, role="ADMIN")
        self.token = str(RefreshToken.for_user(self.user).access_token)

    async def _connect(self):
        communicator = WebsocketCommunicator(
            application, f"/ws/chat/{self.channel.id}/?token={self.token}"
        )
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        return communicator

    async def _message_count(self):
        from channels.db import database_sync_to_async
        from chat.models import Message

        # Laisser au consumer le temps de traiter la frame avant de compter :
        # sans cela le compteur est lu avant la sauvegarde asynchrone.
        await asyncio.sleep(0.5)
        return await database_sync_to_async(Message.objects.filter(channel=self.channel).count)()

    async def _send(self, communicator, payload):
        """Envoie une frame en tolerants les fermetures de socket cote serveur."""
        try:
            await communicator.send_to(text_data=json.dumps(payload))
        except Exception:
            pass

    async def test_message_trop_long_est_refuse(self):
        from chat.serializers import MAX_MESSAGE_LENGTH

        communicator = await self._connect()
        await self._send(communicator, {"message": "x" * (MAX_MESSAGE_LENGTH + 1)})
        self.assertEqual(await self._message_count(), 0)
        await communicator.disconnect()

    async def test_message_avec_caracteres_nuls_est_refuse(self):
        communicator = await self._connect()
        await self._send(communicator, {"message": "hello\x00world"})
        self.assertEqual(await self._message_count(), 0)
        await communicator.disconnect()

    async def test_message_vide_n_est_pas_sauvegarde(self):
        communicator = await self._connect()
        await self._send(communicator, {"message": "   "})
        self.assertEqual(await self._message_count(), 0)
        await communicator.disconnect()

    async def test_message_valide_est_sauvegarde(self):
        """Contrôle : un message normal passe toujours."""
        communicator = await self._connect()
        await self._send(communicator, {"message": "bonjour"})
        await communicator.receive_from()
        self.assertEqual(await self._message_count(), 1)
        await communicator.disconnect()

    async def test_json_invalide_ne_ferme_pas_la_socket(self):
        """Un JSON malformé ne doit pas planter le consumer ni fermer la socket."""
        communicator = await self._connect()
        await self._send(communicator, {"message": "bonjour"})
        await communicator.receive_from()
        # Frame malformée : le consumer doit l'ignorer sans lever d'exception.
        try:
            await communicator.send_to(text_data="pas du json")
        except Exception:
            pass
        await asyncio.sleep(0.3)
        # La socket est toujours utilisable : un message normal passe encore.
        await self._send(communicator, {"message": "toujours la"})
        await communicator.receive_from()
        self.assertEqual(await self._message_count(), 2)
        await communicator.disconnect()


class ChannelEventsTests(TransactionTestCase):
    """Les modérations doivent être diffusées sur la socket du channel.

    TransactionTestCase : les tests async qui touchent la base via
    database_sync_to_async ne peuvent pas partager la transaction d'APITestCase.
    """

    def setUp(self):
        from chat.models import Channel, ChannelMember

        self.alice = User.objects.create_user(
            username="alice", email="alice@example.test", password="password123"
        )
        self.bob = User.objects.create_user(
            username="bob", email="bob@example.test", password="password123"
        )
        self.carol = User.objects.create_user(
            username="carol", email="carol@example.test", password="password123"
        )
        self.channel = Channel.objects.create(
            name="le-channel", type="GROUP", created_by=self.alice
        )
        ChannelMember.objects.create(
            channel=self.channel, user=self.alice, role="ADMIN"
        )
        ChannelMember.objects.create(channel=self.channel, user=self.bob)
        self.client = APIClient()
        self.login(self.alice)

    def login(self, user):
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def token(self, user):
        return str(RefreshToken.for_user(user).access_token)

    async def open_socket(self, user):
        """Ouvre la socket du channel pour un utilisateur, renvoie le communicateur."""
        communicator = WebsocketCommunicator(
            application, f"ws/chat/{self.channel.id}/?token={self.token(user)}"
        )
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        return communicator

    async def call(self, method, *args, **kwargs):
        """Appelle le client DRF depuis un test async."""
        return await database_sync_to_async(method)(*args, **kwargs)

    async def test_suppression_du_channel_diffusee(self):
        bob = await self.open_socket(self.bob)

        response = await self.call(self.client.delete, f"/api/channels/{self.channel.id}/")

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(await bob.receive_json_from(), {"type": "channel_deleted"})
        self.assertEqual((await bob.receive_output())["type"], "websocket.close")

    async def test_suppression_de_message_diffusee(self):
        from chat.models import Message

        message = await self.call(
            Message.objects.create, channel=self.channel, sender=self.alice, content="salut"
        )
        bob = await self.open_socket(self.bob)

        response = await self.call(
            self.client.delete, f"/api/channels/{self.channel.id}/messages/{message.id}/"
        )

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT, response.data)
        event = json.loads(await asyncio.wait_for(bob.receive_from(), timeout=2))
        self.assertEqual(event["type"], "message_deleted")
        self.assertEqual(event["id"], str(message.id))
        await bob.disconnect()

    async def test_ajout_de_membre_diffuse(self):
        bob = await self.open_socket(self.bob)

        response = await self.call(
            self.client.post,
            f"/api/channels/{self.channel.id}/add-member/",
            {"user_id": str(self.carol.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        event = json.loads(await asyncio.wait_for(bob.receive_from(), timeout=2))
        self.assertEqual(event["type"], "member_added")
        self.assertEqual(event["member"]["id"], str(self.carol.id))
        self.assertEqual(event["member"]["username"], "carol")
        await bob.disconnect()

    async def test_retrait_de_membre_diffuse_et_ferme_sa_socket(self):
        bob = await self.open_socket(self.bob)
        alice = await self.open_socket(self.alice)

        response = await self.call(
            self.client.post,
            f"/api/channels/{self.channel.id}/remove-member/",
            {"user_id": str(self.bob.id)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        event = json.loads(await asyncio.wait_for(alice.receive_from(), timeout=2))
        self.assertEqual(event["type"], "member_removed")
        self.assertEqual(event["member"]["id"], str(self.bob.id))
        # Bob, retiré, reçoit l'événement puis sa socket est fermée par le serveur.
        kicked = json.loads(await asyncio.wait_for(bob.receive_from(), timeout=2))
        self.assertEqual(kicked["type"], "member_removed")
        self.assertEqual(kicked["member"]["id"], str(self.bob.id))
        close_frame = await asyncio.wait_for(bob.receive_output(), timeout=2)
        self.assertEqual(close_frame["type"], "websocket.close")
        await alice.disconnect()

    async def test_ban_diffuse_ferme_sa_socket_et_notifie(self):
        from chat.models import ChannelBan, Message

        await self.call(
            Message.objects.create, channel=self.channel, sender=self.alice, content="secret"
        )
        bob_chat = await self.open_socket(self.bob)
        alice = await self.open_socket(self.alice)
        bob_notifs = WebsocketCommunicator(
            application, f"ws/notifications/?token={self.token(self.bob)}"
        )
        connected, _ = await bob_notifs.connect()
        self.assertTrue(connected)

        response = await self.call(
            self.client.post,
            f"/api/channels/{self.channel.id}/ban-member/",
            {"user_id": str(self.bob.id), "reason": "spam"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        event = json.loads(await asyncio.wait_for(alice.receive_from(), timeout=2))
        self.assertEqual(event["type"], "member_banned")
        self.assertEqual(event["member"]["id"], str(self.bob.id))
        self.assertEqual(event["reason"], "spam")
        banned = json.loads(await asyncio.wait_for(bob_chat.receive_from(), timeout=2))
        self.assertEqual(banned["type"], "member_banned")
        close_frame = await asyncio.wait_for(bob_chat.receive_output(), timeout=2)
        self.assertEqual(close_frame["type"], "websocket.close")

        # Bob est aussi prévenu sur sa socket personnelle, même sans la conversation ouverte.
        notification = json.loads(await asyncio.wait_for(bob_notifs.receive_from(), timeout=2))
        self.assertEqual(notification["type"], "notification")
        self.assertEqual(notification["notification"]["type"], "MESSAGE")
        self.assertEqual(
            notification["notification"]["payload"]["channel_id"], str(self.channel.id)
        )
        self.assertTrue(
            await self.call(ChannelBan.objects.filter(channel=self.channel, user=self.bob).exists)
        )
        # Un banni ne peut plus se reconnecter au channel.
        retry = WebsocketCommunicator(
            application, f"ws/chat/{self.channel.id}/?token={self.token(self.bob)}"
        )
        connected, _ = await retry.connect()
        self.assertFalse(connected)
        await alice.disconnect()
        await bob_notifs.disconnect()


class ChannelAvatarTests(APITestCase):
    def setUp(self):
        from chat.models import Channel, ChannelMember, Message

        self.alice = User.objects.create_user(
            username="alice", email="alice@example.test", password="password123"
        )
        self.bob = User.objects.create_user(
            username="bob", email="bob@example.test", password="password123"
        )
        self.channel = Channel.objects.create(type="PRIVATE", created_by=self.alice)
        ChannelMember.objects.create(channel=self.channel, user=self.alice)
        ChannelMember.objects.create(channel=self.channel, user=self.bob)
        Message.objects.create(channel=self.channel, sender=self.bob, content="salut")
        token = RefreshToken.for_user(self.alice).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_channels_contiennent_les_membres_avec_avatar(self):
        response = self.client.get("/api/channels/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        members = response.data[0]["members"]
        self.assertEqual({m["username"] for m in members}, {"alice", "bob"})
        self.assertIn("avatar", members[0])

    def test_messages_contiennent_l_avatar_de_l_auteur(self):
        response = self.client.get(f"/api/channels/{self.channel.id}/messages/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["sender_username"], "bob")
        self.assertIn("sender_avatar", response.data[0])


class PrivateChannelTests(APITestCase):
    def setUp(self):
        from users.models import Friendship

        self.alice = User.objects.create_user(
            username="alice", email="alice@example.test", password="password123"
        )
        self.bob = User.objects.create_user(
            username="bob", email="bob@example.test", password="password123"
        )
        self.carol = User.objects.create_user(
            username="carol", email="carol@example.test", password="password123"
        )
        self.friendship = Friendship.objects.create(
            requester=self.bob, addressee=self.alice
        )
        self.login(self.alice)

    def login(self, user):
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def private_channels(self):
        from chat.models import Channel

        return Channel.objects.filter(type="PRIVATE")

    def test_accepter_un_ami_cree_une_conversation_privee(self):
        response = self.client.post(f"/api/friendships/{self.friendship.id}/accept/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        channel = self.private_channels().get()
        self.assertEqual(
            set(channel.members.values_list("user__username", flat=True)),
            {"alice", "bob"},
        )

    def test_conversation_privee_reutilisee(self):
        self.client.post(f"/api/friendships/{self.friendship.id}/accept/")
        first = self.private_channels().get()

        response = self.client.post(
            "/api/channels/private/", {"user_id": str(self.bob.id)}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["id"], str(first.id))
        self.assertEqual(self.private_channels().count(), 1)

    def test_conversation_privee_creee_si_absente(self):
        self.friendship.status = "ACCEPTED"
        self.friendship.save()

        response = self.client.post(
            "/api/channels/private/", {"user_id": str(self.bob.id)}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(response.data["members"]), 2)

    def test_conversation_privee_refusee_sans_amitie(self):
        response = self.client.post(
            "/api/channels/private/", {"user_id": str(self.carol.id)}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(self.private_channels().exists())

    def test_pas_d_ajout_de_membre_en_prive(self):
        self.client.post(f"/api/friendships/{self.friendship.id}/accept/")
        channel = self.private_channels().get()

        response = self.client.post(
            f"/api/channels/{channel.id}/add-member/",
            {"user_id": str(self.carol.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(channel.members.count(), 2)

    def test_channel_de_groupe_avec_nom_libre(self):
        response = self.client.post(
            "/api/channels/", {"name": "projet 42", "type": "GROUP"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["name"], "projet 42")

        response = self.client.post(
            f"/api/channels/{response.data['id']}/add-member/",
            {"user_id": str(self.carol.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)


class ChatInputValidationTests(APITestCase):
    def setUp(self):
        from chat.models import Channel, ChannelMember

        self.alice = User.objects.create_user(
            username="alice", email="alice@example.test", password="password123"
        )
        self.bob = User.objects.create_user(
            username="bob", email="bob@example.test", password="password123"
        )
        self.channel = Channel.objects.create(
            name="test-channel", type="GROUP", created_by=self.alice
        )
        ChannelMember.objects.create(
            channel=self.channel, user=self.alice, role="ADMIN"
        )
        ChannelMember.objects.create(channel=self.channel, user=self.bob)
        token = RefreshToken.for_user(self.alice).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_message_trop_long(self):
        """Rejette les messages de plus de 5000 caractères."""
        response = self.client.post(
            f"/api/channels/{self.channel.id}/attachments/",
            {"content": "A" * 5001},
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_message_avec_caracteres_nuls(self):
        """Rejette les messages contenant des caractères nuls."""
        response = self.client.post(
            f"/api/channels/{self.channel.id}/attachments/",
            {"content": "Hello\x00World"},
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_channel_name_trop_court(self):
        """Rejette les noms de channel de moins de 3 caractères."""
        response = self.client.post(
            "/api/channels/",
            {"name": "ab", "type": "GROUP"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("name", response.data)

    def test_channel_name_trop_long(self):
        """Rejette les noms de channel de plus de 255 caractères."""
        response = self.client.post(
            "/api/channels/",
            {"name": "A" * 256, "type": "GROUP"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("name", response.data)

    def test_channel_public_sans_nom(self):
        """Rejette la création d'un channel public sans nom."""
        response = self.client.post(
            "/api/channels/",
            {"name": "", "type": "PUBLIC"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_channel_xss_dans_nom(self):
        """Rejette les noms de channel contenant du XSS."""
        response = self.client.post(
            "/api/channels/",
            {"name": "<script>alert(1)</script>", "type": "GROUP"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("name", response.data)

    def test_bannissement_auto_interdit(self):
        """Rejette le bannissement de soi-même."""
        response = self.client.post(
            f"/api/channels/{self.channel.id}/ban-member/",
            {"user_id": str(self.alice.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_retrait_auto_interdit(self):
        """Rejette le retrait de soi-même."""
        response = self.client.post(
            f"/api/channels/{self.channel.id}/remove-member/",
            {"user_id": str(self.alice.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_fichier_trop_volumineux(self):
        """Rejette les fichiers de plus de 10 Mo."""
        from io import BytesIO
        gros_fichier = BytesIO(b"A" * (10 * 1024 * 1024 + 1))
        response = self.client.post(
            f"/api/channels/{self.channel.id}/attachments/",
            {"file": gros_fichier, "content": "test"},
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class AddMemberPermissionTests(APITestCase):
    """Ajouter un membre est réservé aux admins du channel et aux modérateurs globaux."""

    def setUp(self):
        from chat.models import Channel, ChannelMember

        self.alice = User.objects.create_user(
            username="alice", email="alice@example.test", password="password123"
        )
        self.bob = User.objects.create_user(
            username="bob", email="bob@example.test", password="password123"
        )
        self.carol = User.objects.create_user(
            username="carol", email="carol@example.test", password="password123"
        )
        self.channel = Channel.objects.create(
            name="le-channel", type="GROUP", created_by=self.alice
        )
        ChannelMember.objects.create(
            channel=self.channel, user=self.alice, role="ADMIN"
        )
        ChannelMember.objects.create(channel=self.channel, user=self.bob)
        self.client = APIClient()

    def login(self, user):
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def url(self):
        return f"/api/channels/{self.channel.id}/add-member/"

    def _is_member(self, user):
        from chat.models import ChannelMember

        return ChannelMember.objects.filter(channel=self.channel, user=user).exists()

    def test_membre_simple_ne_peut_pas_ajouter(self):
        self.login(self.bob)
        response = self.client.post(self.url(), {"user_id": str(self.carol.id)}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(self._is_member(self.carol))

    def test_non_membre_ne_peut_pas_ajouter(self):
        self.login(self.carol)
        response = self.client.post(self.url(), {"user_id": str(self.carol.id)}, format="json")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(self._is_member(self.carol))

    def test_admin_du_channel_peut_ajouter(self):
        self.login(self.alice)
        response = self.client.post(self.url(), {"user_id": str(self.carol.id)}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(self._is_member(self.carol))

    def test_moderateur_global_peut_ajouter(self):
        self.bob.role = "MODERATOR"
        self.bob.save()
        self.login(self.bob)
        response = self.client.post(self.url(), {"user_id": str(self.carol.id)}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_le_role_du_membre_est_expose_pour_masquer_le_formulaire(self):
        """Le front doit pouvoir cacher le formulaire aux non-admins du channel."""
        self.login(self.bob)
        response = self.client.get("/api/channels/")
        members = {m["id"]: m["role"] for m in response.data[0]["members"]}
        self.assertEqual(members[str(self.alice.id)], "ADMIN")
        self.assertEqual(members[str(self.bob.id)], "MEMBER")


class ChannelOwnerTests(APITestCase):
    """Le créateur d'un channel en est l'admin : il modère son salon, et lui seul
    (hors modérateurs globaux) peut le modifier ou le supprimer."""

    def setUp(self):
        from chat.models import Channel, ChannelMember

        self.owner = User.objects.create_user(
            username="owner", email="owner@example.test", password="password123"
        )
        self.member = User.objects.create_user(
            username="member", email="member@example.test", password="password123"
        )
        self.outsider = User.objects.create_user(
            username="outsider", email="outsider@example.test", password="password123"
        )
        self.client = APIClient()
        self.login(self.owner)
        response = self.client.post(
            "/api/channels/", {"name": "salon-owner", "type": "GROUP"}, format="json"
        )
        self.channel_id = response.data["id"]
        response = self.client.post(
            f"/api/channels/{self.channel_id}/add-member/",
            {"user_id": str(self.member.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def login(self, user):
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def _is_member(self, user):
        from chat.models import ChannelMember

        return ChannelMember.objects.filter(channel_id=self.channel_id, user=user).exists()

    # --- Le créateur est admin de son salon ---

    def test_le_createur_est_admin_de_son_channel(self):
        from chat.models import ChannelMember

        role = ChannelMember.objects.get(
            channel_id=self.channel_id, user=self.owner
        ).role
        self.assertEqual(role, "ADMIN")

    def test_le_createur_peut_retirer_un_membre(self):
        response = self.client.post(
            f"/api/channels/{self.channel_id}/remove-member/",
            {"user_id": str(self.member.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(self._is_member(self.member))

    def test_le_createur_peut_bannir_un_membre(self):
        from chat.models import ChannelBan

        response = self.client.post(
            f"/api/channels/{self.channel_id}/ban-member/",
            {"user_id": str(self.member.id), "reason": "spam"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(
            ChannelBan.objects.filter(channel_id=self.channel_id, user=self.member).exists()
        )

    def test_le_createur_peut_debannir(self):
        from chat.models import ChannelBan

        ChannelBan.objects.create(channel_id=self.channel_id, user=self.member)
        response = self.client.post(
            f"/api/channels/{self.channel_id}/unban-member/",
            {"user_id": str(self.member.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # --- Modérateurs et admins globaux gèrent les channels (kick / ban) ---

    def _set_role(self, user, role):
        user.role = role
        user.save()

    def _add_simple_member(self):
        user = User.objects.create_user(
            username="victim", email="victim@example.test", password="password123"
        )
        self.client.post(
            f"/api/channels/{self.channel_id}/add-member/",
            {"user_id": str(user.id)},
            format="json",
        )
        return user

    def test_un_moderateur_global_peut_retirer_un_membre(self):
        victim = self._add_simple_member()
        self.login(self.member)
        self._set_role(self.member, "MODERATOR")
        response = self.client.post(
            f"/api/channels/{self.channel_id}/remove-member/",
            {"user_id": str(victim.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(self._is_member(victim))

    def test_un_moderateur_global_peut_bannir_un_membre(self):
        """La liste exige que les modérateurs ET les admins gèrent le ban."""
        from chat.models import ChannelBan

        victim = self._add_simple_member()
        self.login(self.member)
        self._set_role(self.member, "MODERATOR")
        response = self.client.post(
            f"/api/channels/{self.channel_id}/ban-member/",
            {"user_id": str(victim.id), "reason": "spam"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertTrue(
            ChannelBan.objects.filter(channel_id=self.channel_id, user=victim).exists()
        )

    def test_un_moderateur_global_peut_debannir(self):
        from chat.models import ChannelBan

        victim = self._add_simple_member()
        ChannelBan.objects.create(channel_id=self.channel_id, user=victim)
        self.login(self.member)
        self._set_role(self.member, "MODERATOR")
        response = self.client.post(
            f"/api/channels/{self.channel_id}/unban-member/",
            {"user_id": str(victim.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(
            ChannelBan.objects.filter(channel_id=self.channel_id, user=victim).exists()
        )

    def test_un_moderateur_global_ne_peut_pas_bannir_l_admin_du_channel(self):
        """La hiérarchie du salon est protégée : un modérateur global peut
        modérer les membres, pas retirer celui qui possède le channel."""
        from chat.models import ChannelBan

        self.login(self.member)
        self._set_role(self.member, "MODERATOR")
        response = self.client.post(
            f"/api/channels/{self.channel_id}/ban-member/",
            {"user_id": str(self.owner.id), "reason": "spam"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            ChannelBan.objects.filter(channel_id=self.channel_id, user=self.owner).exists()
        )

    def test_un_moderateur_global_ne_peut_pas_retirer_l_admin_du_channel(self):
        self.login(self.member)
        self._set_role(self.member, "MODERATOR")
        response = self.client.post(
            f"/api/channels/{self.channel_id}/remove-member/",
            {"user_id": str(self.owner.id)},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(self._is_member(self.owner))

    def test_un_admin_global_peut_bannir_l_admin_du_channel(self):
        """Contrôle : l'admin global, lui, passe au-dessus de la hiérarchie."""
        from chat.models import ChannelBan

        self.login(self.member)
        self._set_role(self.member, "ADMIN")
        response = self.client.post(
            f"/api/channels/{self.channel_id}/ban-member/",
            {"user_id": str(self.owner.id), "reason": "abus"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertTrue(
            ChannelBan.objects.filter(channel_id=self.channel_id, user=self.owner).exists()
        )

    def test_un_admin_du_channel_ne_peut_pas_bannir_un_autre_admin_du_channel(self):
        """Deux admins d'un même channel sont pairs : ni l'un ni l'autre n'a
        autorité sur l'autre. Seul un admin global peut les retirer."""
        from chat.models import ChannelBan, ChannelMember

        ChannelMember.objects.filter(channel_id=self.channel_id, user=self.member).update(
            role="ADMIN"
        )
        self.login(self.owner)
        response = self.client.post(
            f"/api/channels/{self.channel_id}/ban-member/",
            {"user_id": str(self.member.id), "reason": "dispute"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(
            ChannelBan.objects.filter(channel_id=self.channel_id, user=self.member).exists()
        )

    def test_le_createur_ne_peut_pas_supprimer_le_message_d_un_autre(self):
        """Comportement actuel : la suppression des messages d'autrui est réservée aux
        ADMIN / MODERATOR globaux, l'admin du channel n'en a pas le droit."""
        from chat.models import Message

        message = Message.objects.create(
            channel_id=self.channel_id, sender=self.member, content="coucou"
        )
        response = self.client.delete(
            f"/api/channels/{self.channel_id}/messages/{message.id}/"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    # --- Renommer / supprimer le salon : réservé à l'admin du salon ---

    def test_le_createur_peut_renommer_son_channel(self):
        response = self.client.patch(
            f"/api/channels/{self.channel_id}/", {"name": "nouveau-nom"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_le_createur_peut_supprimer_son_channel(self):
        from chat.models import Channel

        response = self.client.delete(f"/api/channels/{self.channel_id}/")
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Channel.objects.filter(pk=self.channel_id).exists())

    def test_un_membre_simple_ne_peut_pas_renommer_le_channel(self):
        from chat.models import Channel

        self.login(self.member)
        response = self.client.patch(
            f"/api/channels/{self.channel_id}/", {"name": "pirate"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Channel.objects.get(pk=self.channel_id).name, "salon-owner")

    def test_un_membre_simple_ne_peut_pas_supprimer_le_channel(self):
        from chat.models import Channel

        self.login(self.member)
        response = self.client.delete(f"/api/channels/{self.channel_id}/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(Channel.objects.filter(pk=self.channel_id).exists())

    def test_le_type_du_channel_ne_change_pas(self):
        """Un GROUP ne doit pas pouvoir devenir PRIVATE : cela contournerait la règle
        « une conversation privée reste à deux »."""
        from chat.models import Channel

        response = self.client.patch(
            f"/api/channels/{self.channel_id}/", {"type": "PRIVATE"}, format="json"
        )
        self.assertIn(response.status_code, (status.HTTP_200_OK, status.HTTP_400_BAD_REQUEST))
        self.assertEqual(Channel.objects.get(pk=self.channel_id).type, "GROUP")

    def test_un_non_membre_ne_peut_pas_renommer_le_channel(self):
        self.login(self.outsider)
        response = self.client.patch(
            f"/api/channels/{self.channel_id}/", {"name": "pirate"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class LeaveChannelTests(APITestCase):
    """Un membre peut quitter un channel ; l'admin qui part nomme un successeur."""

    def setUp(self):
        from chat.models import Channel, ChannelMember

        self.alice = User.objects.create_user(
            username="alice", email="alice@example.test", password="password123"
        )
        self.bob = User.objects.create_user(
            username="bob", email="bob@example.test", password="password123"
        )
        self.carol = User.objects.create_user(
            username="carol", email="carol@example.test", password="password123"
        )
        self.outsider = User.objects.create_user(
            username="outsider", email="outsider@example.test", password="password123"
        )
        self.channel = Channel.objects.create(
            name="le-channel", type="GROUP", created_by=self.alice
        )
        ChannelMember.objects.create(
            channel=self.channel, user=self.alice, role="ADMIN"
        )
        ChannelMember.objects.create(channel=self.channel, user=self.bob)
        ChannelMember.objects.create(channel=self.channel, user=self.carol)
        self.client = APIClient()

    def login(self, user):
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def url(self):
        return f"/api/channels/{self.channel.id}/leave/"

    def _is_member(self, user):
        from chat.models import ChannelMember

        return ChannelMember.objects.filter(channel=self.channel, user=user).exists()

    def _admin(self):
        from chat.models import ChannelMember

        return set(
            ChannelMember.objects.filter(channel=self.channel, role="ADMIN").values_list(
                "user__username", flat=True
            )
        )

    # --- Un simple membre peut partir ---

    def test_un_membre_peut_quitter_le_channel(self):
        self.login(self.bob)
        response = self.client.post(self.url())

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT, response.data)
        self.assertFalse(self._is_member(self.bob))
        # Les autres restent, avec leurs rôles.
        self.assertTrue(self._is_member(self.alice))
        self.assertTrue(self._is_member(self.carol))
        self.assertEqual(self._admin(), {"alice"})

    def test_le_channel_disparait_de_sa_liste_apres_depart(self):
        self.login(self.bob)
        self.client.post(self.url())

        response = self.client.get("/api/channels/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual([c["id"] for c in response.data], [])

    def test_un_non_membre_ne_peut_pas_quitter(self):
        self.login(self.outsider)
        response = self.client.post(self.url())

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- L'admin qui part nomme un successeur ---

    def test_l_admin_qui_part_transmet_le_role_au_successeur(self):
        from chat.models import ChannelMember

        self.login(self.alice)
        response = self.client.post(self.url(), {"successor_id": str(self.bob.id)}, format="json")

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT, response.data)
        self.assertFalse(self._is_member(self.alice))
        self.assertEqual(self._admin(), {"bob"})
        # Carol reste simple membre.
        self.assertEqual(
            ChannelMember.objects.get(channel=self.channel, user=self.carol).role, "MEMBER"
        )

    def test_l_admin_qui_part_doit_nommer_un_successeur(self):
        """Sans successeur désigné, le départ de l'admin est refusé : un channel
        ne doit jamais se retrouver sans admin."""
        self.login(self.alice)
        response = self.client.post(self.url())

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(self._is_member(self.alice))
        self.assertEqual(self._admin(), {"alice"})

    def test_le_successeur_doit_etre_membre(self):
        self.login(self.alice)
        response = self.client.post(
            self.url(), {"successor_id": str(self.outsider.id)}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(self._is_member(self.alice))
        self.assertEqual(self._admin(), {"alice"})

    def test_le_successeur_ne_peut_pas_etre_soi_meme(self):
        self.login(self.alice)
        response = self.client.post(
            self.url(), {"successor_id": str(self.alice.id)}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(self._is_member(self.alice))

    def test_l_admin_peut_partir_sans_successeur_s_il_reste_un_autre_admin(self):
        from chat.models import ChannelMember

        ChannelMember.objects.filter(channel=self.channel, user=self.bob).update(
            role="ADMIN"
        )
        self.login(self.alice)
        response = self.client.post(self.url())

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT, response.data)
        self.assertEqual(self._admin(), {"bob"})

    def test_l_admin_seul_du_channel_peut_le_supprimer_mais_pas_le_quitter(self):
        """Admin seul avec un membre : il peut partir en nommant ce membre.
        S'il est seul dans le channel, le départ vide le channel : on refuse."""
        from chat.models import ChannelMember

        ChannelMember.objects.filter(channel=self.channel).exclude(user=self.alice).delete()
        self.login(self.alice)
        response = self.client.post(self.url())

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
