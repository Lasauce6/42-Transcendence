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
