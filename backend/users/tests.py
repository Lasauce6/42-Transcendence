from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from rest_framework import status
from rest_framework.test import APIClient, APIRequestFactory, APITestCase
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken

from users.auth_views import ClassicLoginView
from users.models import Friendship
from users.views import ChangePasswordView, RegisterView, ThrottledTokenObtainPairView

User = get_user_model()


def clear_login_throttle():
    """Remet à zéro le compteur du throttle login (5/min) pour l'IP du client de test.

    Le compteur vit dans le cache Redis, partagé avec l'application en cours d'exécution
    et jamais réinitialisé entre deux tests : tout test qui se connecte sur une vue de
    login doit l'appeler avant, sinon il reçoit un 429 hérité d'un test précédent.
    """
    # Les deux vues de login partagent le scope « login » : un seul compteur.
    cache.delete(_login_throttle_key(ThrottledTokenObtainPairView))
    cache.delete(_login_throttle_key(ClassicLoginView))


def _login_throttle_key(view):
    """Construit la clé Redis du compteur « login » pour l'IP du client de test.

    On fait construire la clé par DRF lui-même (requête anonyme, ident = IP 127.0.0.1)
    plutôt que de vider tout le cache, qui ne nous appartient pas.
    """
    request = APIRequestFactory().post("/api/token/")
    request.user = AnonymousUser()
    throttle = ScopedRateThrottle()
    throttle.scope = "login"
    throttle.rate = throttle.get_rate()
    return throttle.get_cache_key(request, view=view)


