from users.audit import log_action
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.utils.http import content_disposition_header
from rest_framework import permissions, viewsets, status
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.throttling import ScopedRateThrottle

from api.models import Notification
from users.models import Friendship
from users.permissions import Is2FADone, IsChannelAdmin

from .files import (
    PREVIEW_TYPES,
    InvalidAttachment,
    attachment_data,
    read_attachment_token,
    validate_attachment,
)
from .models import Attachment, Channel, Message, ChannelMember, ChannelBan
from .serializers import AttachmentUploadSerializer, ChannelSerializer, MessageSerializer
from .services import (
    delete_channel,
    get_or_create_private_channel,
    member_data,
    notify_user,
    send_channel_event,
)

User = get_user_model()


class ChannelViewSet(viewsets.ModelViewSet):
    serializer_class = ChannelSerializer
    permission_classes = [permissions.IsAuthenticated, Is2FADone]

    def get_queryset(self):
        return (
            Channel.objects.filter(members__user=self.request.user)
            .distinct()
            .prefetch_related('members__user')
        )

    def get_permissions(self):
        # Modifier ou supprimer un salon n'incombe qu'à son admin : sans ce filtre,
        # n'importe quel membre pourrait renommer ou détruire le salon d'autrui.
        # Vérification au niveau objet (le salon doit déjà être résolu par get_object).
        if self.action in ("update", "partial_update", "destroy"):
            return [permissions.IsAuthenticated(), Is2FADone(), IsChannelAdmin()]
        return super().get_permissions()

    def perform_update(self, serializer):
        # Le type d'un salon ne change pas après création : un GROUP devenu PRIVATE
        # contournerait la règle « une conversation privée reste à deux ».
        serializer.save(type=serializer.instance.type)

    def perform_destroy(self, instance):
        delete_channel(instance)

    @transaction.atomic
    def perform_create(self, serializer):
        channel = serializer.save(created_by=self.request.user)
        ChannelMember.objects.create(
            channel=channel, user=self.request.user, role=ChannelMember.Role.ADMIN
        )

    def _can_moderate(self, channel, user):
        if user.role in ("ADMIN", "MODERATOR"):
            return True
        return ChannelMember.objects.filter(
            channel=channel, user=user, role=ChannelMember.Role.ADMIN
        ).exists()

    def _can_ban(self, channel, user):
        # Kick et ban suivent la même règle : modérateurs et admins globaux, ou
        # admin du channel.
        return self._can_moderate(channel, user)

    def _is_protected(self, channel, user, actor):
        """Un admin du channel ne peut être retiré ni banni que par un admin global :
        ni un modérateur ni un autre admin du même channel n'ont autorité sur lui.
        Un modérateur global modère les membres, pas la hiérarchie du salon."""
        if actor.role == "ADMIN":
            return False
        return ChannelMember.objects.filter(
            channel=channel, user=user, role=ChannelMember.Role.ADMIN
        ).exists()

    @action(detail=False, methods=["post"])
    def private(self, request):
        user_id = request.data.get("user_id")
        if not user_id:
            return Response(
                {"error": "user_id est requis"}, status=status.HTTP_400_BAD_REQUEST
            )
        friendship = (
            Friendship.objects.filter(status=Friendship.Status.ACCEPTED)
            .filter(
                Q(requester=request.user, addressee_id=user_id)
                | Q(requester_id=user_id, addressee=request.user)
            )
            .select_related("requester", "addressee")
            .first()
        )
        if not friendship:
            return Response(
                {"error": "Vous devez être amis pour discuter en privé."},
                status=status.HTTP_403_FORBIDDEN,
            )
        channel, created = get_or_create_private_channel(
            friendship.requester, friendship.addressee
        )
        channel = self.get_queryset().get(pk=channel.pk)
        return Response(
            self.get_serializer(channel).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="add-member")
    def add_member(self, request, pk=None):
        channel = self.get_object()
        if channel.type == Channel.ChannelType.PRIVATE:
            return Response(
                {"error": "Impossible d'ajouter un membre à une conversation privée."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not self._can_moderate(channel, request.user):
            return Response(
                {"error": "Vous n'avez pas les droits pour ajouter un membre."},
                status=status.HTTP_403_FORBIDDEN,
            )
        user_id = request.data.get("user_id")
        if not user_id:
            return Response(
                {"error": "user_id est requis"}, status=status.HTTP_400_BAD_REQUEST
            )
        if ChannelBan.objects.filter(channel=channel, user_id=user_id).exists():
            return Response(
                {"error": "Cet utilisateur est banni de ce channel."},
                status=status.HTTP_403_FORBIDDEN,
            )
        member, created = ChannelMember.objects.get_or_create(
            channel=channel, user_id=user_id
        )
        if not created:
            return Response(
                {"message": "Cet utilisateur est déjà membre"},
                status=status.HTTP_200_OK,
            )

        # Préviens le channel en direct : tout le monde met à jour sa liste de membres.
        send_channel_event(
            channel.id,
            {"type": "member_added", "member": member_data(member)},
        )

        return Response(
            {"message": "Membre ajouté avec succès"},
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="remove-member")
    def remove_member(self, request, pk=None):
        channel = self.get_object()

        if not self._can_moderate(channel, request.user):
            return Response(
                {"error": "Vous n'avez pas les droits pour retirer un membre."},
                status=status.HTTP_403_FORBIDDEN,
            )

        user_id = request.data.get("user_id")
        if not user_id:
            return Response(
                {"error": "user_id est requis"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if str(request.user.id) == str(user_id):
            return Response(
                {"error": "Vous ne pouvez pas vous retirer vous-même."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        target = User.objects.filter(pk=user_id).first()
        if target is None:
            return Response(
                {"error": "Utilisateur introuvable."}, status=status.HTTP_404_NOT_FOUND
            )
        if self._is_protected(channel, target, request.user):
            return Response(
                {"error": "Vous ne pouvez pas retirer un admin de ce channel."},
                status=status.HTTP_403_FORBIDDEN,
            )

        deleted, _ = ChannelMember.objects.filter(
            channel=channel, user_id=user_id
        ).delete()

        if not deleted:
            return Response(
                {"error": "Cet utilisateur n'est pas membre."},
                status=status.HTTP_404_NOT_FOUND,
            )

        log_action(request, "CHANNEL_KICK", target=channel, details={"user_id": user_id, "channel_name": channel.name})

        # Préviens le channel en direct ; le retiré verra sa socket fermée par le consumer.
        send_channel_event(
            channel.id,
            {"type": "member_removed", "member": {"id": str(user_id)}},
        )

        return Response(
            {"message": "Membre retiré avec succès"},
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"])
    def leave(self, request, pk=None):
        channel = self.get_object()

        # Le départ ne doit jamais laisser un channel sans admin : si l'on est
        # le dernier admin, il faut désigner un successeur parmi les membres.
        if not ChannelMember.objects.filter(channel=channel, user=request.user).exists():
            return Response(
                {"error": "Vous n'êtes pas membre de ce channel."},
                status=status.HTTP_404_NOT_FOUND,
            )

        membership = ChannelMember.objects.get(channel=channel, user=request.user)
        is_last_admin = (
            membership.role == ChannelMember.Role.ADMIN
            and ChannelMember.objects.filter(
                channel=channel, role=ChannelMember.Role.ADMIN
            ).count() == 1
        )
        if not is_last_admin:
            membership.delete()
            log_action(request, "CHANNEL_LEAVE", target=channel, details={})
            send_channel_event(
                channel.id,
                {"type": "member_removed", "member": {"id": str(request.user.id)}},
            )
            return Response(status=status.HTTP_204_NO_CONTENT)

        successor_id = request.data.get("successor_id")
        if not successor_id:
            return Response(
                {"error": "Vous êtes le dernier admin : désignez un successeur.", "successor_required": True},
                status=status.HTTP_400_BAD_REQUEST,
            )

        successor = ChannelMember.objects.filter(
            channel=channel, user_id=successor_id
        ).exclude(user=request.user).first()
        if successor is None:
            return Response(
                {"error": "Le successeur doit être un autre membre du channel."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        successor.role = ChannelMember.Role.ADMIN
        successor.save(update_fields=["role"])
        membership.delete()
        log_action(request, "CHANNEL_LEAVE", target=channel, details={"successor_id": str(successor_id)})
        send_channel_event(
            channel.id,
            {
                "type": "member_removed",
                "member": {"id": str(request.user.id)},
                "new_admin": {"id": str(successor.user.id), "username": successor.user.username},
            },
        )

        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"])
    def messages(self, request, pk=None):
        channel = self.get_object()
        messages = (
            Message.objects.filter(channel=channel)
            .select_related("sender")
            .prefetch_related("attachments")
            .order_by("created_at")
        )
        serializer = MessageSerializer(
            messages, many=True, context=self.get_serializer_context()
        )
        return Response(serializer.data)

    @action(
        detail=True,
        methods=["post"],
        parser_classes=[MultiPartParser, FormParser],
    )
    def attachments(self, request, pk=None):
        channel = self.get_object()

        if ChannelBan.objects.filter(channel=channel, user=request.user).exists():
            return Response(
                {"error": "Vous êtes banni de ce channel."},
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = AttachmentUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        file = serializer.validated_data["file"]
        content = serializer.validated_data["content"].strip()

        try:
            content_type = validate_attachment(file)
        except InvalidAttachment as e:
            return Response({"file": [str(e)]}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            message = Message.objects.create(
                channel=channel, sender=request.user, content=content
            )
            Attachment.objects.create(
                message=message,
                file=file,
                original_name=file.name[:255],
                content_type=content_type,
                size=file.size,
            )

        transaction.on_commit(lambda: self._broadcast_message(message))

        data = MessageSerializer(message, context=self.get_serializer_context()).data
        return Response(data, status=status.HTTP_201_CREATED)

    def _broadcast_message(self, message):
        channel_layer = get_channel_layer()
        sender = message.sender
        attachments = [attachment_data(a) for a in message.attachments.all()]

        async_to_sync(channel_layer.group_send)(
            f"chat_{message.channel_id}",
            {
                "type": "chat_message",
                "id": str(message.id),
                "message": message.content,
                "sender": sender.username,
                "sender_id": str(sender.id),
                "sender_avatar": sender.avatar.url if sender.avatar else None,
                "created_at": message.created_at.isoformat(),
                "attachments": attachments,
            },
        )

        preview = message.content or f"📎 {attachments[0]['name']}"
        channel = message.channel
        members = ChannelMember.objects.filter(channel=channel).exclude(user=sender)
        for member in members.select_related("user"):
            notification = Notification.objects.create(
                recipient=member.user,
                type=Notification.Type.MESSAGE,
                entity_type="Channel",
                entity_id=channel.id,
                payload={
                    "from_id": str(sender.id),
                    "from_username": sender.username,
                    "channel_id": str(channel.id),
                    "channel_name": channel.name or str(channel.id),
                    "preview": preview[:80],
                },
            )
            async_to_sync(channel_layer.group_send)(
                f"user_{member.user.username}",
                {
                    "type": "notification_message",
                    "notification": {
                        "id": str(notification.id),
                        "type": notification.type,
                        "entity_type": notification.entity_type,
                        "entity_id": str(notification.entity_id),
                        "payload": notification.payload,
                        "is_read": notification.is_read,
                        "created_at": notification.created_at.isoformat(),
                    },
                },
            )

    @action(
        detail=True,
        methods=["delete"],
        url_path="messages/(?P<message_id>[^/.]+)",
    )
    def delete_message(self, request, pk=None, message_id=None):
        channel = self.get_object()

        try:
            message = Message.objects.get(id=message_id, channel=channel)
        except Message.DoesNotExist:
            return Response(
                {"error": "Message introuvable"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if message.sender != request.user and request.user.role not in (
            "ADMIN",
            "MODERATOR",
        ):
            return Response(
                {"error": "Vous n'avez pas les droits pour supprimer ce message."},
                status=status.HTTP_403_FORBIDDEN,
            )

        with transaction.atomic():
            message.is_deleted = True
            message.save(update_fields=["is_deleted"])
            message.attachments.all().delete()

        log_action(request, "MESSAGE_DELETE", target=message, details={"channel_id": str(channel.id), "sender": message.sender.username})

        # Préviens tout le channel en direct : les autres affichent le message comme supprimé.
        send_channel_event(channel.id, {"type": "message_deleted", "id": str(message.id)})
        
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="ban-member")
    def ban_member(self, request, pk=None):
        channel = self.get_object()

        if not self._can_ban(channel, request.user):
            return Response(
                {"error": "Vous n'avez pas les droits pour bannir."},
                status=status.HTTP_403_FORBIDDEN,
            )

        user_id = request.data.get("user_id")
        reason = request.data.get("reason", "")

        if not user_id:
            return Response(
                {"error": "user_id est requis"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if str(request.user.id) == str(user_id):
            return Response(
                {"error": "Vous ne pouvez pas vous bannir vous-même."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        target = User.objects.filter(pk=user_id).first()
        if target is None:
            return Response(
                {"error": "Utilisateur introuvable."}, status=status.HTTP_404_NOT_FOUND
            )
        if self._is_protected(channel, target, request.user):
            return Response(
                {"error": "Vous ne pouvez pas bannir un admin de ce channel."},
                status=status.HTTP_403_FORBIDDEN,
            )

        ChannelMember.objects.filter(channel=channel, user_id=user_id).delete()

        ban, created = ChannelBan.objects.update_or_create(
            channel=channel,
            user_id=user_id,
            defaults={"banned_by": request.user, "reason": reason},
        )

        log_action(request, "CHANNEL_BAN", target=channel, details={"user_id": user_id, "channel_name": channel.name, "reason": reason or "none"})

        # Préviens le channel en direct ; le banni verra sa socket fermée par le consumer.
        send_channel_event(
            channel.id,
            {
                "type": "member_banned",
                "member": {"id": str(user_id)},
                "reason": ban.reason,
            },
        )
        # Le banni est prévenu même s'il n'a pas la conversation ouverte.
        banned_user = ban.user
        notify_user(
            banned_user,
            Notification.Type.MESSAGE,
            "Channel",
            channel.id,
            {
                "action": "banned",
                "from_id": str(request.user.id),
                "from_username": request.user.username,
                "channel_id": str(channel.id),
                "channel_name": channel.name or str(channel.id),
                "reason": ban.reason,
            },
        )

        return Response(
            {
                "message": "Utilisateur banni",
                "ban_id": str(ban.id),
                "reason": ban.reason,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="unban-member")
    def unban_member(self, request, pk=None):
        channel = self.get_object()

        if not self._can_ban(channel, request.user):
            return Response(
                {"error": "Vous n'avez pas les droits pour débannir."},
                status=status.HTTP_403_FORBIDDEN,
            )

        user_id = request.data.get("user_id")
        if not user_id:
            return Response(
                {"error": "user_id est requis"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        deleted, _ = ChannelBan.objects.filter(
            channel=channel, user_id=user_id
        ).delete()

        if not deleted:
            return Response(
                {"error": "Cet utilisateur n'est pas banni."},
                status=status.HTTP_404_NOT_FOUND,
            )

        log_action(request, "CHANNEL_UNBAN", target=channel, details={"user_id": user_id, "channel_name": channel.name})

        return Response(
            {"message": "Utilisateur débanni"},
            status=status.HTTP_200_OK,
        )

    def get_throttles(self):
        if self.action == "create":
            self.throttle_scope = "channel_create"
            return [ScopedRateThrottle()]
        return super().get_throttles()


class AttachmentDownloadView(APIView):
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        try:
            data = read_attachment_token(request.query_params.get("token", ""))
        except signing.SignatureExpired:
            return Response({"error": "Lien expiré."}, status=status.HTTP_403_FORBIDDEN)
        except signing.BadSignature:
            return Response({"error": "Lien invalide."}, status=status.HTTP_403_FORBIDDEN)

        if data.get("a") != str(pk):
            return Response({"error": "Lien invalide."}, status=status.HTTP_403_FORBIDDEN)

        try:
            attachment = Attachment.objects.select_related("message").get(
                id=pk, message__is_deleted=False
            )
        except Attachment.DoesNotExist:
            return Response(
                {"error": "Fichier introuvable."}, status=status.HTTP_404_NOT_FOUND
            )

        channel_id = attachment.message.channel_id
        user_id = data.get("u")
        is_member = ChannelMember.objects.filter(
            channel_id=channel_id, user_id=user_id
        ).exists()
        is_banned = ChannelBan.objects.filter(
            channel_id=channel_id, user_id=user_id
        ).exists()
        if not is_member or is_banned:
            return Response(
                {"error": "Accès refusé."}, status=status.HTTP_403_FORBIDDEN
            )

        response = HttpResponse(content_type=attachment.content_type)
        response["X-Accel-Redirect"] = f"/protected/{attachment.file.name}"
        response["Content-Disposition"] = content_disposition_header(
            attachment.content_type not in PREVIEW_TYPES, attachment.original_name
        )
        response["Cache-Control"] = "private, no-store"
        return response
