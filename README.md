# bot-autodetails

Bot de publication du magazine automobile **autodetails.fr** (nouveautés
véhicules, design, technologie). Chaîne adaptée de bot-actutv09, éprouvée
en production.

## Fonctionnement

1. **Collecte** : flux RSS automobiles français publics (voir sources
   ci-dessous), filtrés par score d'importance éditoriale.
2. **Anti-doublon** : similarité par jetons significatifs entre le titre
   candidat et les titres déjà publiés, puis **revérification du titre
   SEO final et du slug après réécriture** (correctif des doublons du
   17/12/2026 sur ActuTV09).
3. **Rédaction** : réécriture originale par LLM (clés récupérées via
   brainbot, repli sur les variables d'environnement), article SEO
   (titre ≤ 58 caractères, méta-description ≤ 155, structure H2,
   maillage interne, JSON-LD NewsArticle). Aucune phrase du texte source
   n'est copiée ; la **source est attribuée avec son lien** en fin
   d'article.
4. **Publication** : API REST WordPress avec mot de passe d'application,
   métadonnées SEO SureRank (`_surerank_meta`, tolérant si le plugin
   n'est pas installé), image Unsplash optionnelle, notification
   IndexNow avec raison d'échec explicite.
5. **Rythme** : fenêtres 7h–22h (heure de Paris) avec rattrapage ;
   quotas quotidiens comptés sur le jour parisien via l'API WP :
   **Nouveautés 3, Design 1, Technologie 1** (5 articles/jour maximum).
6. **Sécurité** : aucun secret en dur ; si l'API WordPress est en panne
   ou si un quota est invérifiable, le bot s'arrête proprement et alerte
   brainbot au lieu de publier à l'aveugle. Le rapport brainbot échoue
   proprement sans bloquer la publication.

## Sources RSS retenues (vérifiées le 17/12/2026)

Flux directs vérifiés (HTTP 200, entrées présentes) :

- Motor1 France : `https://fr.motor1.com/rss/news/all/`
- Le Blog Auto : `https://www.leblogauto.com/feed/`

Requêtes Google News thématiques (même schéma que bot-actutv09, toutes
vérifiées HTTP 200 avec entrées) :

- Nouveautés : `nouveauté automobile`, `voiture électrique`,
  `nouveau modèle voiture` (24 h)
- Design : `design automobile`, `concept car` (72 h)
- Technologie : `technologie automobile`,
  `batterie voiture électrique` (72 h)

Les flux directs L'Argus, Auto Plus, Turbo et Caradisiac n'ont pas pu
être vérifiés depuis l'environnement de préparation (proxy) : ils ne
sont pas retenus. Les flux généralistes (Motor1, Le Blog Auto) passent
par une détection de rubrique par mots-clés ; les flux thématiques
forcent leur rubrique.

## Secrets GitHub à créer (Settings → Secrets and variables → Actions)

| Secret | Valeur |
| --- | --- |
| `WP_URL` | `https://www.autodetails.fr` |
| `WP_USER` | identifiant WordPress du compte auteur |
| `WP_APP_PASSWORD` | mot de passe d'application WordPress (Profil → Mots de passe d'application) |
| `BRAINBOT_URL` | `https://brainbot-4wcm.onrender.com` |
| `ORCHESTRATOR_SECRET` | secret orchestrateur brainbot (même valeur que les autres bots) |
| `INDEXNOW_KEY` | clé IndexNow du site (optionnel : sans elle, IndexNow est sauté avec raison `cle_absente`) |
| `INDEXNOW_KEY_LOCATION` | URL du fichier de clé IndexNow (optionnel, défaut : `https://www.autodetails.fr/<clé>.txt`) |
| `OPENROUTER_API_KEY` | repli LLM si brainbot ne fournit pas la clé (optionnel) |
| `GROQ_API_KEY` | repli LLM si brainbot ne fournit pas la clé (optionnel) |
| `UNSPLASH_ACCESS_KEY` | repli images si brainbot ne fournit pas la clé (optionnel) |

Le bot lit `WP_APP_PASSWORD` (repli `WP_APP_PASS` accepté). Le
`bot_key` brainbot est `autodetails` (enregistrement côté brainbot à
faire séparément ; en attendant, les rapports échouent proprement sans
bloquer la publication, mais les clés LLM doivent alors venir des
secrets de repli ci-dessus).

## Workflows GitHub Actions à créer manuellement

L'application GitHub de Muse n'a pas la permission d'écrire dans
`.github/workflows/` : ces deux fichiers sont à créer par
l'utilisateur dans l'interface GitHub (Add file → Create new file).

### 1. `.github/workflows/cron.yml`

```yaml
name: Bot AutoDetails

on:
  schedule:
    # Toutes les 2 h ; le bot ne publie que dans les fenêtres 7h-22h Paris
    # et les quotas quotidiens empêchent les doublons.
    - cron: "0 6,8,10,12,14,16,18,20 * * *"
  workflow_dispatch:
    inputs:
      slot:
        description: "Créneau à forcer (auto, 11h, 16h)"
        required: false
        default: "auto"

jobs:
  run-bot:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout du dépôt
        uses: actions/checkout@v4

      - name: Installer Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Installer les dépendances
        run: pip install -r requirements.txt

      - name: Lancer le bot
        env:
          WP_URL: ${{ secrets.WP_URL }}
          WP_USER: ${{ secrets.WP_USER }}
          WP_APP_PASSWORD: ${{ secrets.WP_APP_PASSWORD }}
          OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
          GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}
          UNSPLASH_ACCESS_KEY: ${{ secrets.UNSPLASH_ACCESS_KEY }}
          INDEXNOW_KEY: ${{ secrets.INDEXNOW_KEY }}
          INDEXNOW_KEY_LOCATION: ${{ secrets.INDEXNOW_KEY_LOCATION }}
          BRAINBOT_URL: ${{ secrets.BRAINBOT_URL }}
          BRAINBOT_BOT_KEY: autodetails
          ORCHESTRATOR_SECRET: ${{ secrets.ORCHESTRATOR_SECRET }}
          FORCED_SLOT: ${{ github.event.inputs.slot }}
        run: python bot.py
```

### 2. `.github/workflows/tests.yml`

```yaml
name: Tests

on:
  push:
  pull_request:

jobs:
  pytest:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout du dépôt
        uses: actions/checkout@v4

      - name: Installer Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Installer les dépendances
        run: pip install -r requirements.txt pytest

      - name: Lancer les tests
        run: python -m pytest -q
```

## Tests

```bash
pip install -r requirements.txt pytest
python -m pytest -q
```

39 tests unitaires (mocks, aucun appel réseau) : fenêtres et quotas,
mapping catégories, SureRank, santé API WP, IndexNow, anti-doublon
(dont revérification après réécriture et slug déjà pris), attribution
de source, arrêt propre si l'API WP est down ou si un quota est
invérifiable.

## Points restants côté site / brainbot

- **SureRank** : installer le plugin sur autodetails.fr pour que les
  métadonnées SEO écrites par le bot soient utilisées (sinon l'écriture
  est refusée proprement, sans bloquer la publication).
- **IndexNow** : déposer le fichier de clé `<clé>.txt` à la racine du
  site et créer le secret `INDEXNOW_KEY`.
- **brainbot** : enregistrer le bot `autodetails` (catalogue + capacités
  clés openrouter/groq/unsplash) pour les rapports et la distribution
  de clés ; ajouter ensuite le déclenchement `workflow_dispatch` de
  `cron.yml` aux créneaux 7h, 9h, 11h, 13h, 15h, 17h, 19h, 21h (Paris).
- **Search Console** : ajouter la propriété autodetails.fr et soumettre
  `https://www.autodetails.fr/wp-sitemap.xml`.
