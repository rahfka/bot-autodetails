"""bot-autodetails — magazine automobile automatisé pour autodetails.fr.

Chaîne adaptée de bot-actutv09 (éprouvée en production) :
- collecte de flux RSS automobiles français publics (sources vérifiées) ;
- réécriture originale par LLM (clés via brainbot, repli variables d'env) ;
- publication WordPress via l'API REST (mot de passe d'application),
  métadonnées SEO SureRank tolérantes, notification IndexNow ;
- quotas quotidiens par rubrique comptés sur le jour de Paris via l'API WP
  (Actualité 1, Design 2027 1 — 2 articles/jour maximum) ;
- anti-doublon par similarité de jetons + revérification du titre final et
  du slug avant publication (correctif des doublons A9 du 17/12/2026) ;
- attribution de la source (lien) dans chaque article ;
- arrêt propre + alerte brainbot si l'API WordPress est en panne.

Aucun secret en dur : tout vient des variables d'environnement (secrets
GitHub Actions). Le rapport brainbot échoue proprement sans bloquer la
publication si brainbot refuse ou est injoignable.
"""

from datetime import datetime, timezone
import html as _html
import json
import os
import re
import time
import unicodedata
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import feedparser
import requests

PARIS_TZ = ZoneInfo("Europe/Paris")

WP_URL = os.environ["WP_URL"].strip().rstrip("/")
WP_USER = os.environ["WP_USER"].strip()
# Le secret GitHub s'appelle WP_APP_PASSWORD (WP_APP_PASS accepté en repli).
WP_APP_PASS = (os.environ.get("WP_APP_PASSWORD") or os.environ["WP_APP_PASS"]).strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
UNSPLASH_ACCESS_KEY = os.environ.get("UNSPLASH_ACCESS_KEY", "").strip()
INDEXNOW_KEY = os.environ.get("INDEXNOW_KEY", "").strip()
INDEXNOW_KEY_LOCATION = os.environ.get("INDEXNOW_KEY_LOCATION", "").strip()
FORCED_SLOT = os.environ.get("FORCED_SLOT", "auto").strip().lower()

# Variables pour relier bot-autodetails à l'orchestrateur brainbot
BRAINBOT_URL = os.environ.get("BRAINBOT_URL", "").strip().rstrip("/")
BRAINBOT_REPORT_PATH = os.environ.get("BRAINBOT_REPORT_PATH", "/api/report").strip()
BRAINBOT_BOT_KEY = os.environ.get("BRAINBOT_BOT_KEY", "autodetails").strip()
BRAINBOT_BOT_TOKEN = os.environ.get("BRAINBOT_BOT_TOKEN", "").strip()
ORCHESTRATOR_SECRET = os.environ.get("ORCHESTRATOR_SECRET", "").strip()
BOT_NAME = os.environ.get("BOT_NAME", "bot-autodetails").strip()

