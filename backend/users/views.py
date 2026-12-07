import os
import uuid

from .audit import log_action
from api.models import Notification
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone
from rest_framework import generics, mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView

from users.models import Friendship
from chat.services import delete_channel, find_private_channel, get_or_create_private_channel

from .jwt_utils import issue_tokens
from .permissions import Is2FADone, IsSelfOrAdmin
from .permissions import IsSelfOrAdmin, IsAdmin
from .serializers import (
    AvatarUploadSerializer,
    ChangePasswordSerializer,
    FriendshipSerializer,
    RegisterSerializer,
    UserSerializer,
)

User = get_user_model()


class AvatarUploadView(APIView):
    permission_classes = [permissions.IsAuthenticated, Is2FADone]
    parser_classes = [MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "avatar_upload"

    def post(self, request):
        serializer = AvatarUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        file = serializer.validated_data["avatar"]
        user = request.user

        ext = os.path.splitext(file.name)[1].lower()
        filename = f"{uuid.uuid4()}{ext}"
        relative_path = filename

        if user.avatar and "default" not in user.avatar.name:
            try:
                user.avatar.delete(save=False)
            except Exception:
                pass

        user.avatar.save(relative_path, file, save=True)

        log_action(request, "AVATAR_UPLOAD", details={"filename": filename})

        return Response(
            {
                "avatar": user.avatar.url if user.avatar else None,
            },
            status=status.HTTP_200_OK,
        )

class AvatarDeleteView(APIView):
    permission_classes = [permissions.IsAuthenticated, Is2FADone]

    def delete(self, request):
        user = request.user

        if not user.avatar or "default" in user.avatar.name:
            return Response(
                {"error": "Aucun avatar personnalisé à supprimer."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            user.avatar.delete(save=False)
        except Exception:
            pass

        user.avatar = "avatars/default.png"
        user.save(update_fields=["avatar"])

        serializer = UserSerializer(user, context={"request": request})
        return Response(serializer.data, status=status.HTTP_200_OK)

class RegisterView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes= [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "register"



class ChangePasswordView(APIView):
    permission_classes = [permissions.IsAuthenticated, Is2FADone]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_change"

    def post(self, request):
        serializer = ChangePasswordSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)

        user = request.user
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password"])

        log_action(request, "PASSWORD_CHANGE")

        return Response(status=status.HTTP_204_NO_CONTENT)


class UserViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated, Is2FADone]

    def get_permissions(self):
        # get_permissions() remplace entièrement permission_classes : les décorateurs
        # @action(permission_classes=[IsAdmin]) ne sont jamais lus. Les rôles sont donc
        # décidés ici, sans quoi promote/demote tomberaient dans IsAuthenticated.
        # Is2FADone partout : un JWT temporaire (two_fa_pending) ne doit rien pouvoir
        # faire tant que la 2FA n'est pas validée.
        if self.action in ("promote", "demote"):
            return [IsAdmin(), Is2FADone()]
        if self.action == "destroy":
            return [permissions.IsAdminUser(), Is2FADone()]
        if self.action in ("update", "partial_update"):
            return [permissions.IsAuthenticated(), Is2FADone(), IsSelfOrAdmin()]
        return [permissions.IsAuthenticated(), Is2FADone()]

    def get_queryset(self):
        if self.request.user.is_staff:
            return User.objects.all()
        return User.objects.filter(is_superuser=False)

    @action(detail=False, methods=["get", "put", "patch"])
    def me(self, request):
        user = request.user
        if request.method == "GET":
            serializer = self.get_serializer(user)
            return Response(serializer.data)
        serializer = self.get_serializer(user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @action(detail=True, methods=['post'], permission_classes=[IsAdmin])
    def promote(self, request, pk=None):
        user = self.get_object()
        new_role = request.data.get('role')

        if new_role not in ('MODERATOR', 'ADMIN'):
            return Response(
                {"detail": "Le rôle doit être 'MODERATOR' ou 'ADMIN'."},
                status=400
            )

        if user.role == new_role:
            return Response(
                {"detail": f"L'utilisateur a déjà le rôle {new_role}."},
                status=400
            )

        # Un admin gère ses propres rôles, mais jamais au point de laisser le
        # système sans admin : c'est le seul garde-fou sur son propre compte.
        if (
            user == request.user
            and user.role == 'ADMIN'
            and new_role != 'ADMIN'
            and self._is_last_admin(user)
        ):
            return Response(
                {"detail": "Vous êtes le dernier admin : nommez un successeur avant de changer votre rôle."},
                status=400
            )

        user.role = new_role
        user.save(update_fields=['role', 'is_staff'])

        log_action(request, "USER_PROMOTE", target=user, details={"new_role": new_role})

        return Response(UserSerializer(user).data)

    def _is_last_admin(self, user):
        """Vrai si `user` est le seul ADMIN du système."""
        return not User.objects.filter(role='ADMIN').exclude(pk=user.pk).exists()


    @action(detail=True, methods=['post'], permission_classes=[IsAdmin])
    def demote(self, request, pk=None):
        user = self.get_object()

        # Un admin peut se rétrograder lui-même, sauf s'il est le dernier.
        if user == request.user and self._is_last_admin(user):
            return Response(
                {"detail": "Vous êtes le dernier admin : nommez un successeur avant de vous rétrograder."},
                status=400
            )

        user.role = 'USER'
        user.is_staff = False
        user.save(update_fields=['role', 'is_staff'])

        log_action(request, "USER_DEMOTE", target=user)

        return Response(UserSerializer(user).data)

    def get_throttles(self):
        if self.action == "change_password":
            self.throttle_scope = "password_change"
            return [ScopedRateThrottle()]
        if self.action == "avatar_upload":
            self.throttle_scope = "avatar_upload"
            return [ScopedRateThrottle()]
        return super().get_throttles()


class FriendshipViewSet(viewsets.ModelViewSet):
    serializer_class = FriendshipSerializer
    permission_classes = [permissions.IsAuthenticated, Is2FADone]

    def get_queryset(self):
        user = self.request.user
        return Friendship.objects.filter(
            Q(requester=user) | Q(addressee=user)
        ).select_related('requester', 'addressee')

    def _push_notification(self, notification):
        channel_layer = get_channel_layer()
        async_to_sync(channel_layer.group_send)(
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

    def perform_create(self, serializer):
        friendship = serializer.save(
            requester=self.request.user, status=Friendship.Status.PENDING
        )
        notification = Notification.objects.create(
            recipient=friendship.addressee,
            type=Notification.Type.FRIEND,
            entity_type="Friendship",
            entity_id=friendship.id,
            payload={
                "from_username": self.request.user.username,
                "action": "request",
            },
        )
        self._push_notification(notification)

    def perform_destroy(self, instance):
        if self.request.user not in (instance.requester, instance.addressee):
            raise permissions.PermissionDenied(
                "Vous n'êtes pas concerné par cette relation."
            )
        instance.delete()

    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        friendship = self.get_object()
        if friendship.addressee != request.user:
            return Response(
                {"detail": "Seul le destinataire peut accepter cette demande."},
                status=403,
            )
        if friendship.status != Friendship.Status.PENDING:
            return Response(
                {"detail": "Cette demande n'est plus en attente."}, status=400
            )
        friendship.status = Friendship.Status.ACCEPTED
        friendship.save()

        # Les deux amis ont directement une conversation privée
        get_or_create_private_channel(friendship.requester, friendship.addressee)

        notification = Notification.objects.create(
            recipient=friendship.requester,
            type=Notification.Type.FRIEND,
            entity_type="Friendship",
            entity_id=friendship.id,
            payload={
                "from_username": request.user.username,
                "action": "accepted",
            },
        )
        self._push_notification(notification)

        return Response(FriendshipSerializer(friendship).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        friendship = self.get_object()
        if friendship.addressee != request.user:
            return Response(
                {"detail": "Seul le destinataire peut refuser cette demande."},
                status=403,
            )
        if friendship.status != Friendship.Status.PENDING:
            return Response(
                {"detail": "Cette demande n'est plus en attente."}, status=400
            )
        friendship.delete()
        return Response(status=204)

    @action(detail=True, methods=["post"])
    def block(self, request, pk=None):
        friendship = self.get_object()
        if request.user not in (friendship.requester, friendship.addressee):
            return Response(
                {"detail": "Vous n'êtes pas concerné par cette relation."}, status=403
            )
        friendship.status = Friendship.Status.BLOCKED
        friendship.save()
        return Response(FriendshipSerializer(friendship).data)

    @action(detail=False, methods=["post"], url_path="block-user")
    def block_user(self, request):
        """Bloque un utilisateur, même sans relation existante.

        Le bloqueur devient toujours le requester : le front peut ainsi afficher
        « c'est toi qui l'as bloqué » ou « cette personne t'a bloqué ».
        Une amitié en cours est remplacée, la conversation privée est supprimée.
        """
        user_id = request.data.get("user_id")
        if not user_id:
            return Response(
                {"user_id": "user_id est requis."}, status=status.HTTP_400_BAD_REQUEST
            )
        if str(user_id) == str(request.user.id):
            return Response(
                {"user_id": "Vous ne pouvez pas vous bloquer vous-même."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            target = User.objects.get(pk=user_id)
        except (User.DoesNotExist, ValueError):
            return Response(
                {"user_id": "Utilisateur introuvable."}, status=status.HTTP_404_NOT_FOUND
            )

        friendship = Friendship.objects.filter(
            Q(requester=request.user, addressee=target)
            | Q(requester=target, addressee=request.user)
        ).first()

        if friendship is None:
            friendship = Friendship.objects.create(
                requester=request.user, addressee=target, status=Friendship.Status.BLOCKED
            )
            created = True
        else:
            # La relation est réécrite pour que le bloqueur soit le requester.
            friendship.requester = request.user
            friendship.addressee = target
            friendship.status = Friendship.Status.BLOCKED
            friendship.save()
            created = False

        self._cut_private_channel(request.user, target)

        log_action(request, "USER_BLOCK", target=target)
        return Response(
            FriendshipSerializer(friendship, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"])
    def unblock(self, request, pk=None):
        """Lève un blocage : la relation est supprimée (on ne redevient pas ami)."""
        friendship = self.get_object()
        if friendship.status != Friendship.Status.BLOCKED:
            return Response(
                {"detail": "Cette relation n'est pas bloquée."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        target = friendship.addressee if friendship.requester == request.user else friendship.requester
        friendship.delete()
        log_action(request, "USER_UNBLOCK", target=target)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _cut_private_channel(self, a, b):
        """Supprime la conversation privée entre deux utilisateurs, si elle existe."""
        channel = find_private_channel(a, b)
        if channel is not None:
            delete_channel(channel)

    @action(detail=False, methods=["get"])
    def friends(self, request):
        friendships = self.get_queryset().filter(status=Friendship.Status.ACCEPTED)
        serializer = self.get_serializer(friendships, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=["get"])
    def pending(self, request):
        friendships = self.get_queryset().filter(
            addressee=request.user, status=Friendship.Status.PENDING
        )
        serializer = self.get_serializer(friendships, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=["get"])
    def sent(self, request):
        friendships = self.get_queryset().filter(
            requester=request.user, status=Friendship.Status.PENDING
        )
        serializer = self.get_serializer(friendships, many=True)
        return Response(serializer.data)

    def get_throttles(self):
        if self.action == "create":
            self.throttle_scope = "friendship_create"
            return [ScopedRateThrottle()]
        return super().get_throttles()


class LogoutView(APIView):
    permission_classes = [permissions.IsAuthenticated, Is2FADone]

    def post(self, request):
        user = request.user
        log_action(request, "LOGOUT")
        user.is_online = False
        user.last_seen = timezone.now()
        user.save(update_fields=["is_online", "last_seen"])
        return Response(status=status.HTTP_204_NO_CONTENT)

class ThrottledTokenObtainPairView(TokenObtainPairView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request, *args, **kwargs):
        # SimpleJWT émet un JWT complet sans se soucier de la 2FA : on passe par
        # issue_tokens pour qu'un compte 2FA reçoive un JWT two_fa_pending, exactement
        # comme sur /users/auth/login/. Sans cela ce endpoint contourne la 2FA.
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(issue_tokens(serializer.user, two_fa_pending=serializer.user.has_2fa()))
