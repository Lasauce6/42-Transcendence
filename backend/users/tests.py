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