WP_AUTH = (WP_USER, WP_APP_PASS)
HEADERS_WP = {"User-Agent": "AutoDetailsBot/1.0"}
HEADERS_RSS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/html;q=0.8, */*;q=0.5",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.5",
}

MAX_TITLE_LEN = 60
TARGET_TITLE_MAX = 58
MAX_META_LEN = 155
MIN_ARTICLE_WORDS = 400

# Rubriques du site (slugs WordPress existants) et objectifs quotidiens
# (jour de Paris) : 1 actualité, 1 design 2027 — 2 articles/jour.
# Menu site: Actualité, Design 2027, Accessoires auto (page affiliation),
# Pièces par véhicule (sélecteur) ; seuls les 2 premiers sont éditoriaux.
CATEGORIES = {
    "actualite": {"name": "Actualité", "target": 1},
    "design-2027": {"name": "Design 2027", "target": 1},
}
ALLOWED_CATEGORIES = [c["name"] for c in CATEGORIES.values()]
DEFAULT_CATEGORY_SLUG = "actualite"

# Sources RSS automobiles françaises publiques, vérifiées le 17/12/2026
# (HTTP 200 et entrées présentes depuis l'environnement de test ; les flux
# directs L'Argus / Auto Plus / Turbo / Caradisiac n'ont pas pu être
# vérifiés depuis cet environnement et ne sont donc pas retenus).
# Les requêtes Google News thématiques (même schéma que bot-actutv09)
# complètent les deux flux directs retenus.
ACTUALITE_RSS_SOURCES = [
    "https://fr.motor1.com/rss/news/all/",
    "https://www.leblogauto.com/feed/",
    "https://news.google.com/rss/search?q=actualit%C3%A9+automobile+when:24h&hl=fr&gl=FR&ceid=FR:fr",
    "https://news.google.com/rss/search?q=rappel+v%C3%A9hicule+OR+rappel+pi%C3%A8ce+automobile+when:72h&hl=fr&gl=FR&ceid=FR:fr",
    "https://news.google.com/rss/search?q=salon+automobile+OR+Mondial+de+l%27auto+when:72h&hl=fr&gl=FR&ceid=FR:fr",
    "https://news.google.com/rss/search?q=nouveau+mod%C3%A8le+voiture+when:24h&hl=fr&gl=FR&ceid=FR:fr",
]

DESIGN_2027_RSS_SOURCES = [
    "https://news.google.com/rss/search?q=design+automobile+2027+when:72h&hl=fr&gl=FR&ceid=FR:fr",
    "https://news.google.com/rss/search?q=concept+car+design+when:72h&hl=fr&gl=FR&ceid=FR:fr",
    "https://news.google.com/rss/search?q=int%C3%A9rieur+voiture+design+habitacle+when:72h&hl=fr&gl=FR&ceid=FR:fr",
    "https://news.google.com/rss/search?q=nouveau+design+v%C3%A9hicule+restylage+when:72h&hl=fr&gl=FR&ceid=FR:fr",
]

SOURCES_BY_CATEGORY = {
    "actualite": ACTUALITE_RSS_SOURCES,
    "design-2027": DESIGN_2027_RSS_SOURCES,
}

# Mots-clés de détection de rubrique pour les flux généralistes
# (Motor1, Le Blog Auto) : les flux thématiques forcent leur rubrique.
DESIGN_KEYWORDS = (
    "design", "concept car", "concept-car", "style", "carrosserie",
    "habitacle", "interieur", "silhouette", "restylage", "ligne",
    "phares", "calandre", "jantes", "sellerie", "tableau de bord",
    "console centrale", "ecran incurve", "materiaux", "ambiance lumineuse",
    "design 2027", "nouveau design",
)

ACTUALITE_KEYWORDS = (
    "rappel", "salon", "mondial de l'auto", "lancement", "presentation",
    "securite", "defaut", "constructeur", "marche automobile", "immatriculations",
)


# Score d'importance éditoriale : les lancements et présentations priment.
HIGH_IMPORTANCE_KEYWORDS = {
    "nouveau modele": 4,
    "nouvelle generation": 4,
    "presentation": 3,
    "lancement": 3,
    "revele": 3,
    "devoile": 3,
    "concept": 3,
    "salon": 3,
    "mondial de l'auto": 4,
    "prix": 3,
    "autonomie": 3,
    "electrique": 3,
    "hybride": 2,
    "sport": 2,
    "suv": 2,
    "berline": 2,
    "citadine": 2,
    "batterie": 3,
    "recharge": 2,
    "restylage": 3,
    "serie speciale": 2,
    "edition limitee": 2,
    "prototype": 3,
    "essai": 2,
    "comparatif": 2,
    "rappel": 3,
    "securite": 2,
    "bonus": 2,
    "leasing": 1,
}

# Sujets à écarter : promotions, bons plans et contenus non éditoriaux.
LOW_IMPORTANCE_KEYWORDS = {
    "code promo": -8,
    "bon plan": -6,
    "promo": -5,
    "soldes": -5,
    "occasion": -3,
    "annonce": -4,
    "horoscope": -8,
    "quiz": -6,
    "concours": -5,
    "gagnez": -6,
    "people": -6,
    "tapis rouge": -6,
}


# Fenêtres de rattrapage (heure de Paris, [début, fin[) : GitHub Actions
# décale ses tâches planifiées, parfois de plusieurs heures. Le bot publie
# donc ce qui manque pour la journée dès qu'un run tombe dans la fenêtre,
# et les quotas journaliers empêchent tout doublon.
SLOT_WINDOWS = {"11h": (7, 14), "16h": (14, 22)}


def slot_for_paris_hour(hour: int) -> str | None:
    """Créneau correspondant à une heure de Paris, ou None la nuit."""
    for slot, (start, end) in SLOT_WINDOWS.items():
        if start <= hour < end:
            return slot
    return None


def detect_active_slot(force_local: bool = False, now: datetime | None = None) -> str | None:
    """Détermine le créneau actif ('11h' ou '16h') selon l'heure de Paris ou le forçage."""
    if FORCED_SLOT in {"11h", "16h"}:
        return FORCED_SLOT

    now_paris = now or datetime.now(PARIS_TZ)
    slot = slot_for_paris_hour(now_paris.hour)
    if slot:
        return slot

    if FORCED_SLOT == "auto" and force_local:
        return "11h" if now_paris.hour < 14 else "16h"

    return None


def paris_day_bounds_utc(now: datetime | None = None) -> tuple[str, str]:
    """Début du jour de Paris et début d'après-midi (14h Paris), en ISO UTC.

    Sert aux quotas journaliers : l'API WordPress filtre sur des dates UTC,
    mais la « journée » éditoriale est celle de Paris.
    """
    now_paris = now or datetime.now(PARIS_TZ)
    day_start = now_paris.replace(hour=0, minute=0, second=0, microsecond=0)
    afternoon_start = now_paris.replace(hour=14, minute=0, second=0, microsecond=0)
    return (
        day_start.astimezone(timezone.utc).isoformat(),
        afternoon_start.astimezone(timezone.utc).isoformat(),
    )


def daily_quota_remaining(done_by_slug: dict) -> dict:
    """Articles restant à publier aujourd'hui par rubrique (jour de Paris).

    done_by_slug : nombre d'articles déjà publiés aujourd'hui par slug de
    rubrique. Renvoie {slug: restant} (jamais négatif). Total max 5/jour.
    """
    remaining = {}
    for slug, cfg in CATEGORIES.items():
        remaining[slug] = max(0, cfg["target"] - int(done_by_slug.get(slug, 0)))
    return remaining


def quotas_snapshot(done_by_slug: dict) -> dict:
    """État des quotas du jour pour l'affichage brainbot."""
    return {
        slug: {"done": int(done_by_slug.get(slug, 0)), "target": cfg["target"]}
        for slug, cfg in CATEGORIES.items()
    }


def build_surerank_meta(seo_title: str, meta_description: str) -> dict:
    """Champs SEO SureRank d'un article (meta unique _surerank_meta).

    SureRank range le titre et la description SEO de chaque article dans un
    tableau _surerank_meta (clés page_title / page_description). Sans ces
    champs, SureRank retombe sur son modèle global, qui colle le nom du
    site à la description. On écrit donc les valeurs déjà formatées par le
    bot (titre ≤ 60 caractères, description ≤ 155, mot-clé cible présent).
    """
    description = (meta_description or "").strip()
    if len(description) > MAX_META_LEN:
        description = enforce_max_chars(description, MAX_META_LEN)
    return {
        "page_title": enforce_max_chars(seo_title, MAX_TITLE_LEN),
        # La description garde sa ponctuation finale (enforce_max_chars la
        # retirerait) tant qu'elle tient dans la limite.
        "page_description": description,
    }


def _surerank_route() -> str:
    return f"{WP_URL}/wp-json/surerank/v1/post/seo-settings"


def _write_surerank_meta_legacy(post_id: int, seo_title: str, meta_description: str) -> bool:
    """Ancien chemin (meta _surerank_meta via wp/v2) : repli si la route
    SureRank officielle est absente (plugin ancien ou non installé)."""
    try:
        current: dict = {}
        res = requests.get(
            f"{WP_URL}/wp-json/wp/v2/posts/{post_id}",
            params={"context": "edit", "_fields": "meta"},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if res.status_code == 200:
            existing = res.json().get("meta", {}).get("_surerank_meta")
            if isinstance(existing, dict):
                current = existing
        merged = {**current, **build_surerank_meta(seo_title, meta_description)}
        res = requests.post(
            f"{WP_URL}/wp-json/wp/v2/posts/{post_id}",
            json={"meta": {"_surerank_meta": merged}},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if res.status_code == 200:
            written = res.json().get("meta", {}).get("_surerank_meta", {})
            ok = isinstance(written, dict) and written.get("page_title") == merged["page_title"]
            print(f"    [SureRank] Meta SEO {'écrite (ancien chemin)' if ok else 'non confirmée'} pour l'article {post_id}.")
            return ok
        print(f"    [SureRank] Écriture meta refusée ({res.status_code}) pour l'article {post_id}.")
    except Exception as e:
        print(f"    [SureRank] Erreur écriture meta article {post_id} : {e}")
    return False


def write_surerank_meta(
    post_id: int,
    seo_title: str,
    meta_description: str,
    focus_keyword: str = "",
) -> bool:
    """Écrit titre/description SEO via la route officielle SureRank.

    La meta _surerank_meta n'est pas exposée en écriture par wp/v2 : l'ancien
    chemin répondait 200 sans rien persister (« non confirmée » ×5 le
    17/12/2026, description régénérée par le gabarit global). La route
    /surerank/v1/post/seo-settings (POST {post_id, metaData}) est le chemin
    du plugin ; la confirmation se fait par relecture GET de la même route.
    Repli sur l'ancien chemin si la route est absente (404). Ne bloque
    jamais la publication.
    """
    meta_data = build_surerank_meta(seo_title, meta_description)
    if focus_keyword:
        meta_data["focus_keyword"] = focus_keyword
    try:
        res = requests.post(
            _surerank_route(),
            json={"post_id": post_id, "metaData": meta_data},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=20,
        )
        if res.status_code == 404:
            return _write_surerank_meta_legacy(post_id, seo_title, meta_description)
        if res.status_code != 200:
            # Un hébergeur peut bloquer la route officielle (403 pare-feu) :
            # on tente l'ancien chemin avant d'abandonner.
            print(f"    [SureRank] Route officielle refusée ({res.status_code}) pour l'article {post_id}, repli ancien chemin.")
            return _write_surerank_meta_legacy(post_id, seo_title, meta_description)
        try:
            body = res.json()
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("success") is False:
            print(f"    [SureRank] Écriture refusée pour l'article {post_id} : {str(body.get('message') or body)[:160]}")
            return _write_surerank_meta_legacy(post_id, seo_title, meta_description)
        # Confirmation par relecture : la valeur relue doit égaler l'envoi.
        check = requests.get(
            _surerank_route(),
            params={"post_id": post_id, "post_type": "post"},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if check.status_code == 200:
            data = (check.json().get("data") or {}) if isinstance(check.json(), dict) else {}
            def _norm(value: str) -> str:
                return re.sub(r"\s+", " ", _html.unescape(str(value or ""))).strip()

            ok = (
                _norm(data.get("page_title")) == _norm(meta_data["page_title"])
                and _norm(data.get("page_description")) == _norm(meta_data["page_description"])
            )
            print(
                f"    [SureRank] Meta SEO {'écrite et relue' if ok else 'écrite mais relecture différente'} "
                f"pour l'article {post_id}."
            )
            return ok
        print(f"    [SureRank] Écriture acceptée, relecture impossible ({check.status_code}) pour l'article {post_id}.")
        return False
    except Exception as e:
        print(f"    [SureRank] Erreur écriture meta article {post_id} : {e}")
    return False


WP_HEALTH_ATTEMPTS = 4
WP_HEALTH_BACKOFF_S = (5, 10, 20)


def check_wp_api_health(
    attempts: int = WP_HEALTH_ATTEMPTS, sleep=time.sleep
) -> tuple[bool, str]:
    """Vérifie que l'API REST WordPress répond (200 sur /wp-json/).

    Sans elle, le bot ne peut ni vérifier les doublons ni publier : mieux vaut
    le signaler franchement à brainbot que terminer en « succès » silencieux.

    Réessais bornés (20/12/2026) : depuis les serveurs GitHub, la connexion
    vers l'hébergement échoue par intermittence en ConnectTimeout alors que
    le site répond en ~1 s depuis ailleurs (4 runs perdus le 20/12, dont le
    dispatch de 07:00). Une seule tentative annulait tout le run ; on réessaie
    donc avec attente progressive, et on ne suspend la publication que si
    toutes les tentatives échouent. Les réponses 4xx ne sont pas réessayées :
    elles ne guérissent pas en attendant.
    """
    last = "erreur_reseau: aucune tentative"
    for attempt in range(1, attempts + 1):
        try:
            res = requests.get(
                f"{WP_URL}/wp-json/", headers=HEADERS_WP, timeout=(10, 20)
            )
            if res.status_code == 200:
                if attempt > 1:
                    print(
                        f"    [Site] API WordPress joignable à la tentative "
                        f"{attempt}/{attempts}."
                    )
                return True, "ok"
            last = f"http_{res.status_code}"
            if res.status_code < 500:
                return False, last
        except Exception as e:
            last = f"erreur_reseau: {e}"
        if attempt < attempts:
            wait = WP_HEALTH_BACKOFF_S[
                min(attempt - 1, len(WP_HEALTH_BACKOFF_S) - 1)
            ]
            print(
                f"    [Site] API WordPress injoignable (tentative "
                f"{attempt}/{attempts} : {last}) — nouvel essai dans {wait} s."
            )
            sleep(wait)
    return False, last


def count_posts_since(since_iso: str, category_id: int | None = None) -> int | None:
    """Nombre d'articles publiés depuis since_iso, ou None si l'API ne répond pas.

    None = quota inconnu : l'appelant ne doit pas publier (fail-closed),
    sinon un run répété pourrait créer des doublons.
    """
    params: dict[str, object] = {
        "after": since_iso,
        "per_page": 100,
        "status": "publish",
        "_fields": "id",
    }
    if category_id is not None:
        params["categories"] = category_id
    try:
        res = requests.get(
            f"{WP_URL}/wp-json/wp/v2/posts",
            params=params,
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if res.status_code == 200 and isinstance(res.json(), list):
            return len(res.json())
        print(f"    [Avertissement quota] Statut {res.status_code}")
    except Exception as e:
        print(f"    [Avertissement quota] {e}")
    return None


def _orchestrator_headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if ORCHESTRATOR_SECRET:
        headers["Authorization"] = f"Bearer {ORCHESTRATOR_SECRET}"
        headers["X-Orchestrator-Secret"] = ORCHESTRATOR_SECRET
    return headers


def is_bot_active_in_orchestrator() -> bool | None:
    """Vérifie si le bot est marqué actif dans BrainBot (None si non joignable)."""
    if not BRAINBOT_URL:
        return None
    try:
        resp = requests.get(
            f"{BRAINBOT_URL}/api/bots/{BRAINBOT_BOT_KEY}/detail",
            headers=_orchestrator_headers(),
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            state = data.get("state") or {}
            if "active" in state:
                return bool(state["active"])
    except Exception:
        pass
    return None


def request_key_from_orchestrator(provider: str, fallback_key: str = "") -> str:
    """Récupère une clé API dans le stock central de BrainBot, avec repli sur l'env local."""
    if BRAINBOT_URL and BRAINBOT_BOT_TOKEN:
        try:
            resp = requests.get(
                f"{BRAINBOT_URL}/api/bots/request-key",
                params={"provider": provider, "bot": BRAINBOT_BOT_KEY},
                headers={"X-Bot-Token": BRAINBOT_BOT_TOKEN, "Accept": "application/json"},
                timeout=15,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("status") == "ok" and data.get("key"):
                    print(f"    [Orchestrateur] Clé '{provider}' récupérée depuis BrainBot.")
                    return str(data["key"]).strip()
            print(f"    [Orchestrateur] Clé '{provider}' refusée par BrainBot (HTTP {resp.status_code}).")
        except Exception as exc:
            print(f"    [Avertissement Orchestrateur] Impossible de récupérer clé '{provider}' : {exc}")
    return (fallback_key or "").strip()


def poll_orchestrator_commands() -> list[dict]:
    """Récupère les ordres en attente envoyés par BrainBot à bot-autodetails."""
    if not BRAINBOT_URL:
        return []
    try:
        resp = requests.get(
            f"{BRAINBOT_URL}/api/bots/{BRAINBOT_BOT_KEY}/commands",
            headers=_orchestrator_headers(),
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json()
            cmds = data.get("commands") or []
            if cmds:
                print(f"    [Orchestrateur] {len(cmds)} ordre(s) reçu(s) pour {BRAINBOT_BOT_KEY}.")
            return cmds
    except Exception as exc:
        print(f"    [Avertissement Orchestrateur] Poll commandes échoué : {exc}")
    return []


def report_to_orchestrator(
    status: str,
    message: str,
    details: dict | None = None,
) -> None:
    """Envoie le rapport d'exécution du bot vers brainbot (si configuré).

    Échoue proprement : un refus ou une panne de brainbot ne bloque jamais
    la publication (le bot « autodetails » peut ne pas encore être
    enregistré côté brainbot).
    """
    if not BRAINBOT_URL:
        print("    [Orchestrateur] BRAINBOT_URL non défini, envoi ignoré.")
        return

    report_path = BRAINBOT_REPORT_PATH if BRAINBOT_REPORT_PATH.startswith("/") else f"/{BRAINBOT_REPORT_PATH}"
    target_url = f"{BRAINBOT_URL}{report_path}"

    merged_details = dict(details or {})
    if "articles" in merged_details and isinstance(merged_details["articles"], list):
        merged_details.setdefault("published_articles", merged_details["articles"])

    payload = {
        "bot": BOT_NAME,
        "status": status,
        "message": message,
        "details": merged_details,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    try:
        resp = requests.post(
            target_url,
            json=payload,
            headers=_orchestrator_headers(),
            timeout=20,
        )
        print(f"    [Orchestrateur] Rapport envoyé ({status}) -> HTTP {resp.status_code}")
    except Exception as exc:
        print(f"    [Avertissement Orchestrateur] Échec envoi vers {target_url} : {exc}")


def normalize_text(text: str) -> str:
    """Minuscules et suppression des accents pour les comparaisons."""
    decomposed = unicodedata.normalize("NFD", (text or "").lower())
    without_accents = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", without_accents).strip()


def clean_source_title(raw_title: str) -> str:
    """Supprime le nom du média source après le dernier séparateur."""
    title = BeautifulSoup(raw_title or "", "html.parser").get_text().strip()
    title = re.sub(r"\s+", " ", title)
    title = re.sub(r"\s+[-|–—]\s+[^-|–—]{2,45}$", "", title)
    return title.strip()


def enforce_max_chars(text: str, max_len: int = MAX_TITLE_LEN) -> str:
    """Garantit strictement une longueur <= max_len caractères (espaces inclus)."""
    cleaned = BeautifulSoup(text or "", "html.parser").get_text()
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—|:;,.")
    if len(cleaned) <= max_len:
        return cleaned

    cut = cleaned[:max_len].rstrip()
    last_space = cut.rfind(" ")
    if last_space >= int(max_len * 0.6):
        cut = cut[:last_space].rstrip(" -–—|:;,.")
    result = cut[:max_len].strip(" -–—|:;,.")
    return result if len(result) <= max_len else cleaned[:max_len].strip()


def format_seo_title(raw_text: str, max_len: int = TARGET_TITLE_MAX) -> str:
    """Nettoie un titre SEO naturel et applique une limite stricte (<= 58 car. par défaut)."""
    cleaned = clean_source_title(raw_text)
    cleaned = cleaned.replace('"', "").replace("«", "").replace("»", "").strip()
    formatted = enforce_max_chars(cleaned, max_len)
    if formatted:
        return formatted[0].upper() + formatted[1:]
    return ""


_META_DANGLING_WORDS = {
    "aux", "de", "des", "du", "à", "a", "en", "pour", "avec", "sur", "et",
    "ou", "le", "la", "les", "un", "une", "par", "dans", "qui", "que",
    "au", "ce", "cette", "ces", "son", "sa", "ses", "leur", "leurs",
}


def _truncate_meta_description(text: str, max_len: int) -> str:
    """Tronque à la limite sur un mot entier, sans mot-outil pendant.

    Une description coupée en pleine phrase se termine par « … » plutôt
    que par un mot-outil orphelin (« …flexibilité aux »).
    """
    if not text:
        return text
    if len(text) <= max_len:
        return text if text.endswith((".", "!", "?", "…")) else f"{text}."
    cut = text[: max_len - 1].rstrip()
    last_space = cut.rfind(" ")
    if last_space > 0:
        cut = cut[:last_space].rstrip(" -–—|:;,.")
    words = cut.split()
    while words and normalize_text(words[-1]) in _META_DANGLING_WORDS:
        words.pop()
    cut = " ".join(words).rstrip(" -–—|:;,.")
    return f"{cut}…" if cut else text[:max_len].strip()


def format_meta_description(raw_text: str, fallback_title: str, max_len: int = MAX_META_LEN) -> str:
    """Formate une méta-description propre : pas de mot-clé collé en tête,
    pas de troncature en pleine phrase, longueur bornée."""
    cleaned = BeautifulSoup(raw_text or "", "html.parser").get_text()
    cleaned = re.sub(r"\s+", " ", cleaned).replace('"', "").strip()
    # Retire un préfixe « mot-clé : » collé par le LLM ou un gabarit SEO.
    kw = (fallback_title or "").strip()
    if kw:
        cleaned = re.sub(
            rf"^{re.escape(kw)}\s*[:\-–—]\s*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        if cleaned:
            cleaned = cleaned[0].upper() + cleaned[1:]
    if len(cleaned) < 110:
        suffix = " Retrouvez toute l’actualité automobile sur AutoDetails."
        cleaned = f"{cleaned}{suffix}".strip() if cleaned else (
            f"Retrouvez l'essentiel sur {fallback_title} : actualité automobile, rappels, salons et design 2027 sur AutoDetails."
        )
    return _truncate_meta_description(cleaned, max_len)


def sanitize_tags(raw_tags: list) -> list[str]:
    """Filtre et normalise les mots-clés / tags SEO (courts, propres, sans doublons)."""
    cleaned_list: list[str] = []
    seen = set()
    candidates = raw_tags if isinstance(raw_tags, list) else []

    for t in candidates:
        if not isinstance(t, str):
            continue
        item = re.sub(r"\s+", " ", BeautifulSoup(t, "html.parser").get_text()).strip(" -–—.,;:")
        if not item or len(item) < 2 or len(item) > 32:
            continue
        norm = normalize_text(item)
        if norm in seen:
            continue
        seen.add(norm)
        cleaned_list.append(item)
        if len(cleaned_list) >= 5:
            break

    if not cleaned_list:
        cleaned_list = ["Automobile", "Nouveautés auto", "Voiture électrique"]
    return cleaned_list


def count_html_words(html_content: str) -> int:
    """Compte le nombre de mots utiles dans un contenu HTML."""
    plain = BeautifulSoup(html_content or "", "html.parser").get_text(" ", strip=True)
    words = [w for w in re.split(r"\s+", plain) if len(w) >= 2]
    return len(words)

# --- Anti-plagiat : reformulation originale stricte (26/12/2026) --------
# Le prompt impose de ne reprendre aucune suite de plus de 6 mots de la
# source, mais une consigne ne suffit pas : un modèle peut recopier une
# phrase entière sans le signaler. Avant publication, l'article généré
# (titre + méta + corps, FAQ comprise quand il y en a une) est donc
# comparé au texte source effectivement fourni au modèle (titre source +
# résumé RSS + extrait de page récupéré) par n-grammes de mots
# normalisés (minuscules, sans accents ni ponctuation : recopier en
# changeant la casse ou les accents ne contourne pas le contrôle).
# Blocage fail-closed, après une relance de réécriture unique, si :
#   - la plus longue suite de mots commune dépasse 12 mots (une phrase
#     source recopiée ; seule une citation courte entre guillemets,
#     12 mots maximum, est exclue du contrôle) ; ou
#   - au moins 2 suites distinctes d'au moins 10 mots sont communes
#     (deux coïncidences génériques de cette longueur sont improbables) ;
#   - plus de 4 % des mots de l'article sont couverts par des
#     7-grammes présents dans la source (copie diffuse par morceaux).
# Une suite générique isolée (« les pompiers sont intervenus sur les
# lieux ») reste tolérée : les seuils visent la copie, pas les
# tournures banales ni les noms propres, dates et chiffres isolés.
# Si le texte source fourni au modèle est trop court pour juger
# (résumé RSS seul, extraction de page en échec), le contrôle est
# déclaré limité dans les logs et ne bloque pas : il porte sur ce que
# le modèle a vu, qui est la surface de copie réelle.
PLAGIAT_NGRAM_MOTS = 7
PLAGIAT_SUITE_MAX_MOTS = 12
PLAGIAT_SUITE_LONGUE_MOTS = 10
PLAGIAT_SUITES_LONGUES_MAX = 1
PLAGIAT_PART_MAX = 0.04
PLAGIAT_CITATION_MAX_MOTS = 12
PLAGIAT_SOURCE_MIN_MOTS = 30


def _tokens_comparaison(texte: str) -> list[str]:
    """Mots normalisés pour comparaison (accents/casse/ponctuation ôtés)."""
    return re.findall(r"[a-z0-9]+", normalize_text(texte or ""))


def _sans_citations_courtes(texte: str) -> str:
    """Retire les citations entre guillemets de 12 mots maximum.

    C'est la seule reprise littérale autorisée par le prompt, à
    condition d'être attribuée nommément à la personne citée. Une
    citation plus longue reste dans le texte comparé et fera dépasser
    le seuil de suite commune.
    """

    def _remplacer(match: re.Match) -> str:
        contenu = match.group(1)
        if len(_tokens_comparaison(contenu)) <= PLAGIAT_CITATION_MAX_MOTS:
            return " "
        return match.group(0)

    texte = re.sub(r"«([^»]{1,400})»", _remplacer, texte or "")
    texte = re.sub(r"[“\"]([^”\"]{1,400})[”\"]", _remplacer, texte)
    return texte


def _texte_article_comparable(html_ou_texte: str) -> str:
    """Texte comparable d'un article : sans balises, sans le bloc de
    maillage interne (« À lire aussi », titres de nos propres articles),
    sans scripts, sans citations courtes entre guillemets."""
    soup = BeautifulSoup(html_ou_texte or "", "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    for blockquote in soup.find_all("blockquote"):
        if "lire aussi" in normalize_text(blockquote.get_text(" ", strip=True)):
            blockquote.decompose()
    return _sans_citations_courtes(soup.get_text(" ", strip=True))


def _ngrammes(tokens: list[str], n: int) -> set[tuple[str, ...]]:
    if n <= 0 or len(tokens) < n:
        return set()
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def _plus_longue_suite_commune(article: list[str], source: list[str]) -> int:
    """Longueur (en mots) de la plus longue suite commune exacte."""
    borne = min(len(article), len(source))
    if not borne:
        return 0
    bas, haut = 0, borne + 1  # bas = longueur commune prouvée, haut = exclue
    while bas + 1 < haut:
        milieu = (bas + haut) // 2
        if _ngrammes(article, milieu) & _ngrammes(source, milieu):
            bas = milieu
        else:
            haut = milieu
    return bas


def _segments_communs(article: list[str], source: list[str], n: int) -> list[tuple[int, int]]:
    """Segments (début, fin exclue) de l'article présents tels quels
    dans la source, pour des suites d'au moins n mots. Deux débuts
    consécutifs prolongent le même segment ; un trou en ouvre un autre."""
    source_ngrammes = _ngrammes(source, n)
    segments: list[tuple[int, int]] = []
    debut = None
    dernier_debut = None
    for i in range(max(0, len(article) - n + 1)):
        if tuple(article[i : i + n]) not in source_ngrammes:
            continue
        if debut is None:
            debut = dernier_debut = i
        elif i == dernier_debut + 1:
            dernier_debut = i
        else:
            segments.append((debut, dernier_debut + n))
            debut = dernier_debut = i
    if debut is not None:
        segments.append((debut, dernier_debut + n))
    return segments


def evaluer_similarite_source(texte_article: str, texte_source: str) -> dict:
    """Compare l'article généré au texte source fourni au modèle.

    Retourne les métriques et le verdict : ``bloque`` vrai si un seuil
    est dépassé (voir constantes ci-dessus), ``controle_limite`` vrai
    si la source est trop courte pour juger. ``sequences`` liste les
    suites recopiées les plus longues, pour la relance de réécriture.
    """
    article = _tokens_comparaison(_texte_article_comparable(texte_article))
    source = _tokens_comparaison(texte_source)
    metriques = {
        "bloque": False,
        "controle_limite": len(source) < PLAGIAT_SOURCE_MIN_MOTS,
        "mots_article": len(article),
        "mots_source": len(source),
        "plus_longue_suite": 0,
        "suites_longues": 0,
        "part_recopiee": 0.0,
        "sequences": [],
    }
    if metriques["controle_limite"] or not article:
        return metriques

    metriques["plus_longue_suite"] = _plus_longue_suite_commune(article, source)
    metriques["suites_longues"] = len(
        _segments_communs(article, source, PLAGIAT_SUITE_LONGUE_MOTS)
    )
    source_ngrammes = _ngrammes(source, PLAGIAT_NGRAM_MOTS)
    couverts: set[int] = set()
    for i in range(max(0, len(article) - PLAGIAT_NGRAM_MOTS + 1)):
        if tuple(article[i : i + PLAGIAT_NGRAM_MOTS]) in source_ngrammes:
            couverts.update(range(i, i + PLAGIAT_NGRAM_MOTS))
    metriques["part_recopiee"] = len(couverts) / len(article) if article else 0.0
    segments = _segments_communs(article, source, PLAGIAT_NGRAM_MOTS)
    segments.sort(key=lambda s: s[1] - s[0], reverse=True)
    metriques["sequences"] = [
        " ".join(article[debut:fin]) for debut, fin in segments[:3]
    ]
    # La part recopiée n'est significative que sur un article développé ;
    # sur un texte court (FAQ seule), seules les suites comptent.
    part_bloquante = (
        len(article) >= 100 and metriques["part_recopiee"] > PLAGIAT_PART_MAX
    )
    metriques["bloque"] = bool(
        metriques["plus_longue_suite"] > PLAGIAT_SUITE_MAX_MOTS
        or metriques["suites_longues"] > PLAGIAT_SUITES_LONGUES_MAX
        or part_bloquante
    )
    return metriques


def _resume_similarite(metriques: dict) -> str:
    if metriques.get("controle_limite"):
        return (
            f"source trop courte pour juger ({metriques.get('mots_source', 0)} mots), "
            "contrôle limité au texte fourni au modèle"
        )
    return (
        f"plus longue suite commune {metriques['plus_longue_suite']} mots "
        f"(max {PLAGIAT_SUITE_MAX_MOTS}), "
        f"{metriques['suites_longues']} suite(s) d'au moins "
        f"{PLAGIAT_SUITE_LONGUE_MOTS} mots (max {PLAGIAT_SUITES_LONGUES_MAX}), "
        f"part recopiée {metriques['part_recopiee'] * 100:.1f} % "
        f"(max {PLAGIAT_PART_MAX * 100:.0f} %)"
    )


def _message_rejet_plagiat(metriques: dict) -> str:
    return (
        "Article rejeté par le contrôle anti-plagiat (fail-closed, "
        f"publication bloquée) : {_resume_similarite(metriques)}."
    )


def _consigne_relance_plagiat(metriques: dict) -> str:
    sequences = "\n".join(
        f"  - « {sequence} »" for sequence in metriques.get("sequences", [])
    )
    return (
        "\n\nIMPORTANT ANTI-PLAGIAT : ta première version a été rejetée par le "
        "contrôle automatique de similarité avec la source "
        f"({_resume_similarite(metriques)}). Suites recopiées détectées :\n"
        f"{sequences}\n"
        "Réécris l'article complet à partir des seuls faits, avec une "
        "structure et un angle différents de la source et des phrases "
        "entièrement nouvelles : aucune suite de plus de 6 mots consécutifs "
        "de la source, pas même les passages ci-dessus reformulés de près. "
        "Seule exception : une citation de 12 mots maximum entre guillemets, "
        "attribuée nommément à la personne qui l'a prononcée. Garde la "
        "longueur demandée sans inventer aucun fait."
    )


def ensure_seo_structure_and_keyword(
    html_content: str,
    focus_keyword: str,
    meta_description: str,
    site_url: str,
    recent_posts: list[dict],
) -> str:
    """Vérifie/renforce la présence du mot-clé principal dans l'intro, les H2 et le maillage interne."""
    content = (html_content or "").strip()
    kw = (focus_keyword or "").strip()
    kw_norm = normalize_text(kw)
    body_norm = normalize_text(BeautifulSoup(content, "html.parser").get_text(" ", strip=True))

    if kw and kw_norm and kw_norm not in body_norm:
        intro_boost = f"<p><strong>{kw} :</strong> {meta_description}</p>"
        content = f"{intro_boost}\n{content}"

    if kw and "<h2" not in content.lower():
        content = f"{content}\n<h2>Ce qu'il faut retenir sur {kw}</h2>\n<p>{meta_description}</p>"

    # Maillage interne au MILIEU de l'article, pas en fin.
    existing = re.search(r"<blockquote>\s*<em>\s*À lire aussi.*?</blockquote>", content, flags=re.IGNORECASE | re.DOTALL)
    if existing:
        block = existing.group(0)
        content = (content[: existing.start()] + content[existing.end():]).strip()
    elif recent_posts:
        chosen = recent_posts[0]
        block = (
            f'<blockquote><em>À lire aussi : <a href="{chosen["link"]}">{chosen["title"]}</a></em></blockquote>'
        )
    else:
        block = (
            f'<blockquote><em>À lire aussi : <a href="{site_url}">Toute l’actualité automobile sur AutoDetails</a></em></blockquote>'
        )
    content = insert_block_middle(content, block)

    return content


def insert_block_middle(content: str, block: str) -> str:
    """Insère un bloc HTML au milieu du contenu, après le paragraphe
    le plus proche de la moitié (jamais après le dernier paragraphe
    s'il y en a au moins 3). Sans paragraphe identifiable, le bloc
    est ajouté à la fin."""
    positions = [m.end() for m in re.finditer(r"</p>", content, flags=re.IGNORECASE)]
    if len(positions) < 3:
        return f"{content}\n{block}".strip()
    target = len(content) // 2
    cut = min(positions[:-1], key=lambda pos: abs(pos - target))
    return f"{content[:cut]}\n{block}\n{content[cut:]}".strip()


def build_news_article_schema(
    title: str,
    description: str,
    article_url: str,
    site_url: str,
    section: str,
    keywords: list[str],
    image_url: str = "",
) -> str:
    """Génère un balisage JSON-LD NewsArticle riche pour l'indexation."""
    now_iso = datetime.now(timezone.utc).isoformat()
    schema_obj: dict = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": title,
        "description": description,
        "articleSection": section,
        "keywords": ", ".join(keywords[:5]),
        "inLanguage": "fr-FR",
        "datePublished": now_iso,
        "dateModified": now_iso,
        "mainEntityOfPage": {
            "@type": "WebPage",
            "@id": article_url,
        },
        "publisher": {
            "@type": "NewsMediaOrganization",
            "name": "AutoDetails",
            "url": site_url,
        },
    }
    if image_url:
        schema_obj["image"] = [image_url]
    return f'<script type="application/ld+json">{json.dumps(schema_obj, ensure_ascii=False)}</script>'


# ---------------------------------------------------------------------------
# Enrichissement SEO : maillage interne renforcé + FAQ structurée
# ---------------------------------------------------------------------------
# État mesuré le 20/12/2026 : chaque article ne porte qu'un seul lien
# interne (blockquote « À lire aussi » du LLM) et aucune FAQ. Le bloc
# ci-dessous est construit par le code (déterministe) : 3 liens vers des
# articles de la même rubrique d'abord, puis une FAQ de 3 questions
# rédigée par le LLM à partir des seuls faits de l'article, avec son
# balisage FAQPage. Le marqueur rend l'enrichissement idempotent et
# permet le rattrapage borné des articles déjà publiés.
SEO_ENRICH_MARKER = "<!-- autodetails-seo-v2 -->"


def select_related_posts(
    posts: list[dict],
    category_id: int | None = None,
    exclude_id: int | None = None,
    exclude_link: str = "",
    limit: int = 3,
) -> list[dict]:
    """Choisit les articles liés : même rubrique d'abord, ordre donné conservé."""
    usable = [
        p for p in posts
        if p.get("title") and p.get("link")
        and p.get("id") != exclude_id
        and p.get("link") != exclude_link
    ]
    same_cat = [p for p in usable if category_id and category_id in (p.get("categories") or [])]
    others = [p for p in usable if p not in same_cat]
    return (same_cat + others)[:limit]


def build_internal_links_block(related: list[dict], guides: list[dict] | None = None) -> str:
    """Bloc « À lire aussi » déterministe (titres échappés, liens absolus).

    Les guides pièces pertinents (détectés par mots-clés du sujet) sont
    ajoutés en fin de bloc : ils reçoivent ainsi des liens internes dès
    la publication, avant même l'activation de l'affiliation."""
    items = [
        f'<li><a href="{_html.escape(str(p["link"]), quote=True)}">'
        f'{_html.escape(str(p["title"]))}</a></li>'
        for p in related
    ]
    for g in guides or []:
        items.append(
            f'<li><a href="{_html.escape(str(g["url"]), quote=True)}">'
            f'Guide : {_html.escape(str(g["label"]))} — bien choisir et comparer les prix</a></li>'
        )
    if not items:
        return ""
    return "<h2>À lire aussi</h2>\n<ul>\n" + "\n".join(items) + "\n</ul>"


# Pages guides pièces publiées le 20/12/2026 (freinage 96, batteries 98,
# filtration 100, essuie-glaces 102, amortisseurs 104). Mots-clés en
# forme normalisée (sans accents), appariés par jeton entier.
PARTS_GUIDES = [
    {"slug": "freinage", "label": "Freinage",
     "keywords": {"frein", "freins", "freinage", "plaquette", "plaquettes", "etrier", "etriers"}},
    {"slug": "batteries", "label": "Batteries",
     "keywords": {"batterie", "batteries", "accumulateur", "accumulateurs"}},
    {"slug": "filtration", "label": "Filtration",
     "keywords": {"filtre", "filtres", "filtration", "habitacle"}},
    {"slug": "essuie-glaces", "label": "Essuie-glaces",
     "keywords": {"essuie", "balai", "balais", "glaces"}},
    {"slug": "amortisseurs", "label": "Amortisseurs",
     "keywords": {"amortisseur", "amortisseurs", "suspension", "suspensions", "coupelle", "coupelles"}},
]


def detect_parts_guides(text: str, max_guides: int = 2) -> list[dict]:
    """Guides pièces pertinents pour un texte (titre + contenu).

    Appariement par jeton entier sur texte normalisé : « batterie »
    dans un article VE renvoie au guide Batteries. Au plus 2 guides,
    dans l'ordre de PARTS_GUIDES."""
    tokens = set(re.split(r"[^a-z0-9]+", normalize_text(text or "")))
    out = []
    for guide in PARTS_GUIDES:
        if tokens & guide["keywords"]:
            out.append({
                "slug": guide["slug"],
                "label": guide["label"],
                "url": f"https://www.autodetails.fr/{guide['slug']}/",
            })
        if len(out) >= max_guides:
            break
    return out


GUIDES_MARKER = "<!-- autodetails-guides-v1 -->"


def build_guides_block(guides: list[dict]) -> str:
    if not guides:
        return ""
    items = "\n".join(
        f'<li><a href="{_html.escape(str(g["url"]), quote=True)}">'
        f'Guide : {_html.escape(str(g["label"]))} — bien choisir et comparer les prix</a></li>'
        for g in guides
    )
    return f"{GUIDES_MARKER}\n<h2>Nos guides entretien</h2>\n<ul>\n{items}\n</ul>"


def sanitize_faq(raw: object) -> list[dict]:
    """Ne garde que des Q/R propres : question en « ? », réponse 15-80 mots."""
    out: list[dict] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        q = re.sub(r"\s+", " ", str(item.get("q") or item.get("question") or "")).strip()
        a = re.sub(r"\s+", " ", str(item.get("a") or item.get("reponse") or item.get("answer") or "")).strip()
        if not q.endswith("?") or not a:
            continue
        words = len(a.split())
        if words < 15 or words > 80:
            continue
        key = normalize_text(q)
        if key in seen:
            continue
        seen.add(key)
        out.append({"q": q, "a": a})
        if len(out) >= 3:
            break
    return out


def build_faq_block(faq: list[dict]) -> str:
    """Section FAQ visible + balisage FAQPage JSON-LD."""
    if not faq:
        return ""
    parts = ["<h2>Questions fréquentes</h2>"]
    for item in faq:
        parts.append(f"<h3>{_html.escape(item['q'])}</h3>")
        parts.append(f"<p>{_html.escape(item['a'])}</p>")
    schema_obj = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["q"],
                "acceptedAnswer": {"@type": "Answer", "text": item["a"]},
            }
            for item in faq
        ],
    }
    parts.append(
        f'<script type="application/ld+json">{json.dumps(schema_obj, ensure_ascii=False)}</script>'
    )
    return "\n".join(parts)


MERCHANT_DOMAINS = ("auto-doc.fr","autodoc.","ebay.","amazon.","oscaro.","mister-auto.","carter-cash.","norauto.","feuvert.","euromaster.","speedy.","midas.")
AFFILIATE_MARKERS = ("admitad","zanox","dorinebeaumont","campid=","partnernetwork","awin","tradedoubler","effiliation")

def enforce_affiliate_links(html_text: str) -> str:
    """Sélecteur/guides/articles: pièce = affiliation trackée uniquement.
    Lien marchand non affilié -> texte seul. Lien affilié -> sponsored."""
    if not html_text:
        return html_text
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html_text, "html.parser")
    except Exception:
        return html_text
    changed=False
    for a in soup.find_all("a", href=True):
        href=str(a.get("href") or "")
        low=href.lower()
        is_merchant=any(d in low for d in MERCHANT_DOMAINS)
        is_affiliate=any(m in low for m in AFFILIATE_MARKERS)
        if is_merchant and not is_affiliate:
            a.unwrap(); changed=True
        elif is_affiliate:
            a["rel"]="sponsored nofollow noopener"; a["target"]="_blank"; changed=True
    return str(soup) if changed else html_text


def enrich_article_html(
    html_content: str,
    related: list[dict],
    faq: list[dict],
    guides: list[dict] | None = None,
) -> str:
    """Ajoute les liens internes au milieu de l'article et la FAQ en
    fin d'article, une seule fois (marqueur d'idempotence)."""
    content = enforce_affiliate_links((html_content or "").strip())
    if SEO_ENRICH_MARKER in content:
        return content
    links_block = build_internal_links_block(related, guides)
    faq_block = build_faq_block(faq)
    if not links_block and not faq_block:
        return content
    if links_block:
        content = insert_block_middle(content, links_block)
    tail = "\n".join(b for b in (SEO_ENRICH_MARKER, faq_block) if b)
    return f"{content}\n{tail}"


def generate_faq_for_article(title: str, article_text: str) -> list[dict]:
    """FAQ de 3 questions rédigée par le LLM depuis les faits de l'article."""
    text = re.sub(r"\s+", " ", article_text or "").strip()[:3000]
    if not text:
        return []
    prompt = f"""
    Tu es rédacteur SEO pour AutoDetails (magazine automobile). À partir de
    l'article suivant, rédige exactement 3 questions fréquentes qu'un
    automobiliste se poserait, avec des réponses de 25 à 55 mots.

    Titre : {title}
    Article : {text}

    Règles strictes :
    - Appuie-toi UNIQUEMENT sur les faits présents dans l'article : aucun
      prix, aucune autonomie, aucune date, aucun chiffre inventé. Si
      l'article ne répond pas à une question, ne la pose pas.
    - Questions naturelles terminées par « ? », réponses en phrases complètes.
    - Reformule entièrement avec tes propres phrases : aucune suite de
      plus de 6 mots consécutifs reprise de l'article ci-dessus.
    - Réponds UNIQUEMENT par un objet JSON strict :
      {{"faq": [{{"q": "Question ?", "a": "Réponse."}}]}}
    """
    try:
        return sanitize_faq(extract_json_object(call_llm_json(prompt)).get("faq"))
    except Exception as exc:
        print(f"    [FAQ] Génération impossible : {exc}")
        return []


def extract_json_object(raw_content: str) -> dict:
    """Extrait un objet JSON de manière fiable même entouré de fences Markdown."""
    if not raw_content or not isinstance(raw_content, str):
        raise ValueError("Réponse LLM vide ou non textuelle.")

    cleaned = raw_content.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start_idx = cleaned.find("{")
    if start_idx != -1:
        decoder = json.JSONDecoder()
        parsed, _ = decoder.raw_decode(cleaned[start_idx:])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("Impossible d'extraire un objet JSON valide depuis la réponse du modèle.")


# Modèles Groq self-serve en production (déc. 2026) : les Llama
# llama-3.1-8b-instant / llama-3.3-70b-versatile sont passés « enterprise »
# le 16/08/2026 (404 sur les comptes gratuits/développeur, constaté le
# 17/12/2026). La liste est revérifiée à chaque run via GET /v1/models :
# un modèle retiré disparaît tout seul de la chaîne au lieu de produire
# des 404 en boucle.
GROQ_PREFERRED_MODELS = ("openai/gpt-oss-120b", "openai/gpt-oss-20b")
_groq_models_cache: list[str] | None = None


def groq_models_to_try(groq_key: str) -> list[str]:
    """Modèles Groq réellement disponibles pour cette clé, par préférence."""
    global _groq_models_cache
    if _groq_models_cache is not None:
        return _groq_models_cache
    models = list(GROQ_PREFERRED_MODELS)
    try:
        res = requests.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {groq_key}"},
            timeout=15,
        )
        if res.status_code == 200:
            available = {
                str(m.get("id"))
                for m in (res.json().get("data") or [])
                if isinstance(m, dict) and m.get("id")
            }
            known = [m for m in GROQ_PREFERRED_MODELS if m in available]
            if known:
                models = known
            print(f"    [Groq] Modèles disponibles pour la clé : {', '.join(models)}")
        else:
            print(f"    [Groq] Liste des modèles illisible ({res.status_code}), liste préférée utilisée.")
    except Exception as exc:
        print(f"    [Groq] Liste des modèles injoignable ({exc}), liste préférée utilisée.")
    _groq_models_cache = models
    return models


def call_llm_json(prompt: str) -> str:
    """Appelle OpenRouter en priorité, puis Groq en secours rapide (clés via BrainBot)."""
    openrouter_key = request_key_from_orchestrator("openrouter", OPENROUTER_API_KEY)
    groq_key = request_key_from_orchestrator("groq", GROQ_API_KEY)

    providers = []
    if openrouter_key:
        # Le routeur « openrouter/free » renvoie parfois un contenu vide :
        # une seconde tentative suffit en général, Groq reste le filet.
        for attempt in (1, 2):
            providers.append({
                "name": "OpenRouter" if attempt == 1 else "OpenRouter (2e tentative)",
                "url": "https://openrouter.ai/api/v1/chat/completions",
                "api_key": openrouter_key,
                "model": "openrouter/free",
                "json_mode": True,
            })
    if groq_key:
        for groq_model in groq_models_to_try(groq_key):
            providers.append({
                "name": f"Groq ({groq_model})",
                "url": "https://api.groq.com/openai/v1/chat/completions",
                "api_key": groq_key,
                "model": groq_model,
                # gpt-oss rejette response_format json_object (400 constaté
                # le 17/12/2026) : extract_json_object sait lire le JSON
                # libre, on ne force donc pas le mode JSON sur Groq.
                "json_mode": False,
            })

    if not providers:
        raise RuntimeError("Aucune clé LLM disponible (BrainBot ni variables d'env).")

    last_error = None
    for provider in providers:
        try:
            headers = {
                "Authorization": f"Bearer {provider['api_key']}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": provider["model"],
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.45,
            }
            if provider.get("json_mode"):
                payload["response_format"] = {"type": "json_object"}
            response = requests.post(
                provider["url"],
                headers=headers,
                json=payload,
                timeout=35,
            )
            if response.status_code != 200:
                detail = (response.text or "")[:180].replace("\n", " ")
                raise RuntimeError(f"HTTP {response.status_code} : {detail}")
            data = response.json()
            choices = data.get("choices") or []
            if not choices:
                raise ValueError(f"Réponse {provider['name']} sans choix : {data}")
            content = choices[0].get("message", {}).get("content", "")
            if content:
                return content
            raise ValueError(f"Réponse {provider['name']} vide.")
        except Exception as exc:
            last_error = exc
            print(f"    [Avertissement LLM {provider['name']}] Échec : {exc}")

    raise RuntimeError(f"Tous les fournisseurs LLM ont échoué : {last_error}")


def resolve_candidate_url(raw_link: str) -> str:
    """Tente d'extraire une URL directe si un paramètre de redirection est présent."""
    if not raw_link:
        return ""
    parsed = urlparse(raw_link)
    qs = parse_qs(parsed.query)
    for key in ("url", "u", "q"):
        if key in qs and qs[key]:
            candidate = unquote(qs[key][0])
            if candidate.startswith("http"):
                return candidate
    return raw_link


def _extract_paragraphs_from_html(html_text: str) -> list[str]:
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "noscript", "form"]):
        tag.decompose()
    container = soup.find("article") or soup.find("main") or soup.body
    if not container:
        return []
    paragraphs = [
        re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
        for p in container.find_all("p")
    ]
    return [p for p in paragraphs if len(p) >= 45]


def fetch_article_context(link: str, fallback_summary: str) -> str:
    """Récupère un extrait de texte de la page source (y compris après redirection Google News)."""
    target_url = resolve_candidate_url(link)
    if not target_url:
        return fallback_summary

    try:
        resp = requests.get(target_url, headers=HEADERS_RSS, timeout=10, allow_redirects=True)
        resp.raise_for_status()

        if "news.google.com" in resp.url:
            soup_gn = BeautifulSoup(resp.text, "html.parser")
            for a_tag in soup_gn.find_all("a", href=True):
                href = a_tag["href"]
                if href.startswith("http") and "google." not in href:
                    resp = requests.get(href, headers=HEADERS_RSS, timeout=10, allow_redirects=True)
                    resp.raise_for_status()
                    break

        if "news.google.com" in resp.url:
            return fallback_summary

        meaningful = _extract_paragraphs_from_html(resp.text)
        if not meaningful:
            return fallback_summary

        extracted = "\n".join(meaningful[:16])[:4500]
        return f"{fallback_summary}\n\nExtrait du contexte source :\n{extracted}".strip()
    except Exception:
        return fallback_summary


def detect_category_slug(title: str, summary: str) -> str:
    """Design 2027 si design/intérieur domine, sinon Actualité.

    Rappels véhicules/pièces et salons restent en Actualité même si un
    mot design apparaît incidemment.
    """
    norm = normalize_text(f"{title} {summary}")
    if any(kw in norm for kw in ("rappel", "salon", "mondial de l'auto")):
        return "actualite"
    design_hits = sum(1 for kw in DESIGN_KEYWORDS if kw in norm)
    if design_hits >= 2:
        return "design-2027"
    if design_hits == 1 and any(kw in norm for kw in ("concept", "habitacle", "interieur", "restylage")):
        return "design-2027"
    return DEFAULT_CATEGORY_SLUG


def score_entry_importance(title: str, summary: str) -> int:
    """Attribue un score d'importance éditoriale automobile."""
    norm = normalize_text(f"{title} {summary}")
    score = 0
    for kw, pts in HIGH_IMPORTANCE_KEYWORDS.items():
        if kw in norm:
            score += pts
    for kw, pts in LOW_IMPORTANCE_KEYWORDS.items():
        if kw in norm:
            score += pts
    if len(summary) > 160:
        score += 1
    return score


def source_name_from_entry(entry, feed_url: str) -> str:
    """Nom du média source pour l'attribution (champ source RSS ou domaine)."""
    source = entry.get("source") if hasattr(entry, "get") else None
    if isinstance(source, dict):
        title = str(source.get("title") or "").strip()
        if title:
            return title
    link = str(entry.get("link", "") or "")
    host = urlparse(link).netloc or urlparse(feed_url).netloc
    return host.replace("www.", "") or "source"


def build_source_attribution(source_name: str, source_url: str) -> str:
    """Bloc d'attribution de la source, ajouté à chaque article publié."""
    safe_name = BeautifulSoup(source_name or "source", "html.parser").get_text().strip() or "source"
    safe_url = (source_url or "").strip()
    if safe_url.startswith("http"):
        return (
            f'<p><em>Source : <a href="{safe_url}" rel="nofollow noopener" '
            f'target="_blank">{safe_name}</a></em></p>'
        )
    return f"<p><em>Source : {safe_name}</em></p>"


# Slugs des articles déjà publiés (remplis par get_already_published_titles) :
# un slug déjà pris signifie que WordPress créerait un « -2 », donc un doublon.
PUBLISHED_SLUGS: set[str] = set()


def get_already_published_titles() -> list[str]:
    titles: list[str] = []
    PUBLISHED_SLUGS.clear()
    try:
        for page in (1, 2):
            res = requests.get(
                f"{WP_URL}/wp-json/wp/v2/posts",
                params={"per_page": 100, "page": page, "status": "any"},
                auth=WP_AUTH,
                headers=HEADERS_WP,
                timeout=15,
            )
            if res.status_code == 200:
                batch = res.json()
                if not isinstance(batch, list) or not batch:
                    break
                for post in batch:
                    if isinstance(post, dict):
                        t = normalize_text(
                            BeautifulSoup(post.get("title", {}).get("rendered", ""), "html.parser").get_text()
                        )
                        if t:
                            titles.append(t)
                        slug = str(post.get("slug") or "").strip()
                        if slug:
                            PUBLISHED_SLUGS.add(slug)
                if len(batch) < 100:
                    break
            else:
                if page == 1:
                    print(f"    [Avertissement WP Titres] Statut {res.status_code}")
                break
    except Exception as e:
        print(f"    [Erreur WP Titres] {e}")
    return titles


def get_recent_posts_for_internal_linking() -> list[dict]:
    """Récupère les derniers articles publiés pour le maillage interne."""
    try:
        res = requests.get(
            f"{WP_URL}/wp-json/wp/v2/posts",
            params={"per_page": 20, "status": "publish"},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if res.status_code == 200:
            posts = []
            for p in res.json():
                clean_title = BeautifulSoup(
                    p.get("title", {}).get("rendered", ""), "html.parser"
                ).get_text().strip()
                link = p.get("link", "")
                if clean_title and link:
                    posts.append({
                        "id": p.get("id"),
                        "title": clean_title,
                        "link": link,
                        "categories": p.get("categories") or [],
                    })
            return posts
    except Exception as e:
        print(f"    [Erreur Maillage Interne] {e}")
    return []


def get_or_create_category(category_slug: str) -> int | None:
    """Résout l'ID WordPress d'une rubrique par slug (créée si absente).

    Renvoie None si la rubrique est introuvable et non créable : l'article
    concerné est alors sauté plutôt que publié dans « Uncategorized ».
    """
    cfg = CATEGORIES.get(category_slug)
    if cfg is None:
        return None
    try:
        res = requests.get(
            f"{WP_URL}/wp-json/wp/v2/categories",
            params={"slug": category_slug, "per_page": 5},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if res.status_code == 200:
            for cat in res.json():
                if str(cat.get("slug", "")) == category_slug:
                    return int(cat["id"])

        create_res = requests.post(
            f"{WP_URL}/wp-json/wp/v2/categories",
            json={"name": cfg["name"], "slug": category_slug},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if create_res.status_code == 201:
            return int(create_res.json()["id"])
        print(f"    [Erreur Catégorie] Création '{category_slug}' refusée ({create_res.status_code}).")
    except Exception as e:
        print(f"    [Erreur Catégorie] {e}")
    return None


def get_or_create_tag(tag_name: str) -> int | None:
    cleaned_tag = tag_name.strip()
    if not cleaned_tag:
        return None
    try:
        res = requests.get(
            f"{WP_URL}/wp-json/wp/v2/tags",
            params={"search": cleaned_tag, "per_page": 20},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if res.status_code == 200:
            for tag in res.json():
                if normalize_text(tag.get("name", "")) == normalize_text(cleaned_tag):
                    return tag["id"]

        create_res = requests.post(
            f"{WP_URL}/wp-json/wp/v2/tags",
            json={"name": cleaned_tag},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=15,
        )
        if create_res.status_code == 201:
            return create_res.json()["id"]
    except Exception as e:
        print(f"    [Erreur Tag '{cleaned_tag}'] {e}")
    return None


def notify_indexnow(post_url: str) -> tuple[bool, str]:
    """Notifie l'API IndexNow et renvoie (succès, raison).

    La clé vient d'abord de l'environnement (secret GitHub INDEXNOW_KEY), sinon
    de brainbot. Le fichier de clé est vérifié avant l'envoi : sans lui,
    IndexNow rejette la soumission. Chaque échec a une raison explicite qui
    remonte dans le rapport brainbot — jamais de « géré côté plugin » rassurant
    sans preuve.
    """
    if not post_url:
        return False, "url_absente"

    indexnow_key = INDEXNOW_KEY or request_key_from_orchestrator("indexnow", "")
    if not indexnow_key:
        print("    [IndexNow] Aucune clé (ni INDEXNOW_KEY ni brainbot) : soumission non tentée.")
        return False, "cle_absente"

    parsed = urlparse(post_url)
    host = parsed.netloc
    if not host:
        return False, "url_invalide"

    key_location = (INDEXNOW_KEY_LOCATION or "").strip() or f"{parsed.scheme or 'https'}://{host}/{indexnow_key}.txt"

    try:
        key_res = requests.get(key_location, headers=HEADERS_WP, timeout=15)
        if key_res.status_code != 200 or indexnow_key not in key_res.text:
            print(
                f"    [IndexNow] Fichier de clé introuvable ou incohérent : {key_location} "
                f"(HTTP {key_res.status_code})"
            )
            return False, "fichier_cle_introuvable"
    except Exception as e:
        print(f"    [IndexNow] Vérification du fichier de clé impossible : {e}")
        return False, "fichier_cle_introuvable"

    payload = {
        "host": host,
        "key": indexnow_key,
        "keyLocation": key_location,
        "urlList": [post_url],
    }

    try:
        res = requests.post(
            "https://api.indexnow.org/indexnow",
            json=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=15,
        )
        if res.status_code in (200, 202):
            print(f"    [IndexNow OK ({res.status_code})] URL soumise : {post_url}")
            return True, "ok"
        print(f"    [Avertissement IndexNow {res.status_code}] {res.text[:200]}")
        return False, f"http_{res.status_code}"
    except Exception as e:
        print(f"    [Erreur IndexNow] {e}")
        return False, "erreur_reseau"


def rewrite_article_seo(
    title: str,
    summary: str,
    site_url: str,
    recent_posts: list[dict],
    category_slug: str = DEFAULT_CATEGORY_SLUG,
) -> dict:
    category_name = CATEGORIES.get(category_slug, CATEGORIES[DEFAULT_CATEGORY_SLUG])["name"]
    category_guidance = (
        "Rubrique Design 2027 : centre l'article sur le nouveau design extérieur/intérieur, "
        "les matériaux, l'habitacle et ce qui change visuellement ; photo = intérieur ou concept."
        if category_slug == "design-2027" else
        "Rubrique Actualité : faits, rappels véhicules/pièces, salons, lancements ; "
        "pour un rappel, précise modèles concernés, risque et démarche uniquement si la source le dit."
    )

    if recent_posts:
        posts_list_str = "\n".join(
            [f'- Titre : "{p["title"]}" | Lien : {p["link"]}' for p in recent_posts]
        )
        linking_instructions = f"""
    - MAILLAGE INTERNE EN CITATION & ITALIQUE OBLIGATOIRE : Insère obligatoirement dans le contenu HTML un bloc de citation <blockquote> avec le texte et le lien en ITALIQUE (balise <em>) mettant en avant un article connexe parmi cette liste :
    {posts_list_str}
    Format attendu : <blockquote><em>À lire aussi : <a href="URL_DE_L_ARTICLE">Titre exact de l'article</a></em></blockquote>
    """
    else:
        linking_instructions = f"""
    - MAILLAGE INTERNE EN CITATION & ITALIQUE OBLIGATOIRE : Insère un bloc de citation <blockquote><em>À lire aussi : <a href="{site_url}">Toute l’actualité automobile sur AutoDetails</a></em></blockquote>.
    """

    editorial_role = (
        "Tu es journaliste automobile et rédacteur SEO senior pour AutoDetails, magazine en ligne "
        "consacré à l’actualité automobile, aux rappels, aux salons, au design 2027, aux accessoires et aux guides d’entretien simples. "
        "Rédige des phrases naturelles, fluides et grammaticalement complètes (jamais de suite de "
        "mots-clés sans verbe), explique clairement de quel modèle ou de quelle technologie il "
        "s'agit, ce qui change par rapport à l'existant, et ce que cela implique pour les "
        "automobilistes. Réécris entièrement avec tes propres phrases : ne copie aucune phrase "
        "du texte source."
    )

    prompt = f"""
    {editorial_role}
    À partir des informations suivantes :
    Titre source : {title}
    Éléments d'information : {summary}

    Rédige un article automobile original, clair, utile, factuel et optimisé pour le référencement naturel (SEO et plugin SureRank).

    Règles éditoriales et SEO strictes :
    - TITRE SEO <= 58 CARACTÈRES : "titre_seo" doit faire entre 42 et 58 caractères (espaces compris, strictement sous 60 caractères). Écris un vrai titre de presse lisible et naturel avec un verbe ou une formulation claire, le modèle et le sujet concernés. INTERDICTION d'accoler des mots-clés bruts. Pas de point final, pas de guillemets.
    - SLUG SEO : "slug_url" court (3 à 5 mots séparés par des tirets), clair, en minuscules sans accents, reflétant le titre SEO.
    - MÉTA-DESCRIPTION : "meta_description" entre 135 et 155 caractères, rédigée en une ou deux phrases naturelles qui résument l'enjeu de l'article, sans suite de mots-clés collés.
    - FIABILITÉ FACTUELLE : Appuie-toi uniquement sur les faits présents dans le contexte fourni. N'invente aucun prix, aucune autonomie, aucune date de lancement ni aucune caractéristique technique absente du texte source ; si un détail n'est pas précisé, explique le contexte général sans inventer de chiffres.
    - ORIGINALITÉ STRICTE (ANTI-PLAGIAT) : les éléments d'information ci-dessus sont une matière première factuelle, pas un texte à réécrire phrase par phrase. Procède en deux temps : d'abord extrais les faits (qui, quoi, où, quand, chiffres, suites connues), ensuite rédige un article nouveau, avec ta propre structure et ton propre angle : ordre des informations différent de celui de la source, phrases entièrement nouvelles, vocabulaire et tournures personnels. INTERDICTION de reprendre une suite de plus de 6 mots consécutifs du titre source ou du texte source, même en changeant un ou deux mots, même en inversant deux propositions, même en gardant la phrase et en remplaçant des synonymes. Les noms propres, lieux, dates et chiffres peuvent être repris isolément, jamais dans la phrase qui les entourait dans la source. Ne reprends ni le titre source (ton titre SEO doit être formulé différemment), ni le chapô source, ni l'ordre de ses paragraphes. Seule exception : une citation courte, 12 mots maximum, entre guillemets « », attribuée nommément à la personne qui l'a prononcée (exemple : « ... », a déclaré le directeur de la marque) ; si la source ne nomme pas qui parle, aucune citation. Un contrôle automatique compare ton article à la source avant publication : toute suite recopiée trop longue ou part recopiée trop élevée bloque la publication.
    - STRUCTURE HTML PROPRE :
      1. Un chapô <p><strong>...</strong></p> intégrant le mot-clé principal dès les premiers mots et répondant clairement aux faits essentiels (Quel modèle, Quoi de neuf, Quand, Pour qui).
      2. Une synthèse <h2>L'essentiel à retenir</h2> suivie d'une liste <ul> de 3 à 4 points clés complets et informatifs.
      3. Au moins trois sous-titres <h2> rédigés comme de vrais titres de section (jamais de simples mots-clés), suivis de paragraphes <p> aérés et complets (sans attributs style inline).
    - MOTS-CLÉS SEO : Fournis 4 à 5 expressions courtes et naturelles ("mots_cles_seo"), le premier étant le mot-clé principal (2 à 4 mots ciblés, par exemple le nom du modèle).
    - LONGUEUR : Rédige un article développé et substantiel d'environ 500 à 700 mots utiles (minimum {MIN_ARTICLE_WORDS} mots).

    - FAQ : Ajoute une clé "faq" : exactement 3 questions fréquentes qu'un automobiliste se poserait sur ce sujet, terminées par « ? », avec des réponses de 25 à 55 mots appuyées UNIQUEMENT sur les faits du texte source (aucun chiffre inventé ; si le texte ne répond pas, ne pose pas la question).

    {category_guidance}
    Maillage commercial seulement si pertinent : accessoires auto et guides d’entretien. Tout lien marchand/pièce doit être un lien d’affiliation tracké (Admitad/eBay Partner) avec rel="sponsored nofollow noopener" ; aucun lien marchand direct non affilié, aucun lien inventé. À défaut de lien tracké, lier uniquement la page interne accessoires/guides.

    {linking_instructions}

    - Réponds UNIQUEMENT sous forme d'un objet JSON strict valide contenant exactement ces clés :
      "titre_seo": "Titre SEO naturel de 42 à 58 caractères maximum",
      "slug_url": "url-courte-optimisee",
      "meta_description": "Méta-description naturelle de 135 à 155 caractères",
      "mots_cles_seo": ["Mot-clé principal", "Marque ou modèle", "Rubrique", "Sujet précis"],
      "contenu_html": "Corps complet de l'article en HTML propre",
      "faq": [{{"q": "Question ?", "a": "Réponse."}}],
      "mot_cle_photo": "2 mots-clés simples en anglais pour Unsplash",
      "nom_categorie": "{category_name}"
    """

    content_str = call_llm_json(prompt)
    article = extract_json_object(content_str)
    # Un article trop court perdait le candidat (2 sujets Design écartés le
    # 17/12/2026) : une seconde rédaction, explicitement plus développée,
    # avant d'abandonner le sujet.
    first_body = str(article.get("contenu_html") or "")
    if first_body and count_html_words(first_body) < MIN_ARTICLE_WORDS:
        retry_prompt = (
            prompt
            + "\n\nIMPORTANT : ta première rédaction était trop courte "
            f"({count_html_words(first_body)} mots, minimum {MIN_ARTICLE_WORDS}). "
            "Réécris l'article en le développant nettement : vise 650 à 750 mots, "
            "avec des paragraphes complets sous chaque sous-titre, sans inventer de faits."
        )
        try:
            retry_article = extract_json_object(call_llm_json(retry_prompt))
            if count_html_words(str(retry_article.get("contenu_html") or "")) > count_html_words(first_body):
                article = retry_article
        except Exception as exc:
            print(f"    [Rédaction] Seconde tentative impossible : {exc}")

    if not article.get("titre_seo") or not article.get("contenu_html"):
        raise ValueError("Champs obligatoires manquants ('titre_seo' ou 'contenu_html').")

    # Contrôle anti-plagiat avant enrichissement, image et publication :
    # titre, méta, corps et FAQ comparés au texte source fourni au
    # modèle. Une relance de réécriture unique ; si elle échoue ou si
    # la seconde version copie encore, rejet fail-closed (le candidat
    # suivant prend la place, rien n'est publié).
    def _texte_brut(candidat: dict) -> str:
        faq_brute = candidat.get("faq") if isinstance(candidat.get("faq"), list) else []
        faq_texte = " ".join(
            f"{item.get('q', '')} {item.get('a', '')}"
            for item in faq_brute
            if isinstance(item, dict)
        )
        return (
            f"{candidat.get('titre_seo', '')}\n{candidat.get('meta_description', '')}\n"
            f"{candidat.get('contenu_html', '')}\n{faq_texte}"
        )

    similarite = evaluer_similarite_source(_texte_brut(article), f"{title}\n{summary}")
    print(f"    [Anti-plagiat] {_resume_similarite(similarite)}.")
    if similarite["bloque"]:
        print("    [Anti-plagiat] Relance de réécriture unique.")
        try:
            relance = extract_json_object(
                call_llm_json(prompt + _consigne_relance_plagiat(similarite))
            )
        except Exception as exc:
            raise ValueError(
                _message_rejet_plagiat(similarite)
                + f" Relance de réécriture impossible : {exc}"
            ) from exc
        if relance.get("titre_seo") and relance.get("contenu_html"):
            article = relance
            similarite = evaluer_similarite_source(
                _texte_brut(article), f"{title}\n{summary}"
            )
            print(f"    [Anti-plagiat] Après relance : {_resume_similarite(similarite)}.")
        if similarite["bloque"]:
            raise ValueError(_message_rejet_plagiat(similarite))

    seo_title = format_seo_title(str(article["titre_seo"]), TARGET_TITLE_MAX)
    if not seo_title:
        seo_title = format_seo_title(title, TARGET_TITLE_MAX)

    # La rubrique est celle du candidat (source thématique ou détection),
    # jamais un choix libre du LLM.
    cat_name = category_name

    tags = sanitize_tags(article.get("mots_cles_seo"))
    focus_keyword = tags[0]

    slug_source = str(article.get("slug_url") or seo_title or focus_keyword)
    slug_url = (
        re.sub(r"[^a-z0-9-]+", "-", normalize_text(slug_source)).strip("-")[:55]
        or "actualite-automobile"
    )

    meta_desc = format_meta_description(
        str(article.get("meta_description") or ""),
        focus_keyword or seo_title,
        MAX_META_LEN,
    )

    body_html = ensure_seo_structure_and_keyword(
        str(article["contenu_html"]),
        focus_keyword,
        meta_desc,
        site_url,
        recent_posts,
    )
    # Enrichissement déterministe : 3 liens internes (même rubrique
    # d'abord quand l'ID WordPress est connu des articles récents) et
    # FAQ structurée, ajoutés par le code plutôt que laissés au LLM.
    faq = sanitize_faq(article.get("faq"))
    if not faq:
        faq = generate_faq_for_article(
            seo_title,
            BeautifulSoup(body_html, "html.parser").get_text(" ", strip=True),
        )
    if faq:
        faq_similarite = evaluer_similarite_source(
            " ".join(f"{item['q']} {item['a']}" for item in faq),
            f"{title}\n{summary}",
        )
        if faq_similarite["bloque"]:
            print(
                "    [Anti-plagiat] FAQ retirée : "
                f"{_resume_similarite(faq_similarite)}."
            )
            faq = []
    related = select_related_posts(recent_posts, limit=3)
    guides = detect_parts_guides(
        f"{seo_title} " + BeautifulSoup(body_html, "html.parser").get_text(" ", strip=True)
    )
    body_html = enrich_article_html(body_html, related, faq, guides)
    word_count = count_html_words(body_html)
    if word_count < MIN_ARTICLE_WORDS:
        raise ValueError(f"Article généré trop court ({word_count} mots < {MIN_ARTICLE_WORDS}).")

    provisional_url = f"{site_url}/{slug_url}/"
    schema_script = build_news_article_schema(
        seo_title,
        meta_desc,
        provisional_url,
        site_url,
        cat_name,
        tags,
    )

    article["titre_seo"] = seo_title
    article["slug_url"] = slug_url
    article["meta_description"] = meta_desc
    article["contenu_html"] = f"{body_html}\n{schema_script}"
    article["mot_cle_photo"] = str(article.get("mot_cle_photo") or "electric car").strip()
    article["nom_categorie"] = cat_name
    article["slug_categorie"] = category_slug
    article["mots_cles_seo"] = tags
    article["focus_keyword"] = focus_keyword

    return article


def _upload_image_bytes(img_data: bytes, filename: str, content_type: str, alt_description: str, caption: str) -> tuple[int | None, str]:
    """Téléverse une image dans la médiathèque WordPress (alt + légende)."""
    wp_media_headers = {
        **HEADERS_WP,
        "Content-Disposition": f"attachment; filename={filename}",
        "Content-Type": content_type,
    }
    try:
        media_res = requests.post(
            f"{WP_URL}/wp-json/wp/v2/media",
            headers=wp_media_headers,
            data=img_data,
            auth=WP_AUTH,
            timeout=30,
        )
        if media_res.status_code == 201:
            media_json = media_res.json()
            media_id = media_json["id"]
            source_url = media_json.get("source_url", "")
            requests.post(
                f"{WP_URL}/wp-json/wp/v2/media/{media_id}",
                json={"alt_text": alt_description, "caption": caption},
                auth=WP_AUTH,
                headers=HEADERS_WP,
                timeout=15,
            )
            return media_id, source_url
        print(f"    [Erreur Upload Média WP {media_res.status_code}] {media_res.text[:200]}")
    except Exception as e:
        print(f"    [Erreur Upload Média WP] {e}")
    return None, ""


_CATEGORY_IMAGE_FALLBACKS = {
    "actualite": ["modern car road", "auto show car", "car safety inspection"],
    "design-2027": ["futuristic car interior", "concept car design", "car interior design"],
}


def _unsplash_identity_keys(photo: dict) -> set[str]:
    """Identités comparables d'une photo Unsplash (anti-réutilisation).

    Le 25/12/2026, 5 articles affichaient la même image de recharge :
    la recherche ne demandait qu'un résultat (per_page=1), toujours le
    premier pour « electric car », téléversé sous le nom générique
    « autodetails.jpg » que l'anti-doublon ne pouvait pas reconnaître.
    L'identifiant Unsplash part désormais dans le nom de fichier et la
    légende, donc dans le slug/titre du média WordPress.
    """
    keys: set[str] = set()
    photo_id = str((photo or {}).get("id") or "").strip()
    if photo_id:
        keys.add(_image_key_tokens(f"unsplash {photo_id}"))
    page = str(((photo or {}).get("links") or {}).get("html") or "")
    match = re.search(r"unsplash\.com/photos/([^/?#]+)", page)
    if match:
        keys.add(_image_key_tokens(f"unsplash {match.group(1)}"))
    return {k for k in keys if len(k.split()) >= 2}


def _fetch_unsplash_photo(keyword: str, unsplash_key: str, category_slug: str = "") -> tuple[bytes, str, str, str] | None:
    """Cherche une photo Unsplash non utilisée récemment.

    20 résultats par mot-clé, exclusion des identités déjà en
    médiathèque récente ou utilisées dans le run, puis replis distincts
    par catégorie avant d'abandonner.
    """
    fallbacks = _CATEGORY_IMAGE_FALLBACKS.get(category_slug) or ["electric car", "sports car", "car interior"]
    keywords_to_try = []
    for kw in [keyword, *fallbacks]:
        if kw and kw not in keywords_to_try:
            keywords_to_try.append(kw)
    used = _used_image_titles()
    photo = None
    for kw in keywords_to_try:
        try:
            res = requests.get(
                "https://api.unsplash.com/search/photos",
                params={
                    "query": kw,
                    "per_page": 20,
                    "orientation": "landscape",
                    "client_id": unsplash_key,
                },
                timeout=15,
            )
            res.raise_for_status()
            results = res.json().get("results") or []
            for candidate in results:
                if _unsplash_identity_keys(candidate) & used:
                    continue
                if candidate.get("urls", {}).get("regular"):
                    photo = candidate
                    break
            if photo:
                break
            if results:
                print(f"    [Images] Unsplash '{kw}' : résultats déjà utilisés, mot-clé suivant.")
        except Exception as e:
            print(f"    [Avertissement Unsplash '{kw}'] {e}")
    if not photo:
        return None
    img_url = photo.get("urls", {}).get("regular")
    if not img_url:
        return None
    photographer = photo.get("user", {}).get("name", "Unsplash")
    photographer_url = photo.get("user", {}).get("links", {}).get("html", "https://unsplash.com")
    photo_page = photo.get("links", {}).get("html") or "https://unsplash.com"
    download_location = photo.get("links", {}).get("download_location")
    if download_location:
        try:
            requests.get(download_location, params={"client_id": unsplash_key}, timeout=10)
        except Exception as e:
            print(f"    [Avertissement Unsplash download tracking] {e}")
    try:
        img_resp = requests.get(img_url, timeout=20)
        img_resp.raise_for_status()
    except Exception as e:
        print(f"    [Erreur téléchargement image Unsplash] {e}")
        return None
    # Réserver l'identité dès le choix : deux articles du même run ne
    # peuvent pas reprendre la même photo, même si l'upload échoue ensuite.
    used.update(_unsplash_identity_keys(photo))
    photo_id = re.sub(r"[^A-Za-z0-9_-]+", "-", str(photo.get("id") or "photo")).strip("-") or "photo"
    caption = (
        f'Photo : <a href="{photographer_url}?utm_source=autodetails&utm_medium=referral" '
        f'target="_blank" rel="noopener">{photographer}</a> / '
        f'<a href="{photo_page}?utm_source=autodetails&utm_medium=referral" '
        f'target="_blank" rel="noopener">Unsplash</a>'
    )
    return img_resp.content, "image/jpeg", f"unsplash-{photo_id}.jpg", caption


_WIKIMEDIA_ALLOWED_LICENSES = ("cc0", "public domain", "cc by ", "cc by-sa")


def _wikimedia_license_ok(license_name: str) -> bool:
    """Licences libres réutilisables avec attribution (pas de NC ni ND)."""
    name = (license_name or "").strip().lower()
    if "nc" in name or "nd" in name:
        return False
    return name.startswith(_WIKIMEDIA_ALLOWED_LICENSES) or name == "cc by"


_IMAGE_REJECT_TERMS = {
    "train", "railway", "railroad", "locomotive", "wagon", "tram", "metro",
    "subway", "bus", "truck", "abandoned", "rust", "wreck", "junkyard",
    "scrapyard", "derelict", "bicycle", "motorcycle", "airplane", "boat",
}
_IMAGE_VEHICLE_TERMS = {
    "car", "automobile", "vehicle", "suv", "sedan", "hatchback", "coupe",
    "convertible", "electric", "ev", "concept",
}


def _image_is_vintage(file_title: str) -> bool:
    """Photo d'époque (avant 1990) : hors sujet pour un magazine d'actualité.

    Le 18/12/2026, une image Wikimedia de 1919 a illustré 3 articles :
    elle passe le filtre véhicule mais n'a rien à faire sur des nouveautés.
    """
    norm = normalize_text(file_title or "")
    for year in re.findall(r"(?<!\d)(1[89]\d\d|19[0-8]\d)(?!\d)", norm):
        return True
    tokens = set(re.split(r"[^a-z0-9]+", norm))
    # Archives Library of Congress (identifiants « hdl.loc.gov/loc.pnp/... ») :
    # la photo Detroit Electric de 1919 de l'article 10 a échappé au
    # rattrapage le 18/12/2026 — son titre média est une URL d'archive sans
    # année lisible, et une fois les doublons guéris elle n'était plus un
    # doublon. Une archive LOC est par nature une photo d'époque.
    if {"hdl", "loc", "gov"} <= tokens or {"loc", "pnp"} <= tokens:
        return True
    return bool(tokens & {"vintage", "antique", "oldtimer", "veteran"})


def _image_title_relevant(file_title: str, keyword: str = "") -> bool:
    """Une image Commons doit montrer un véhicule automobile, pas un train.

    « Salon car » a ramené un wagon (SalonCar Naniwa) et « Voitures car »
    une épave abandonnée le 17/12/2026. On rejette les termes ferroviaires
    et d'épave, et on exige un terme véhicule ou un mot du mot-clé.
    """
    norm = normalize_text(file_title or "")
    tokens = set(re.split(r"[^a-z0-9]+", norm))
    if tokens & _IMAGE_REJECT_TERMS:
        return False
    if _image_is_vintage(file_title):
        return False
    if tokens & _IMAGE_VEHICLE_TERMS:
        return True
    kw_tokens = {t for t in re.split(r"[^a-z0-9]+", normalize_text(keyword)) if len(t) >= 3}
    return bool(tokens & kw_tokens) or bool(tokens & _KNOWN_CAR_BRANDS)


def _image_key_tokens(text: str) -> str:
    """Clé canonique d'une image : jetons alphanumériques joints.

    « File:Detroit_Electric_Car_Mt._Rainier.jpg », le titre WordPress
    « http://hdl.loc.gov/loc.pnp/ds.08198 » et le slug
    « http-hdl-loc-gov-loc-pnp-ds-08198-3 » doivent pouvoir se comparer :
    on ne garde que les jetons, sans « file » ni extension.
    """
    tokens = [t for t in re.split(r"[^a-z0-9]+", normalize_text(text or "")) if t]
    if tokens and tokens[0] == "file":
        tokens = tokens[1:]
    if tokens and tokens[-1] in ("jpg", "jpeg", "png", "webp"):
        tokens = tokens[:-1]
    return " ".join(tokens)


def _media_identity_keys(media: dict) -> set[str]:
    """Identités comparables d'un média WordPress (anti-doublon visuel).

    Le 18/12/2026, la même photo de 1919 a été téléversée 3 fois sous
    3 identifiants média différents (34, 40, 46) avec le même titre
    « http://hdl.loc.gov/loc.pnp/ds.08198 » : comparer les seuls
    identifiants ne voit pas le doublon. On compare le titre, la base
    du slug (sans le suffixe -N de WordPress) et le nom de fichier
    Commons présent dans la légende. Les clés trop génériques
    (moins de 2 jetons, ex. base de slug « autodetails ») sont écartées
    pour ne pas confondre des images distinctes.
    """
    keys: set[str] = set()
    title = str(((media or {}).get("title") or {}).get("rendered") or "")
    title_key = _image_key_tokens(title)
    if len(title_key.split()) >= 2:
        keys.add(title_key)
    slug = str((media or {}).get("slug") or "")
    # Un seul suffixe -N retiré (celui ajouté par WordPress aux doublons) :
    # « …-ds-08198-3 » et « …-ds-08198 » donnent la même base, sans
    # confondre deux pièces LOC différentes (08198 contre un autre numéro).
    slug_base = re.sub(r"-\d+$", "", slug)
    slug_key = _image_key_tokens(slug_base.replace("-", " "))
    if len(slug_key.split()) >= 3 or slug_key.startswith("unsplash "):
        keys.add(slug_key)
    elif slug_key == "autodetails":
        # Ancien nom générique Unsplash : toutes ces images sont le même
        # premier résultat réutilisé (25/12/2026). Clé commune pour que
        # le rattrapage les détecte comme doublons et les remplace.
        keys.add("autodetails generique")
    caption = str(((media or {}).get("caption") or {}).get("rendered") or "")
    match = re.search(r"/wiki/File:([^\"'<> ]+)", caption)
    if match:
        filename = unquote(match.group(1)).replace("_", " ")
        caption_key = _image_key_tokens(filename)
        if len(caption_key.split()) >= 2:
            keys.add(caption_key)
    match = re.search(r"unsplash\.com/photos/([^\"'<> ?#]+)", caption)
    if match:
        keys.add(_image_key_tokens(f"unsplash {unquote(match.group(1))}"))
    source_url = str((media or {}).get("source_url") or "")
    match = re.search(r"unsplash-([A-Za-z0-9_-]+)\.(?:jpg|jpeg|png|webp)", source_url)
    if match:
        keys.add(_image_key_tokens(f"unsplash {match.group(1)}"))
    return keys


_USED_IMAGE_TITLES_CACHE: set[str] | None = None


def _used_image_titles() -> set[str]:
    """Identités des images déjà en médiathèque WordPress (anti-doublon).

    Le 18/12/2026, la même image a illustré 3 articles du même run : la
    recherche renvoie le même premier résultat pour des mots-clés voisins.
    On exclut les images déjà utilisées (médiathèque récente + run
    courant), comparées par leurs clés canoniques (titre, slug,
    fichier Commons de la légende).
    """
    global _USED_IMAGE_TITLES_CACHE
    if _USED_IMAGE_TITLES_CACHE is not None:
        return _USED_IMAGE_TITLES_CACHE
    titles: set[str] = set()
    try:
        res = requests.get(
            f"{WP_URL}/wp-json/wp/v2/media",
            params={"per_page": 100, "media_type": "image", "_fields": "title,slug,caption,source_url"},
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=20,
        )
        if res.status_code == 200 and isinstance(res.json(), list):
            for media in res.json():
                titles.update(_media_identity_keys(media))
    except Exception as e:
        print(f"    [Images] Médiathèque illisible, anti-doublon visuel limité au run : {e}")
    _USED_IMAGE_TITLES_CACHE = titles
    return titles


def _fetch_wikimedia_photo(keyword: str) -> tuple[bytes, str, str, str] | None:
    """Repli sans clé : photo libre Wikimedia Commons (paysage, >= 1000 px).

    Utilisé quand aucune clé Unsplash n'est au coffre brainbot (404
    « aucune clé disponible » constaté le 17/12/2026 : 5 articles sans
    image). L'attribution (auteur + licence + lien) part en légende.
    """
    fallbacks = ["electric car", "sports car", "car interior"]
    keywords_to_try = [kw for kw in [keyword, *fallbacks] if kw]
    for kw in keywords_to_try:
        try:
            res = requests.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "format": "json",
                    "generator": "search",
                    "gsrsearch": f"filetype:bitmap {kw}",
                    "gsrnamespace": 6,
                    "gsrlimit": 12,
                    "prop": "imageinfo",
                    "iiprop": "url|size|extmetadata",
                    "iiurlwidth": 1280,
                },
                headers={"User-Agent": "AutoDetailsBot/1.0 (https://www.autodetails.fr)"},
                timeout=20,
            )
            res.raise_for_status()
            pages = (res.json().get("query") or {}).get("pages") or {}
        except Exception as e:
            print(f"    [Avertissement Wikimedia '{kw}'] {e}")
            continue
        for page in pages.values():
            page_title = str(page.get("title") or "")
            if not _image_title_relevant(page_title, kw):
                continue
            if _image_key_tokens(page_title) in _used_image_titles():
                continue
            infos = page.get("imageinfo") or []
            if not infos:
                continue
            info = infos[0]
            width = int(info.get("thumbwidth") or info.get("width") or 0)
            height = int(info.get("thumbheight") or info.get("height") or 0)
            thumb_url = str(info.get("thumburl") or "").split("?")[0]
            if width < 1000 or height <= 0 or width <= height or not thumb_url:
                continue
            meta = info.get("extmetadata") or {}
            # Photo d'époque sans année dans le nom : la date d'origine des
            # métadonnées Commons la trahit (Detroit Electric, 18/12/2026).
            date_value = str(
                (meta.get("DateTimeOriginal") or meta.get("DateTime") or {}).get("value") or ""
            )
            year_match = re.search(r"(1[89]\d\d|19[0-8]\d)", date_value)
            if year_match:
                continue
            license_name = str((meta.get("LicenseShortName") or {}).get("value") or "")
            if not _wikimedia_license_ok(license_name):
                continue
            artist_html = str((meta.get("Artist") or {}).get("value") or "Wikimedia Commons")
            artist = re.sub(r"\s+", " ", BeautifulSoup(artist_html, "html.parser").get_text()).strip() or "Wikimedia Commons"
            file_page = str(info.get("descriptionurl") or "https://commons.wikimedia.org")
            try:
                img_resp = requests.get(
                    thumb_url,
                    headers={"User-Agent": "AutoDetailsBot/1.0 (https://www.autodetails.fr)"},
                    timeout=25,
                )
                img_resp.raise_for_status()
            except Exception as e:
                print(f"    [Erreur téléchargement image Wikimedia] {e}")
                continue
            content_type = (img_resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
            if content_type not in ("image/jpeg", "image/png", "image/webp"):
                continue
            ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[content_type]
            caption = (
                f'Photo : <a href="{file_page}" target="_blank" rel="noopener">{artist}</a> '
                f'/ Wikimedia Commons ({license_name})'
            )
            print(f"    [Images] Wikimedia Commons : {page.get('title')} ({license_name}, {width}x{height})")
            return img_resp.content, content_type, f"autodetails.{ext}", caption
    return None


def upload_featured_image(keyword: str, alt_description: str, category_slug: str = "") -> tuple[int | None, str]:
    """Image à la une : Unsplash si une clé existe, sinon Wikimedia Commons."""
    unsplash_key = request_key_from_orchestrator("unsplash", UNSPLASH_ACCESS_KEY)
    fetched = None
    source = "aucune"
    if unsplash_key:
        fetched = _fetch_unsplash_photo(keyword, unsplash_key, category_slug)
        source = "unsplash" if fetched else "aucune"
    if not fetched:
        if not unsplash_key:
            print("    [Images] Pas de clé Unsplash disponible : repli Wikimedia Commons.")
        fetched = _fetch_wikimedia_photo(keyword)
        source = "wikimedia" if fetched else "aucune"
    print(f"    [Images] Source image à la une : {source} (mot-clé '{keyword}')")
    if not fetched:
        return None, ""
    img_data, content_type, filename, caption = fetched
    media_id, media_url = _upload_image_bytes(img_data, filename, content_type, alt_description, caption)
    if media_id:
        _used_image_titles().update(
            _media_identity_keys({"caption": {"rendered": caption}, "slug": filename.rsplit(".", 1)[0]})
        )
    return media_id, media_url


def upload_unsplash_image(keyword: str, alt_description: str) -> tuple[int | None, str]:
    """Compatibilité : ancien nom, délègue à upload_featured_image."""
    return upload_featured_image(keyword, alt_description)


_BACKFILL_KEYWORDS_BY_CATEGORY = {
    "actualite": "modern car",
    "design-2027": "futuristic car interior",
}


_KNOWN_CAR_BRANDS = {
    "volkswagen", "renault", "peugeot", "citroen", "dacia", "toyota", "tesla",
    "xiaomi", "byd", "hyundai", "kia", "bmw", "mercedes", "audi", "ford",
    "nissan", "stellantis", "fiat", "opel", "skoda", "seat", "cupra",
    "porsche", "ferrari", "lamborghini", "maserati", "alpine", "bugatti",
    "honda", "mazda", "volvo", "polestar", "rivian", "lucid", "nio",
    "xpeng", "mg", "jeep", "land", "range", "mini", "smart", "leapmotor",
}


def _backfill_keyword_for_post(post: dict, category_slug_by_id: dict[int, str]) -> str:
    title = BeautifulSoup(
        str((post.get("title") or {}).get("rendered") or ""), "html.parser"
    ).get_text()
    # Marque connue uniquement : « Salon car » a ramené un wagon de train et
    # « Voitures car » une épave le 17/12/2026 (mots génériques capitalisés).
    for w in re.findall(r"[A-Za-z][A-Za-z0-9-]{1,}", title):
        if normalize_text(w) in _KNOWN_CAR_BRANDS:
            return f"{w} car"
    for cat_id in post.get("categories") or []:
        slug = category_slug_by_id.get(int(cat_id))
        if slug in _BACKFILL_KEYWORDS_BY_CATEGORY:
            return _BACKFILL_KEYWORDS_BY_CATEGORY[slug]
    return "electric car"


def _backfill_category_slug(post: dict, category_slug_by_id: dict[int, str]) -> str:
    for cat_id in post.get("categories") or []:
        slug = category_slug_by_id.get(int(cat_id))
        if slug:
            return slug
    return ""


def backfill_missing_featured_images(category_ids: dict, limit: int = 3) -> int:
    """Ajoute une image aux articles récents publiés sans image à la une.

    Borné (3 par run) et sans risque : ne touche qu'aux articles dont
    featured_media vaut 0. Guérit les 5 articles du 17/12/2026 publiés
    sans image (clé Unsplash absente du coffre) en deux runs.
    """
    try:
        res = requests.get(
            f"{WP_URL}/wp-json/wp/v2/posts",
            params={
                "per_page": 12,
                "status": "publish",
                # Pas de "_fields" ici : WordPress retire alors "_embedded"
                # de la réponse (vérifié en direct le 18/12/2026), et le
                # rattrapage ne voyait ni le titre ni le slug du média —
                # les remplacements hors sujet ne se déclenchaient jamais.
                "_embed": "wp:featuredmedia",
            },
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=20,
        )
        if res.status_code != 200 or not isinstance(res.json(), list):
            print(f"    [Images] Rattrapage impossible (statut {res.status_code}).")
            return 0
        posts = res.json()
    except Exception as e:
        print(f"    [Images] Rattrapage impossible : {e}")
        return 0

    category_slug_by_id = {int(v): k for k, v in (category_ids or {}).items() if v}
    # Doublons visuels : la même image téléversée plusieurs fois porte des
    # identifiants média différents mais le même titre (18/12/2026, médias
    # 34/40/46). On compte les identités sur tous les articles récents et
    # on remplace toutes les occurrences, y compris la première.
    identity_counts: dict[str, int] = {}
    for post in posts:
        if int(post.get("featured_media") or 0) == 0:
            continue
        embedded = ((post.get("_embedded") or {}).get("wp:featuredmedia") or [{}])[0]
        for key in _media_identity_keys(embedded):
            identity_counts[key] = identity_counts.get(key, 0) + 1
    duplicate_keys = {k for k, n in identity_counts.items() if n >= 2}
    seen_media_ids: set[int] = set()
    fixed = 0
    for post in posts:
        if fixed >= limit:
            break
        if int(post.get("featured_media") or 0) != 0:
            # Image présente mais hors sujet (train, épave…) : on la remplace.
            embedded = ((post.get("_embedded") or {}).get("wp:featuredmedia") or [{}])[0]
            media_title = str((embedded.get("title") or {}).get("rendered") or "")
            media_slug = str(embedded.get("slug") or "")
            media_caption = str((embedded.get("caption") or {}).get("rendered") or "")
            caption_file = ""
            match = re.search(r"/wiki/File:([^\"'<> ]+)", media_caption)
            if match:
                caption_file = unquote(match.group(1)).replace("_", " ")
            media_text = f"{media_title} {media_slug} {caption_file}"
            # Remplacement seulement sur preuve positive hors sujet (train,
            # épave, photo d'époque, doublon visuel) : un titre de média vide
            # ou neutre ne condamne pas.
            media_tokens = set(re.split(r"[^a-z0-9]+", normalize_text(media_text)))
            media_id_current = int(post.get("featured_media") or 0)
            is_duplicate = (
                media_id_current in seen_media_ids
                or bool(_media_identity_keys(embedded) & duplicate_keys)
            )
            seen_media_ids.add(media_id_current)
            # Le nom de fichier Commons de la légende est une preuve
            # positive : « DD51 PP SalonCar… » (un train, article 16 du
            # 17/12/2026) ne contient aucun terme de rejet mais ne montre
            # aucun véhicule. Sans fichier Commons en légende (Unsplash),
            # on ne condamne pas sur ce critère.
            caption_irrelevant = bool(caption_file) and not _image_title_relevant(
                caption_file, _backfill_keyword_for_post(post, category_slug_by_id)
            )
            if (
                not (media_tokens & _IMAGE_REJECT_TERMS)
                and not _image_is_vintage(media_text)
                and not is_duplicate
                and not caption_irrelevant
            ):
                continue
            print(f"    [Images] Image hors sujet détectée pour l'article {post.get('id')} : remplacement.")
        post_id = post.get("id")
        if not post_id:
            continue
        title_text = BeautifulSoup(
            str((post.get("title") or {}).get("rendered") or ""), "html.parser"
        ).get_text().strip()
        keyword = _backfill_keyword_for_post(post, category_slug_by_id)
        media_id, _media_url = upload_featured_image(keyword, title_text, _backfill_category_slug(post, category_slug_by_id))
        if not media_id:
            print(f"    [Images] Article {post_id} toujours sans image (aucune source).")
            continue
        try:
            upd = requests.post(
                f"{WP_URL}/wp-json/wp/v2/posts/{post_id}",
                json={"featured_media": media_id},
                auth=WP_AUTH,
                headers=HEADERS_WP,
                timeout=20,
            )
            if upd.status_code == 200 and int(upd.json().get("featured_media") or 0) == int(media_id):
                fixed += 1
                print(f"    [Images] Image ajoutée à l'article {post_id} ({post.get('slug')}).")
            else:
                print(f"    [Images] Pose de l'image refusée pour l'article {post_id} ({upd.status_code}).")
        except Exception as e:
            print(f"    [Images] Pose de l'image impossible pour l'article {post_id} : {e}")
    if fixed:
        print(f"    [Images] Rattrapage terminé : {fixed} article(s) illustré(s).")
    return fixed


def repair_article_schemas(content: str) -> str:
    """Répare les schémas JSON-LD d'un article (idempotent).

    Bug du 20/12/2026 : le remplacement du schéma NewsArticle provisoire
    écrasait le script FAQPage (premier dans le contenu) et dupliquait
    le NewsArticle. Réparation : ne garder qu'un script NewsArticle,
    et reconstruire le FAQPage depuis la FAQ visible si elle existe
    sans son balisage.
    """
    scripts = re.findall(
        r'<script type="application/ld\+json">.*?</script>', content, flags=re.DOTALL
    )
    news = [s for s in scripts if '"NewsArticle"' in s]
    repaired = content
    if len(news) > 1:
        for extra in news[1:]:
            repaired = repaired.replace(extra, "", 1)
    if '"FAQPage"' not in repaired and "Questions fréquentes" in repaired:
        soup = BeautifulSoup(repaired, "html.parser")
        faq = []
        heading = soup.find(lambda t: t.name in ("h2", "h3") and "Questions fréquentes" in t.get_text())
        if heading is not None:
            for h3 in heading.find_all_next("h3", limit=5):
                question = h3.get_text(" ", strip=True)
                answer_tag = h3.find_next_sibling("p")
                answer = answer_tag.get_text(" ", strip=True) if answer_tag else ""
                if question and answer:
                    faq.append({"question": question, "answer": answer})
        if faq:
            schema_obj = {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": item["question"],
                        "acceptedAnswer": {"@type": "Answer", "text": item["answer"]},
                    }
                    for item in faq
                ],
            }
            repaired += (
                f'\n<script type="application/ld+json">'
                f'{json.dumps(schema_obj, ensure_ascii=False)}</script>'
            )
    return repaired


def backfill_seo_enrichment(limit: int = 3) -> int:
    """Rattrapage borné : liens internes + FAQ sur les articles déjà publiés.

    Sélection convergente : seuls les articles sans le marqueur
    SEO_ENRICH_MARKER sont candidats, du plus récent au plus ancien ;
    chaque écriture est relue pour confirmer le marqueur, donc la liste
    des candidats rétrécit à chaque run sans répéter les articles faits.
    """
    try:
        res = requests.get(
            f"{WP_URL}/wp-json/wp/v2/posts",
            params={
                "per_page": 30,
                "status": "publish",
                "_fields": "id,slug,title,link,categories,content",
            },
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=20,
        )
        if res.status_code != 200:
            print(f"    [SEO] Rattrapage impossible (lecture {res.status_code}).")
            return 0
        posts = res.json()
    except Exception as e:
        print(f"    [SEO] Rattrapage impossible : {e}")
        return 0

    pool = []
    for p in posts:
        title = BeautifulSoup(
            str((p.get("title") or {}).get("rendered") or ""), "html.parser"
        ).get_text().strip()
        pool.append({
            "id": p.get("id"),
            "title": title,
            "link": p.get("link", ""),
            "categories": p.get("categories") or [],
        })

    fixed = 0
    for post in posts:
        if fixed >= limit:
            break
        content = str((post.get("content") or {}).get("rendered") or "")
        if not content:
            continue
        post_id = post.get("id")
        if not post_id:
            continue
        title = BeautifulSoup(
            str((post.get("title") or {}).get("rendered") or ""), "html.parser"
        ).get_text().strip()
        plain = BeautifulSoup(content, "html.parser").get_text(" ", strip=True)
        guides = detect_parts_guides(f"{title} {plain}")
        missing_guides = [g for g in guides if g["url"] not in content]
        if SEO_ENRICH_MARKER in content:
            # Article déjà enrichi : bloc guides manquant ou schémas
            # JSON-LD à réparer (bug du 20/12 : FAQPage écrasé).
            repaired = repair_article_schemas(content)
            if not missing_guides and repaired == content:
                continue
            new_content = repaired
            if missing_guides:
                new_content = f"{new_content}\n{build_guides_block(missing_guides)}"
            verify_marker = GUIDES_MARKER if missing_guides else '"FAQPage"'
        else:
            cats = post.get("categories") or []
            related = select_related_posts(
                pool, category_id=cats[0] if cats else None, exclude_id=post_id, limit=3
            )
            faq = generate_faq_for_article(title, plain)
            if not related and not faq and not guides:
                print(f"    [SEO] Article {post_id} : rien à ajouter (ni liens ni FAQ).")
                continue
            new_content = enrich_article_html(content, related, faq, guides)
            verify_marker = SEO_ENRICH_MARKER
        if new_content == content:
            continue
        try:
            upd = requests.post(
                f"{WP_URL}/wp-json/wp/v2/posts/{post_id}",
                json={"content": new_content},
                auth=WP_AUTH,
                headers=HEADERS_WP,
                timeout=20,
            )
            if upd.status_code != 200:
                print(f"    [SEO] Écriture refusée pour l'article {post_id} ({upd.status_code}).")
                continue
            check = requests.get(
                f"{WP_URL}/wp-json/wp/v2/posts/{post_id}",
                params={"_fields": "content"},
                auth=WP_AUTH,
                headers=HEADERS_WP,
                timeout=15,
            )
            confirmed = (
                check.status_code == 200
                and verify_marker in str((check.json().get("content") or {}).get("rendered") or "")
            )
            if confirmed:
                fixed += 1
                print(f"    [SEO] Article {post_id} enrichi (guides pièces : {len(missing_guides)}).")
            else:
                print(f"    [SEO] Article {post_id} : écriture non confirmée à la relecture.")
        except Exception as e:
            print(f"    [SEO] Enrichissement impossible pour l'article {post_id} : {e}")
    if fixed:
        print(f"    [SEO] Rattrapage terminé : {fixed} article(s) enrichi(s).")
    return fixed

_TITLE_STOPWORDS = {
    "dans", "avec", "pour", "chez", "sous", "entre", "apres", "avant",
    "plus", "tres", "aussi", "alors", "ainsi", "depuis", "contre", "vers",
    "sur", "par", "aux", "des", "les", "une", "est", "sont", "qui", "que",
    # Mots génériques automobiles : deux modèles différents de la même marque
    # ne doivent pas être confondus (ex. deux SUV électriques distincts).
    "voiture", "auto", "automobile", "nouveau", "nouvelle", "modele",
    "france", "prix", "euros",
}


def _title_tokens(text: str) -> set[str]:
    """Jetons significatifs d'un titre : mots de 3+ lettres et codes courts
    avec chiffre (208, id.4, 800v…), hors mots-outils et générique auto."""
    tokens = set()
    for tok in re.split(r"[^a-z0-9]+", normalize_text(text)):
        if not tok or tok in _TITLE_STOPWORDS:
            continue
        if len(tok) >= 3 or any(ch.isdigit() for ch in tok):
            tokens.add(tok)
    return tokens


def is_already_published(clean_title: str, existing_titles: list[str]) -> bool:
    norm_title = normalize_text(clean_title)
    if not norm_title:
        return False
    if norm_title in existing_titles:
        return True

    significant_words = [
        w for w in norm_title.split() if len(w) >= 5 and w not in _TITLE_STOPWORDS
    ]
    if len(significant_words) >= 3:
        for existing in existing_titles:
            if all(w in existing for w in significant_words[:3]):
                return True

    # Similarité par jetons : le titre publié est réécrit par l'IA (SEO), donc
    # différent du titre source. Deux titres qui partagent au moins 3 jetons
    # significatifs et au moins la moitié des jetons du plus court parlent du
    # même événement (correctif des doublons A9 du 17/12/2026 sur ActuTV09).
    tokens = _title_tokens(clean_title)
    if len(tokens) >= 3:
        for existing in existing_titles:
            existing_tokens = _title_tokens(existing)
            if len(existing_tokens) < 3:
                continue
            shared = tokens & existing_tokens
            if len(shared) >= 3 and len(shared) / min(len(tokens), len(existing_tokens)) >= 0.5:
                return True
    return False


def collect_ranked_candidates(
    sources: list[str],
    existing_titles: list[str],
    category_slug: str,
    limit_per_feed: int = 6,
    force_category: bool = True,
) -> list[dict]:
    """Collecte les entrées RSS, filtre les doublons et les sujets faibles, et trie par importance.

    force_category=True : la rubrique est celle des sources (flux
    thématiques). Sinon (flux généralistes), la rubrique est déduite du
    contenu par detect_category_slug.
    """
    seen_norm_titles = set(existing_titles)
    candidates = []

    for rss_url in sources:
        print(f"Lecture du flux ({category_slug}) : {rss_url}")
        try:
            resp = requests.get(rss_url, headers=HEADERS_RSS, timeout=15)
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as e:
            print(f"Erreur lecture flux : {e}")
            print(f"    [Couverture] {rss_url} : 0 entrée (source inaccessible)")
            continue

        entries = list(feed.entries[:limit_per_feed])
        print(f" -> {len(feed.entries)} articles trouvés")
        retained_before = len(candidates)

        for entry in entries:
            clean_title = clean_source_title(entry.get("title", ""))
            norm_title = normalize_text(clean_title)
            if not clean_title or norm_title in seen_norm_titles:
                continue

            if is_already_published(clean_title, existing_titles):
                print(f"    [Ignoré - déjà publié] {clean_title}")
                continue

            summary_raw = entry.get("summary", entry.get("description", clean_title))
            clean_summary = BeautifulSoup(summary_raw, "html.parser").get_text().strip() or clean_title
            importance_score = score_entry_importance(clean_title, clean_summary)

            if importance_score < 0:
                print(f"    [Ignoré - sujet faible (score {importance_score})] {clean_title}")
                continue

            seen_norm_titles.add(norm_title)
            item_slug = category_slug if force_category else detect_category_slug(clean_title, clean_summary)
            candidates.append({
                "title": clean_title,
                "summary": clean_summary,
                "link": entry.get("link", ""),
                "score": importance_score,
                "category_slug": item_slug,
                "source_name": source_name_from_entry(entry, rss_url),
            })

        print(
            f"    [Couverture] {rss_url} : {len(feed.entries)} entrées, "
            f"{len(candidates) - retained_before} candidat(s) retenu(s)"
        )

    candidates.sort(key=lambda item: item["score"], reverse=True)
    return candidates


def publish_candidate(
    item: dict,
    existing_titles: list[str],
    recent_posts: list[dict],
    category_ids: dict,
) -> tuple[str | None, str | None, bool, str]:
    clean_title = item["title"]
    category_slug = item.get("category_slug") or DEFAULT_CATEGORY_SLUG
    if category_slug not in CATEGORIES:
        category_slug = DEFAULT_CATEGORY_SLUG
    enriched_summary = fetch_article_context(item["link"], item["summary"])
    label = category_slug.upper()

    print(f"    [Rédaction {label} | Score {item['score']}] {clean_title}")
    try:
        article = rewrite_article_seo(
            clean_title,
            enriched_summary,
            WP_URL,
            recent_posts,
            category_slug=category_slug,
        )
        # Revérification après réécriture : le titre SEO final peut être un
        # doublon alors que le titre source ne l'était pas en apparence
        # (doublons A9 du 17/12/2026). On s'arrête avant catégories, tags,
        # image et publication.
        final_title = enforce_max_chars(article["titre_seo"], MAX_TITLE_LEN)
        if is_already_published(final_title, existing_titles) or article.get("slug_url") in PUBLISHED_SLUGS:
            print(f"    [Ignoré - doublon après réécriture] {final_title}")
            return None, None, False, "doublon"

        cat_id = category_ids.get(category_slug)
        if cat_id is None:
            print(f"    [Ignoré - rubrique introuvable] {category_slug}")
            return None, None, False, "categorie_introuvable"
        cat_name = CATEGORIES[category_slug]["name"]

        tag_ids = []
        for t_name in article["mots_cles_seo"]:
            if isinstance(t_name, str):
                t_id = get_or_create_tag(t_name)
                if t_id and t_id not in tag_ids:
                    tag_ids.append(t_id)

        focus_keyword = article["focus_keyword"]
        media_alt = f"{focus_keyword} — {article['titre_seo']}"
        media_id, media_url = upload_featured_image(
            article["mot_cle_photo"],
            media_alt,
            category_slug,
        )

        assert len(final_title) <= MAX_TITLE_LEN, f"Titre trop long : {len(final_title)}"

        # Attribution de la source (lien) en fin d'article, avant le schéma.
        attribution = build_source_attribution(
            item.get("source_name", "source"),
            resolve_candidate_url(item.get("link", "")),
        )
        content_with_source = re.sub(
            r'(<script type="application/ld\+json">.*?</script>)',
            attribution + r"\n\1",
            article["contenu_html"],
            flags=re.DOTALL,
        )
        if attribution not in content_with_source:
            content_with_source = f"{article['contenu_html']}\n{attribution}"

        post_data = {
            "title": final_title,
            "slug": article["slug_url"],
            "excerpt": article["meta_description"],
            "content": content_with_source,
            "status": "publish",
            "categories": [cat_id],
            "tags": tag_ids,
            # Champs SEO SureRank dès la création (ignorés sans risque si la
            # meta n'est pas exposée via REST ; write_surerank_meta confirme).
            "meta": {"_surerank_meta": build_surerank_meta(final_title, article["meta_description"])},
        }
        if media_id is not None:
            post_data["featured_media"] = media_id

        res = requests.post(
            f"{WP_URL}/wp-json/wp/v2/posts",
            json=post_data,
            auth=WP_AUTH,
            headers=HEADERS_WP,
            timeout=20,
        )

        if res.status_code == 201:
            created_post = res.json()
            post_id = created_post.get("id")
            post_url = created_post.get("link") or f"{WP_URL}/{article['slug_url']}/"

            updated_html = build_news_article_schema(
                final_title,
                article["meta_description"],
                post_url,
                WP_URL,
                cat_name,
                article["mots_cles_seo"],
                image_url=media_url,
            )
            # Ne remplacer QUE le script NewsArticle provisoire : le
            # balisage FAQPage (ajouté par l'enrichissement SEO, placé
            # avant le schéma NewsArticle dans le contenu) doit rester.
            # Bug du 20/12 : un count=1 sur le premier script remplaçait
            # le FAQPage et dupliquait le NewsArticle.
            final_content = re.sub(
                r'<script type="application/ld\+json">(?:(?!</script>).)*?"NewsArticle"(?:(?!</script>).)*?</script>',
                updated_html,
                content_with_source,
                count=1,
                flags=re.DOTALL,
            )
            if post_id and final_content != content_with_source:
                requests.post(
                    f"{WP_URL}/wp-json/wp/v2/posts/{post_id}",
                    json={"content": final_content},
                    auth=WP_AUTH,
                    headers=HEADERS_WP,
                    timeout=15,
                )

            existing_titles.append(normalize_text(final_title))
            existing_titles.append(normalize_text(clean_title))
            # Le slug réel est celui renvoyé par WordPress (il peut différer
            # du slug demandé) : c'est lui qui doit nourrir l'anti-doublon
            # et le journal, sinon le log annonce une URL en 404.
            actual_slug = str(created_post.get("slug") or article.get("slug_url") or "")
            if actual_slug:
                PUBLISHED_SLUGS.add(actual_slug)
            if article.get("slug_url"):
                PUBLISHED_SLUGS.add(article["slug_url"])
            print(
                f"    [SUCCÈS {label} ({len(final_title)} car. | Mot-clé: '{focus_keyword}')] "
                f"Article publié dans '{cat_name}' : {final_title} -> {post_url}"
            )
            if post_id:
                write_surerank_meta(post_id, final_title, article["meta_description"], focus_keyword)
            indexed_ok, indexnow_status = notify_indexnow(post_url)
            return final_title, cat_name, indexed_ok, indexnow_status

        print(f"    [ERREUR WP {res.status_code}] : {res.text[:300]}")
    except Exception as e:
        print(f"    [ERREUR TRAITEMENT {label}] : {e}")
    return None, None, False, "non_tente"


def publish_up_to(
    candidates: list[dict],
    max_count: int,
    existing_titles: list[str],
    recent_posts: list[dict],
    category_ids: dict,
) -> list[tuple[str, str, bool, str]]:
    """Publie jusqu'à max_count articles distincts parmi les candidats.

    Les candidats déjà publiés (titre connu) sont écartés par
    collect_ranked_candidates et par existing_titles, mis à jour à chaque
    publication : aucun doublon dans le même run.
    """
    published: list[tuple[str, str, bool, str]] = []
    for item in candidates:
        if len(published) >= max_count:
            break
        if normalize_text(item["title"]) in existing_titles:
            continue
        title, cat_name, indexed_ok, indexnow_status = publish_candidate(
            item, existing_titles, recent_posts, category_ids
        )
        if title:
            published.append((title, cat_name, indexed_ok, indexnow_status))
    return published


def run() -> None:
    pending_commands = poll_orchestrator_commands()
    command_names = [str(c.get("command", "")).strip() for c in pending_commands if isinstance(c, dict)]
    force_local = any(cmd in {"generate_drafts", "publish_article", "run_now"} for cmd in command_names)

    bot_active = is_bot_active_in_orchestrator()
    if bot_active is False and not force_local:
        print("    [Orchestrateur] Bot marqué 'en veille' dans BrainBot, publication ignorée.")
        report_to_orchestrator(
            "en veille",
            "Bot en veille dans BrainBot (aucune publication effectuée).",
            {"executed_commands": command_names},
        )
        return

    slot = detect_active_slot(force_local=force_local)
    now_paris = datetime.now(PARIS_TZ).strftime("%Y-%m-%d %H:%M")
    if not slot:
        print(f"    [Horaire] Heure Paris actuelle ({now_paris}) hors fenêtres de publication (7h-22h), rien à publier.")
        report_to_orchestrator(
            "ok",
            f"Hors fenêtre de publication (7h-22h Paris) à {now_paris}.",
            {"published_count": 0, "executed_commands": command_names},
        )
        return

    print(f"    [Créneau actif] {slot} (Paris : {now_paris})")

    # Sans API REST, ni quotas ni anti-doublon ne sont vérifiables : on signale
    # la panne à brainbot au lieu de terminer en « succès » sans rien publier.
    api_ok, api_detail = check_wp_api_health()
    if not api_ok:
        print(f"    [Site] API WordPress en échec ({api_detail}) : publication suspendue.")
        report_to_orchestrator(
            "error",
            f"Site WordPress en erreur ({api_detail} sur /wp-json/) : publication suspendue, vérifier le site.",
            {"slot": slot, "published_count": 0, "wp_api": api_detail, "executed_commands": command_names},
        )
        return

    # Rubriques : résolution des IDs WordPress par slug. Une rubrique
    # introuvable est sautée (jamais de publication en « Uncategorized »).
    category_ids: dict[str, int] = {}
    missing_categories: list[str] = []
    for slug in CATEGORIES:
        cat_id = get_or_create_category(slug)
        if cat_id is None:
            missing_categories.append(slug)
        else:
            category_ids[slug] = cat_id

    # Quotas journaliers (jour de Paris) : un run répété ou décalé ne republie
    # pas ce qui est déjà paru aujourd'hui. Quota inconnu (None) = pas de publication.
    # Objectifs : Actualité 1, Design 2027 1 (2 articles/jour max).
    day_start_iso, _afternoon_start_iso = paris_day_bounds_utc()
    done_by_slug: dict[str, int] = {}
    for slug, cat_id in category_ids.items():
        count = count_posts_since(day_start_iso, cat_id)
        if count is None:
            print("    [Quota] Comptage impossible (API WordPress) : publication suspendue par prudence.")
            report_to_orchestrator(
                "error",
                "Quota journalier invérifiable (API WordPress) : publication suspendue pour éviter les doublons.",
                {"slot": slot, "published_count": 0, "executed_commands": command_names},
            )
            return
        done_by_slug[slug] = count

    # Rattrapage images : les articles récents sans image à la une en
    # reçoivent une (borné, sans effet sur les quotas ni l'anti-doublon).
    images_backfilled = backfill_missing_featured_images(category_ids)

    # Rattrapage SEO borné : maillage interne renforcé + FAQ sur les
    # articles déjà publiés (3 maximum par run, sélection convergente).
    seo_backfilled = backfill_seo_enrichment()

    existing_titles = get_already_published_titles()
    recent_posts = get_recent_posts_for_internal_linking()
    published_items: list[str] = []
    indexnow_success_count = 0
    indexnow_statuses: list[str] = []

    def _record(results: list[tuple[str, str, bool, str]]) -> None:
        nonlocal indexnow_success_count
        for title, cat, ok, ix_status in results:
            published_items.append(f"[{cat}] {title}")
            indexnow_statuses.append(ix_status)
            if ok:
                indexnow_success_count += 1

    remaining = daily_quota_remaining(done_by_slug)

    # Collecte par rubrique. Les flux généralistes (Motor1, Le Blog Auto,
    # deux premiers flux Actualité) passent par la détection de rubrique ;
    # les flux thématiques Google News forcent leur rubrique.
    candidates_by_slug: dict[str, list[dict]] = {slug: [] for slug in CATEGORIES}
    generalist_sources = ACTUALITE_RSS_SOURCES[:2]
    thematic_sources = ACTUALITE_RSS_SOURCES[2:]
    if any(remaining.get(slug, 0) > 0 for slug in CATEGORIES):
        for item in collect_ranked_candidates(
            generalist_sources,
            existing_titles,
            category_slug=DEFAULT_CATEGORY_SLUG,
            limit_per_feed=8,
            force_category=False,
        ):
            candidates_by_slug[item["category_slug"]].append(item)

    for slug in CATEGORIES:
        if remaining.get(slug, 0) <= 0:
            print(f"    [Info {slug}] Quota du jour déjà rempli ({done_by_slug.get(slug, 0)} article(s)).")
            continue
        sources = thematic_sources if slug == "actualite" else SOURCES_BY_CATEGORY[slug]
        candidates_by_slug[slug].extend(
            collect_ranked_candidates(
                sources,
                existing_titles,
                category_slug=slug,
                limit_per_feed=8,
                force_category=True,
            )
        )
        candidates_by_slug[slug].sort(key=lambda item: item["score"], reverse=True)

    # Publication rubrique par rubrique, dans la limite des quotas restants.
    for slug in CATEGORIES:
        to_publish = remaining.get(slug, 0)
        if to_publish <= 0 or slug not in category_ids:
            continue
        published = publish_up_to(
            candidates_by_slug[slug], to_publish, existing_titles, recent_posts, category_ids
        )
        _record(published)
        done_by_slug[slug] = done_by_slug.get(slug, 0) + len(published)

    details = {
        "slot": slot,
        "published_count": len(published_items),
        "indexnow_indexed_count": indexnow_success_count,
        "indexnow_statuses": indexnow_statuses,
        "articles": published_items,
        "quotas": quotas_snapshot(done_by_slug),
        "images_backfilled": images_backfilled,
        "seo_backfilled": seo_backfilled,
        "executed_commands": command_names,
    }
    if missing_categories:
        details["missing_categories"] = missing_categories

    if published_items:
        summary_msg = (
            f"[{slot}] {len(published_items)} article(s) publié(s) (IndexNow OK: {indexnow_success_count}/{len(published_items)}) : "
            + " | ".join(published_items)
        )
        indexnow_failures = [s for s in indexnow_statuses if s != "ok"]
        if indexnow_failures:
            summary_msg += f" — ⚠️ IndexNow en échec : {', '.join(indexnow_failures)}"
        report_to_orchestrator("ok", summary_msg, details)
    else:
        report_to_orchestrator(
            "ok",
            f"[{slot}] Exécution terminée sans nouvel article publié.",
            details,
        )


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        report_to_orchestrator(
            "error",
            f"Erreur critique dans bot-autodetails : {exc}",
        )
        raise
