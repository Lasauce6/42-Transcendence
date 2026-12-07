from django.db import transaction

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from .models import Channel, ChannelMember


def find_private_channel(user_a, user_b):
    """Renvoie la conversation privée entre deux utilisateurs, ou None."""
    candidates = Channel.objects.filter(
        type=Channel.ChannelType.PRIVATE,
        members__user=user_a,
    ).filter(members__user=user_b)
    for channel in candidates:
        if channel.members.count() == 2:
            return channel
    return None


@transaction.atomic
def get_or_create_private_channel(user_a, user_b):
    """Une seule conversation privée par paire : on la réutilise si elle existe."""
    channel = find_private_channel(user_a, user_b)
    if channel:
        return channel, False
    channel = Channel.objects.create(
        type=Channel.ChannelType.PRIVATE, created_by=user_a
    )
    ChannelMember.objects.create(channel=channel, user=user_a)
    ChannelMember.objects.create(channel=channel, user=user_b)
    return channel, True


def member_data(member):
    """Données d'un membre telles qu'envoyées aux sockets (même forme que le sérialiseur)."""
    user = member.user
    return {
        "id": str(user.id),
        "username": user.username,
        "avatar": user.avatar.url if user.avatar else None,
        "role": member.role,
    }


def send_channel_event(channel_id, data):
    """Envoie un événement à toutes les sockets connectées au channel.

    Le consumer le relaie tel quel au navigateur (consumers.py → chat_event).
    """
    channel_layer = get_channel_layer()
    async_to_sync(channel_layer.group_send)(
        f"chat_{channel_id}", {"type": "chat_event", "data": data}
    )


def delete_channel(channel):
    channel_id = channel.id
    channel.delete()
    send_channel_event(channel_id, {"type": "channel_deleted"})


def notify_user(recipient, notification_type, entity_type, entity_id, payload):
    """Crée une notification persistée et la pousse sur la socket personnelle de l'utilisateur."""
    from api.models import Notification

    notification = Notification.objects.create(
        recipient=recipient,
        type=notification_type,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=payload,
    )
    channel_layer = get_channel_layer()
    async_to_sync(channel_layer.group_send)(
        f"user_{recipient.username}",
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
    return notification