class FriendshipListTests(APITestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", email="alice@example.test", password="password123")
        self.bob = User.objects.create_user(username="bob", email="bob@example.test", password="password123")
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.ACCEPTED
        )
        token = RefreshToken.for_user(self.alice).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_list_contient_les_infos_des_deux_utilisateurs(self):
        response = self.client.get("/api/friendships/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        friendship = response.data[0]
        self.assertEqual(friendship["requester"], self.alice.id)
        self.assertEqual(friendship["addressee"], self.bob.id)
        self.assertEqual(friendship["requester_user"]["username"], "alice")
        self.assertEqual(friendship["addressee_user"]["username"], "bob")
        for key in ("id", "username", "avatar", "is_online", "last_seen"):
            self.assertIn(key, friendship["addressee_user"])


class ValidationTestsBase(APITestCase):
    """Tests de validation des entrées, sans throttling.

    Les vues register et change_password sont limitées (3/h et 5/h) et le compteur vit
    dans Redis, qu'APITestCase ne réinitialise pas entre deux tests : sans ça, le 4e
    test de la classe recevrait un 429 au lieu de l'erreur de validation attendue.
    Le throttling lui-même est couvert par test_rate_limit_login.
    """

    def setUp(self):
        super().setUp()
        for view in (RegisterView, ChangePasswordView):
            patcher = patch.object(view, "get_throttles", return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)


class InputValidationTests(ValidationTestsBase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin_test", email="admin@test.com", password="Password123!"
        )
        self.user = User.objects.create_user(
            username="testuser", email="test@example.com", password="Password123!"
        )
        token = RefreshToken.for_user(self.user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def register(self, **fields):
        """POST d'inscription avec les champs donnés (email et mot de passe par défaut)."""
        body = {"email": "new@test.com", "password": "Password123!"}
        body.update(fields)
        return self.client.post("/api/register/", body, format="json")

    def test_username_trop_court(self):
        """Rejette les usernames de moins de 3 caractères."""
        response = self.register(username="ab")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_username_trop_long(self):
        """Rejette les usernames de plus de 30 caractères."""
        response = self.register(username="a" * 31)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_username_caracteres_speciaux(self):
        """Rejette les usernames avec des caractères spéciaux (XSS attempt)."""
        response = self.register(username="user<script>alert(1)</script>")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_username_sql_injection(self):
        """Rejette les usernames contenant des tentatives d'injection SQL."""
        response = self.register(username="user'; DROP TABLE users; --")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_username_username_reserve(self):
        """Rejette les usernames réservés."""
        response = self.register(username="admin")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_username_caracteres_non_imprimables(self):
        """Rejette les usernames avec des caractères de contrôle."""
        response = self.register(username="user\x00\x01\x02")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_username_espaces_uniquement(self):
        """Rejette les usernames composés uniquement d'espaces."""
        response = self.register(username="   ")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_email_invalide(self):
        """Rejette les emails malformés."""
        response = self.register(username="validuser", email="not-an-email")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", response.data)

    def test_email_xss(self):
        """Rejette les emails contenant du XSS."""
        response = self.register(
            username="validuser2", email="<script>alert(1)</script>@test.com"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_password_trop_faible(self):
        """Rejette les mots de passe faibles."""
        response = self.register(username="validuser3", email="valid3@test.com", password="123")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("password", response.data)

    def test_password_commun(self):
        """Rejette les mots de passe communs."""
        response = self.register(username="validuser4", email="valid4@test.com", password="password")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("password", response.data)

    def test_bio_trop_longue(self):
        """Rejette les bios de plus de 500 caractères."""
        response = self.client.patch(f"/api/users/{self.user.id}/", {
            "bio": "A" * 501
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("bio", response.data)

    def test_bio_null_characters(self):
        """Rejette les bios avec des caractères nuls."""
        response = self.client.patch(f"/api/users/{self.user.id}/", {
            "bio": "Hello\x00World"
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("bio", response.data)

    def test_first_name_trop_long(self):
        """Rejette les prénoms de plus de 150 caractères."""
        response = self.client.patch(f"/api/users/{self.user.id}/", {
            "first_name": "A" * 151
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("first_name", response.data)

    def test_last_name_trop_long(self):
        """Rejette les noms de plus de 150 caractères."""
        response = self.client.patch(f"/api/users/{self.user.id}/", {
            "last_name": "A" * 151
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("last_name", response.data)

    def test_change_password_ancien_incorrect(self):
        """Rejette le changement de password avec ancien mot de passe incorrect."""
        response = self.client.post("/api/users/change_password/", {
            "old_password": "wrongpassword",
            "new_password": "NewPassword123!"
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("old_password", response.data)

    def test_change_password_nouveau_faible(self):
        """Rejette le changement vers un mot de passe faible."""
        response = self.client.post("/api/users/change_password/", {
            "old_password": "Password123!",
            "new_password": "123"
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("new_password", response.data)

    def test_friendship_auto_ajout(self):
        """Rejette l'ajout de soi-même comme ami."""
        response = self.client.post("/api/friendships/", {
            "addressee": str(self.user.id)
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("addressee", str(response.data))

    def test_recherche_sql_injection(self):
        """Teste que la recherche d'utilisateurs résiste à l'injection SQL."""
        response = self.client.get("/api/users/?search='; DROP TABLE users; --")
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_400_BAD_REQUEST])


class LoginThrottleTests(APITestCase):
    """Le throttling est testé à part, avec son compteur remis à zéro avant et après
    pour ne contaminer ni les autres tests ni les exécutions suivantes."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="testuser", email="test@example.com", password="Password123!"
        )
        clear_login_throttle()

    def tearDown(self):
        clear_login_throttle()

    def test_rate_limit_login(self):
        """Teste que le rate limiting fonctionne sur les tentatives de login (5/min)."""
        client = APIClient()
        for _ in range(5):
            response = client.post("/api/token/", {
                "username": self.user.username,
                "password": "wrongpassword"
            }, format="json")
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

        response = client.post("/api/token/", {
            "username": self.user.username,
            "password": "wrongpassword"
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)


class EmailLoginTests(APITestCase):
    """Connexion par adresse email, sur les deux vues de login.

    Le compteur « login » est remis à zéro avant et après chaque test, comme dans
    LoginThrottleTests, pour ne contaminer ni les autres tests ni les exécutions
    suivantes.
    """

    LOGIN_URLS = ("/api/token/", "/api/users/auth/login/")

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", email="alice@example.test", password="Password123!"
        )
        clear_login_throttle()

    def tearDown(self):
        clear_login_throttle()

    def test_login_par_email(self):
        """Un identifiant contenant un @ est résolu comme email, sur les deux vues."""
        for url in self.LOGIN_URLS:
            with self.subTest(url=url):
                clear_login_throttle()
                response = self.client.post(url, {
                    "username": "alice@example.test",
                    "password": "Password123!",
                }, format="json")
                self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
                token = RefreshToken(response.data["refresh"])
                self.assertEqual(token["user_id"], str(self.user.id))

    def test_login_par_email_insensible_a_la_casse(self):
        """La casse de l'email est ignorée."""
        response = self.client.post("/api/users/auth/login/", {
            "username": "ALICE@EXAMPLE.TEST",
            "password": "Password123!",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_login_par_email_avec_espaces(self):
        """Les espaces autour de l'email sont ignorés."""
        response = self.client.post("/api/users/auth/login/", {
            "username": "  alice@example.test  ",
            "password": "Password123!",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_login_par_username_inchange(self):
        """Le login par username continue de fonctionner."""
        for url in self.LOGIN_URLS:
            with self.subTest(url=url):
                clear_login_throttle()
                response = self.client.post(url, {
                    "username": "alice",
                    "password": "Password123!",
                }, format="json")
                self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def test_login_email_mauvais_mot_de_passe(self):
        """Un email existant avec un mauvais mot de passe est rejeté."""
        response = self.client.post("/api/users/auth/login/", {
            "username": "alice@example.test",
            "password": "wrongpassword",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_login_email_inconnu(self):
        """Un email sans compte est rejeté comme un identifiant inconnu."""
        response = self.client.post("/api/users/auth/login/", {
            "username": "nobody@example.test",
            "password": "Password123!",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_token_endpoint_respecte_la_2fa(self):
        """/api/token/ doit émettre un JWT two_fa_pending pour un compte 2FA :
        sans le claim, il délivrerait un JWT complet sans jamais demander le code."""
        import pyotp

        self.user.set_otp_secret(pyotp.random_base32())
        self.user.two_fa_enabled = True
        self.user.two_fa_verified = True
        self.user.save()
        clear_login_throttle()
        response = self.client.post("/api/token/", {
            "username": "alice", "password": "Password123!",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data.get("two_fa_pending"))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        self.assertEqual(self.client.get("/api/channels/").status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.client.post("/api/api-keys/", {"name": "via token"}, format="json").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_token_endpoint_complet_sans_2fa(self):
        """Contrôle : un compte sans 2FA reçoit un JWT utilisable sur /api/token/."""
        clear_login_throttle()
        response = self.client.post("/api/token/", {
            "username": "alice", "password": "Password123!",
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data.get("two_fa_pending"))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        self.assertEqual(self.client.get("/api/channels/").status_code, status.HTTP_200_OK)


class RolePromotionTests(APITestCase):
    """promote / demote sont réservés au rôle ADMIN applicatif."""

    def setUp(self):
        self.admin = User.objects.create_user(
            username="admin_user", email="admin@example.test", password="password123",
            role="ADMIN", is_staff=True,
        )
        self.modo = User.objects.create_user(
            username="modo", email="modo@example.test", password="password123",
            role="MODERATOR",
        )
        self.user = User.objects.create_user(
            username="plain", email="plain@example.test", password="password123"
        )
        self.target = User.objects.create_user(
            username="target", email="target@example.test", password="password123"
        )

    def _login(self, user):
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_user_simple_ne_peut_pas_promouvoir(self):
        self._login(self.user)
        response = self.client.post(
            f"/api/users/{self.target.id}/promote/", {"role": "ADMIN"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, "USER")

    def test_user_simple_ne_peut_pas_se_promouvoir_lui_meme(self):
        self._login(self.user)
        response = self.client.post(
            f"/api/users/{self.user.id}/promote/", {"role": "ADMIN"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, "USER")
        self.assertFalse(self.user.is_staff)

    def test_moderator_ne_peut_pas_promouvoir(self):
        self._login(self.modo)
        response = self.client.post(
            f"/api/users/{self.target.id}/promote/", {"role": "MODERATOR"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_moderator_ne_peut_pas_retrograder(self):
        self._login(self.modo)
        response = self.client.post(f"/api/users/{self.target.id}/demote/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_anonyme_ne_peut_pas_promouvoir(self):
        response = self.client.post(
            f"/api/users/{self.target.id}/promote/", {"role": "ADMIN"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_admin_peut_promouvoir(self):
        self._login(self.admin)
        response = self.client.post(
            f"/api/users/{self.target.id}/promote/", {"role": "MODERATOR"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, "MODERATOR")

    def test_admin_peut_retrograder(self):
        self._login(self.admin)
        response = self.client.post(f"/api/users/{self.modo.id}/demote/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.modo.refresh_from_db()
        self.assertEqual(self.modo.role, "USER")
        self.assertFalse(self.modo.is_staff)

    # --- Un admin gère ses propres rôles ---
    # Dans setUp, self.admin est le seul ADMIN : chaque test « peut se rétrograder »
    # ajoute donc un second admin, sinon le garde-fou « dernier admin » s'applique.

    def _add_second_admin(self):
        return User.objects.create_user(
            username="other_admin", email="other_admin@example.test",
            password="password123", role="ADMIN", is_staff=True,
        )

    def test_admin_peut_se_retrograder_en_moderateur(self):
        """« Gérer ses propres rôles » : un admin peut changer son propre rôle."""
        self._add_second_admin()
        self._login(self.admin)
        response = self.client.post(
            f"/api/users/{self.admin.id}/promote/", {"role": "MODERATOR"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, "MODERATOR")

    def test_admin_peut_se_retrograder_en_user(self):
        self._add_second_admin()
        self._login(self.admin)
        response = self.client.post(f"/api/users/{self.admin.id}/demote/")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, "USER")
        self.assertFalse(self.admin.is_staff)

    def test_le_dernier_admin_ne_peut_pas_se_retrograder(self):
        """Garde-fou : le système ne doit jamais se retrouver sans admin."""
        self._login(self.admin)
        response = self.client.post(f"/api/users/{self.admin.id}/demote/")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, "ADMIN")

    def test_le_dernier_admin_ne_peut_pas_se_retrograder_en_moderateur(self):
        self._login(self.admin)
        response = self.client.post(
            f"/api/users/{self.admin.id}/promote/", {"role": "MODERATOR"}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, "ADMIN")

    def test_un_admin_peut_se_retrograder_s_il_reste_un_autre_admin(self):
        other = self._add_second_admin()
        self._login(self.admin)
        response = self.client.post(f"/api/users/{self.admin.id}/demote/")

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, "USER")
        self.assertTrue(User.objects.filter(pk=other.pk, role="ADMIN").exists())


class TwoFaPendingTokenTests(APITestCase):
    """Un JWT temporaire (two_fa_pending) ne doit servir qu'à valider la 2FA :
    il n'a accès à aucune ressource tant que le code n'est pas vérifié."""

    def setUp(self):
        import pyotp

        from users.jwt_utils import issue_tokens

        self.user = User.objects.create_user(
            username="pendinguser", email="pending@example.test", password="password123"
        )
        self.user.set_otp_secret(pyotp.random_base32())
        self.user.two_fa_enabled = True
        self.user.two_fa_verified = True
        self.user.save()
        self.pending = issue_tokens(self.user, two_fa_pending=True)["access"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.pending}")

    def test_ne_peut_pas_lire_les_users(self):
        for url in ("/api/users/", "/api/users/me/"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_ne_peut_pas_modifier_son_profil(self):
        response = self.client.patch("/api/users/me/", {"bio": "sans 2fa"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_ne_peut_pas_supprimer_son_avatar(self):
        response = self.client.delete("/api/users/me/avatar/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_ne_peut_pas_uploader_d_avatar(self):
        from io import BytesIO

        avatar = BytesIO(b"fake")
        avatar.name = "avatar.png"
        response = self.client.post("/api/upload/avatar/", {"avatar": avatar}, format="multipart")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_ne_peut_pas_changer_son_mot_de_passe(self):
        response = self.client.post(
            "/api/users/change_password/",
            {"old_password": "password123", "new_password": "AutrePassw0rd!42"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_peut_verifier_son_code_2fa(self):
        """Contrôle : la seule chose autorisée avec ce token reste la validation du code."""
        import pyotp

        code = pyotp.TOTP(self.user.get_otp_secret()).now()
        self.client.credentials()
        response = self.client.post(
            "/api/users/auth/2fa/verify/",
            {"temp_token": self.pending, "code": code},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)


class FriendshipIntegrityTests(APITestCase):
    """Une demande d'amitié lie deux personnes fixes : ni le demandeur ni le
    destinataire ne peuvent réécrire l'autre partie après création."""

    def setUp(self):
        self.alice = User.objects.create_user(
            username="falice", email="falice@example.test", password="password123"
        )
        self.bob = User.objects.create_user(
            username="fbob", email="fbob@example.test", password="password123"
        )
        self.carol = User.objects.create_user(
            username="fcarol", email="fcarol@example.test", password="password123"
        )
        self.friendship = Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.PENDING
        )

    def _login(self, user):
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_le_demandeur_ne_peut_pas_changer_le_destinataire(self):
        self._login(self.alice)
        response = self.client.patch(
            f"/api/friendships/{self.friendship.id}/",
            {"addressee": str(self.carol.id)},
            format="json",
        )
        self.friendship.refresh_from_db()
        self.assertEqual(self.friendship.addressee, self.bob)

    def test_le_destinataire_ne_peut_pas_changer_le_demandeur(self):
        self._login(self.bob)
        response = self.client.patch(
            f"/api/friendships/{self.friendship.id}/",
            {"requester": str(self.carol.id)},
            format="json",
        )
        self.friendship.refresh_from_db()
        self.assertEqual(self.friendship.requester, self.alice)

    def test_le_demandeur_ne_peut_pas_forger_le_statut(self):
        """Accepter sans l'accord de l'autre : le statut ne passe que par accept/."""
        self._login(self.alice)
        response = self.client.patch(
            f"/api/friendships/{self.friendship.id}/",
            {"status": "ACCEPTED"},
            format="json",
        )
        self.friendship.refresh_from_db()
        self.assertEqual(self.friendship.status, Friendship.Status.PENDING)


class TwoFaThrottleTests(APITestCase):
    """Le code TOTP à 6 chiffres doit être protégé contre le brute-force."""

    def setUp(self):
        import pyotp

        from users.jwt_utils import issue_tokens

        self.secret = pyotp.random_base32()
        self.user = User.objects.create_user(
            username="totpuser", email="totp@example.test", password="password123"
        )
        self.user.set_otp_secret(self.secret)
        self.user.two_fa_enabled = True
        self.user.two_fa_verified = True
        self.user.save()
        self.pending = issue_tokens(self.user, two_fa_pending=True)["access"]
        self._clear_throttle()

    def tearDown(self):
        self._clear_throttle()

    def _clear_throttle(self):
        from users.totp_views import TOTPLoginVerifyView

        request = APIRequestFactory().post("/api/users/auth/2fa/verify/")
        request.user = AnonymousUser()
        throttle = ScopedRateThrottle()
        throttle.scope = "two_fa_verify"
        if throttle.scope not in throttle.THROTTLE_RATES:
            return  # scope pas encore défini : rien à nettoyer
        throttle.rate = throttle.get_rate()
        cache.delete(throttle.get_cache_key(request, view=TOTPLoginVerifyView))

    def _verify(self, code):
        return self.client.post(
            "/api/users/auth/2fa/verify/",
            {"temp_token": self.pending, "code": code},
            format="json",
        )

    def test_2fa_verify_est_limite(self):
        statuses = []
        for i in range(8):
            response = self._verify(f"{i:06d}")
            statuses.append(response.status_code)
            if response.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                break
        self.assertIn(status.HTTP_429_TOO_MANY_REQUESTS, statuses)

    def test_un_bon_code_passe_avant_la_limite(self):
        """Contrôle : la limite ne doit pas bloquer un utilisateur légitime."""
        import pyotp

        code = pyotp.TOTP(self.secret).now()
        response = self._verify(code)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("access", response.data)


class BlockUnblockTests(APITestCase):
    """Bloquer passe même sans relation, et débloquer supprime la relation."""

    def setUp(self):
        self.alice = User.objects.create_user(
            username="balice", email="balice@example.test", password="password123"
        )
        self.bob = User.objects.create_user(
            username="bbob", email="bbob@example.test", password="password123"
        )
        self.carol = User.objects.create_user(
            username="bcarol", email="bcarol@example.test", password="password123"
        )
        self.client = APIClient()

    def login(self, user):
        token = RefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def _relation(self, a, b):
        return Friendship.objects.filter(
            requester__in=[a, b], addressee__in=[a, b]
        ).first()

    # --- Bloquer ---

    def test_bloque_un_inconnu_sans_relation_existante(self):
        """Bloquer ne doit pas exiger d'être ami ni d'avoir une demande en cours."""
        self.login(self.alice)
        response = self.client.post(
            "/api/friendships/block-user/", {"user_id": str(self.bob.id)}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        relation = self._relation(self.alice, self.bob)
        self.assertIsNotNone(relation)
        self.assertEqual(relation.status, Friendship.Status.BLOCKED)
        # Le bloqueur est toujours le requester, pour que le front sache qui a bloqué.
        self.assertEqual(relation.requester, self.alice)

    def test_bloque_remplace_une_amitie_existante(self):
        Friendship.objects.create(
            requester=self.bob, addressee=self.alice, status=Friendship.Status.ACCEPTED
        )
        self.login(self.alice)
        response = self.client.post(
            "/api/friendships/block-user/", {"user_id": str(self.bob.id)}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        relation = self._relation(self.alice, self.bob)
        self.assertEqual(relation.status, Friendship.Status.BLOCKED)
        self.assertEqual(relation.requester, self.alice)

    def test_bloquer_supprime_la_conversation_privee(self):
        """Un blocage coupe le channel privé : les deux en sortent, il ne reste
        pas accessible depuis la liste des conversations."""
        from chat.models import Channel, ChannelMember
        from chat.services import get_or_create_private_channel

        get_or_create_private_channel(self.alice, self.bob)
        self.login(self.alice)
        self.client.post(
            "/api/friendships/block-user/", {"user_id": str(self.bob.id)}, format="json"
        )

        self.assertFalse(ChannelMember.objects.filter(user=self.alice).exists())
        self.assertFalse(ChannelMember.objects.filter(user=self.bob).exists())
        self.assertFalse(Channel.objects.filter(type="PRIVATE").exists())

    def test_on_ne_peut_pas_se_bloquer_soi_meme(self):
        self.login(self.alice)
        response = self.client.post(
            "/api/friendships/block-user/", {"user_id": str(self.alice.id)}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Friendship.objects.exists())

    def test_bloquer_exige_un_user_id_valide(self):
        self.login(self.alice)
        response = self.client.post("/api/friendships/block-user/", {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.client.post(
            "/api/friendships/block-user/", {"user_id": "00000000-0000-0000-0000-000000000000"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- Débloquer ---

    def test_debloquer_supprime_la_relation(self):
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.BLOCKED
        )
        self.login(self.alice)
        response = self.client.post("/api/friendships/" + str(self._relation(self.alice, self.bob).id) + "/unblock/")

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT, response.data)
        self.assertIsNone(self._relation(self.alice, self.bob))

    def test_debloquer_ne_restaure_pas_l_amitie(self):
        """Le déblocage supprime la relation : on ne redevient pas ami, il faut
        refaire une demande."""
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.BLOCKED
        )
        self.login(self.alice)
        self.client.post("/api/friendships/" + str(self._relation(self.alice, self.bob).id) + "/unblock/")

        self.assertFalse(Friendship.objects.filter(
            requester__in=[self.alice, self.bob], addressee__in=[self.alice, self.bob]
        ).exists())

    def test_apres_deblocage_on_peut_redemander_en_ami(self):
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.BLOCKED
        )
        self.login(self.alice)
        self.client.post("/api/friendships/" + str(self._relation(self.alice, self.bob).id) + "/unblock/")

        response = self.client.post(
            "/api/friendships/", {"addressee": str(self.bob.id)}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

    def test_debloquer_une_relation_non_bloquee_est_refuse(self):
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.ACCEPTED
        )
        self.login(self.alice)
        response = self.client.post("/api/friendships/" + str(self._relation(self.alice, self.bob).id) + "/unblock/")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIsNotNone(self._relation(self.alice, self.bob))

    def test_un_tiers_ne_peut_pas_debloquer(self):
        """Un tiers ne voit même pas la relation (get_queryset filtre sur ses
        relations à lui) : 404, pas 403, pour ne pas révéler qu'elle existe."""
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.BLOCKED
        )
        self.login(self.carol)
        response = self.client.post("/api/friendships/" + str(self._relation(self.alice, self.bob).id) + "/unblock/")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertIsNotNone(self._relation(self.alice, self.bob))

    def test_la_personne_bloquee_peut_aussi_debloquer(self):
        """Débloquer est symétrique : celui qui est bloqué peut aussi lever le blocage."""
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.BLOCKED
        )
        self.login(self.bob)
        response = self.client.post("/api/friendships/" + str(self._relation(self.alice, self.bob).id) + "/unblock/")

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT, response.data)
        self.assertIsNone(self._relation(self.alice, self.bob))

    # --- Conséquences du blocage ---

    def test_un_bloque_ne_peut_pas_envoyer_de_demande_d_ami(self):
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.BLOCKED
        )
        self.login(self.bob)
        response = self.client.post(
            "/api/friendships/", {"addressee": str(self.alice.id)}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Friendship.objects.count(), 1)

    def test_un_bloque_ne_peut_pas_ouvrir_la_conversation_privee(self):
        from chat.services import get_or_create_private_channel

        get_or_create_private_channel(self.alice, self.bob)
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.Status.BLOCKED
        )
        self.login(self.bob)
        response = self.client.post(
            "/api/channels/private/", {"user_id": str(self.alice.id)}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
