# Swagger UI (épinglé)

Assets de Swagger UI servis en local pour la doc API (`/api/docs/`), à la place
du CDN `cdn.jsdelivr.net` que `drf-spectacular` utilise par défaut.

- **Version : swagger-ui-dist 5.36.0** (version que le CDN servait au moment
  de l'épinglage). Le bundle n'est pas modifié.
- **Pourquoi en local** : la doc reste disponible hors ligne, la version est
  figée (le CDN suivait `@latest`, donc un changement de balisage cassait le
  thème sans raison), et aucun script tiers n'est chargé (CSP `script-src 'self'`).

| Fichier | Rôle |
|---|---|
| `swagger-ui.css` | Feuille de Swagger UI (non modifiée) |
| `swagger-ui-bundle.js` | Bundle Swagger UI (non modifié) |
| `swagger-ui-standalone-preset.js` | Preset standalone (non modifié) |
| `favicon-32x32.png` | Favicon (non modifié) |
| `transcendence-theme.css` | **Thème du site**, chargé après `swagger-ui.css` |
| `fonts/*.woff2` | Space Grotesk et JetBrains Mono (mêmes fichiers que le front) |

## Mettre à jour Swagger UI

```sh
V=5.36.0   # nouvelle version
B="https://cdn.jsdelivr.net/npm/swagger-ui-dist@$V"
for f in swagger-ui.css swagger-ui-bundle.js swagger-ui-standalone-preset.js favicon-32x32.png; do
  curl -sfL "$B/$f" -o "backend/static/swagger-ui/$f"
done
```

Après une mise à jour, revérifier le thème : les surcharges de
`transcendence-theme.css` ciblent les classes de Swagger, qui peuvent changer
entre versions. Ouvrir `/api-docs`, déplier une opération, lancer un try-it-out,
et vérifier qu'aucun texte n'est illisible et qu'aucun bleu / vert lime Swagger
ne réapparaît.

## Configuration côté Django

`SWAGGER_UI_DIST`, `SWAGGER_UI_STANDALONE_PRESET` et `SWAGGER_UI_FAVICON_HREF`
pointent sur `/static/swagger-ui` (voir `SPECTACULAR_SETTINGS` dans
`core/settings.py`). Le dossier est servi par nginx (`location /static/`,
volume `./backend/static:/app/static:ro`).

Le template `backend/templates/drf_spectacular/swagger_ui.html` surcharge celui
de `drf-spectacular` : il ajoute le thème et la classe `.dark-mode` qui active
le thème sombre natif de Swagger (>= 5.x).
