import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from rest_framework.exceptions import ValidationError

from .files import make_attachment_url
from .serializers import validate_message_content


class ChatConsumer(AsyncWebsocketConsumer):

    async def connect(self):
        self.user = self.scope["user"]
        if not self.user.is_authenticated:
            await self.close()
            return

        self.channel_id = (
            self.scope["url_route"]["kwargs"].get("channel_id")
            or self.scope["url_route"]["kwargs"].get("room_name")
        )

        self.channel_obj = await self._get_channel_and_verify_member()
        if not self.channel_obj:
            await self.close()
            return

        if await self._is_banned():
            await self.close()
            return

        self.room_group_name = f"chat_{self.channel_id}"

        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if hasattr(self, "room_group_name"):
            await self.channel_layer.group_discard(
                self.room_group_name, self.channel_name
            )

    async def receive(self, text_data=None, bytes_data=None):
        # Mêmes règles que l'API (longueur, caractères de contrôle, nuls) : sans
        # elles la WS devient une porte dérobée qui contourne la validation HTTP.
        try:
            text_data_json = json.loads(text_data or "")
            content = text_data_json.get("message") or text_data_json.get("content", "")
            content = validate_message_content(content)
        except (json.JSONDecodeError, AttributeError, TypeError, ValidationError):
            # JSON invalide ou contenu refusé : on ignore la frame sans fermer la
            # socket (un client ne doit pas pouvoir planter le consumer).
            return

        if not content:
            return

        saved_message = await self._save_message(content)

        await self.channel_layer.group_send(
            self.room_group_name,
            {
                "type": "chat_message",
                "id": str(saved_message.id),
                "message": saved_message.content,
                "sender": self.user.username,
                "sender_id": str(self.user.id),
                "sender_avatar": self.user.avatar.url if self.user.avatar else None,
                "created_at": saved_message.created_at.isoformat(),
            },
        )

        try:
            notifications = await self._create_notifications(saved_message.content)
            for notification in notifications:
                await self._push_notification(notification)
        except Exception as e:
            print(f"Notification error: {e}", flush=True)

    async def chat_message(self, event):
        await self.send(
            text_data=json.dumps(
                {
                    "id": event["id"],
                    "message": event["message"],
                    "sender": event["sender"],
                    "sender_id": event["sender_id"],
                    "sender_avatar": event.get("sender_avatar"),
                    "created_at": event["created_at"],
                    "attachments": [
                        {**a, "url": make_attachment_url(a["id"], self.user.id)}
                        for a in event.get("attachments", [])
                    ],
                }
            )
        )

    # Relaye au navigateur un événement de modération (message supprimé, membre ajouté/retiré/banni).
    # Si l'événement retire ou bannit l'utilisateur connecté, on ferme sa socket :
    # il ne doit plus rien recevoir de ce channel.
    async def chat_event(self, event):
        data = event["data"]
        await self.send(text_data=json.dumps(data))
        if data.get("type") == "channel_deleted":
            await self.close()
        elif data.get("type") in ("member_removed", "member_banned") and data.get(
            "member", {}
        ).get("id") == str(self.user.id):
            await self.close()

    @database_sync_to_async
    def _get_channel_and_verify_member(self):
        from chat.models import Channel, ChannelMember

        try:
            channel = Channel.objects.get(id=self.channel_id)
        except (Channel.DoesNotExist, ValueError):
            return None

        is_member = ChannelMember.objects.filter(
            channel=channel, user=self.user
        ).exists()
        return channel if is_member else None

    @database_sync_to_async
    def _is_banned(self):
        from chat.models import ChannelBan

        return ChannelBan.objects.filter(
            channel=self.channel_obj, user=self.user
        ).exists()

    @database_sync_to_async
    def _save_message(self, content):
        from chat.models import Message

        return Message.objects.create(
            channel=self.channel_obj,
            sender=self.user,
            content=content,
        )

    @database_sync_to_async
    def _create_notifications(self, message_preview):
        from api.models import Notification
        from chat.models import ChannelMember

        members = ChannelMember.objects.filter(
            channel=self.channel_obj
        ).exclude(user=self.user)

        notifications = []
        for member in members:
            notification = Notification.objects.create(
                recipient=member.user,
                type=Notification.Type.MESSAGE,
                entity_type="Channel",
                entity_id=self.channel_obj.id,
                payload={
                    "from_id": str(self.user.id),
                    "from_username": self.user.username,
                    "channel_id": str(self.channel_obj.id),
                    "channel_name": self.channel_obj.name or str(self.channel_obj.id),
                    "preview": message_preview[:80],
                },
            )
            notifications.append(notification)
        return notifications

    async def _push_notification(self, notification):
        await self.channel_layer.group_send(
            f"user_{notification.recipient.username}",
            {
                "type": "notification_message",
                "notification": {
                    "id": str(notification.id),
                    "type": notification.type,
                    "entity_type": notification.entity_type,
                    "entity_id": str(notification.entity_id)
                    if notification.entity_id
                    else None,
                    "payload": notification.payload,
                    "is_read": notification.is_read,
                    "created_at": notification.created_at.isoformat(),
                },
            },
        )


class NotificationConsumer(AsyncWebsocketConsumer):

    async def connect(self):
        self.user = self.scope["user"]
        if not self.user.is_authenticated:
            await self.close()
            return

        self.user_group_name = f"user_{self.user.username}"
        await self.channel_layer.group_add(self.user_group_name, self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        if hasattr(self, "user_group_name"):
            await self.channel_layer.group_discard(
                self.user_group_name, self.channel_name
            )

    async def notification_message(self, event):
        await self.send(
            text_data=json.dumps(
                {
                    "type": "notification",
                    "notification": event["notification"],
                }
            )
        )