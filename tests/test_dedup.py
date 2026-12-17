"""Anti-doublon : similarité par jetons + revérification du titre final.

Même logique que le correctif des doublons A9 du 17/12/2026 sur
bot-actutv09 : le titre publié est réécrit par l'IA (SEO), donc différent
du titre source ; sans revérification après réécriture, le même événement
peut être republié.
"""

import bot
from bot import is_already_published, normalize_text

# Titres WordPress déjà publiés (normalisés comme le bot).
PUBLIES = [
    normalize_text("Renault dévoile la nouvelle Clio hybride"),
    normalize_text("Peugeot 208 électrique : autonomie en hausse"),
    normalize_text("Tesla Model 3 : restylage annoncé"),
]


def test_doublon_exact():
    assert is_already_published("Renault dévoile la nouvelle Clio hybride", PUBLIES)


def test_meme_evenement_titre_reecrit():
    # Même lancement, titre SEO réécrit par l'IA.
    assert is_already_published(
        "La Clio hybride de Renault se dévoile enfin", PUBLIES
    )


def test_titre_source_vs_titre_seo():
    assert is_already_published(
        "Nouvelle Renault Clio hybride : présentation officielle", PUBLIES
    )


def test_modele_different_meme_marque():
    # Autre modèle Renault : ne doit pas être bloqué.
    assert not is_already_published(
        "Renault Austral : un SUV familial restylé", PUBLIES
    )


def test_sujet_sans_rapport():
    assert not is_already_published(
        "Citroën ë-C3 : la citadine électrique abordable arrive", PUBLIES
    )


def test_publish_candidate_bloque_le_doublon_apres_reecriture(monkeypatch):
    """Le titre final réécrit est revérifié : aucun appel WordPress si doublon."""
    monkeypatch.setattr(bot, "fetch_article_context", lambda link, summary: summary)
    monkeypatch.setattr(
        bot,
        "rewrite_article_seo",
        lambda *a, **k: {
            "titre_seo": "Renault dévoile la nouvelle Clio hybride",
            "slug_url": "renault-clio-hybride",
            "nom_categorie": "Nouveautés",
            "slug_categorie": "nouveautes",
            "mots_cles_seo": [],
            "focus_keyword": "renault clio",
            "mot_cle_photo": "renault clio",
            "meta_description": "x",
            "contenu_html": "<p>x</p>",
        },
    )

    def _interdit(*a, **k):  # aucun effet de bord ne doit avoir lieu
        raise AssertionError("appel interdit pour un doublon")

    monkeypatch.setattr(bot.requests, "post", _interdit)

    item = {
        "title": "Présentation de la Clio hybride",
        "summary": "s",
        "link": "https://x.test/a",
        "score": 5,
        "category_slug": "nouveautes",
        "source_name": "x.test",
    }
    title, cat, indexed, status = bot.publish_candidate(
        item, list(PUBLIES), [], {"nouveautes": 3}
    )
    assert title is None and cat is None and status == "doublon"


def test_publish_candidate_bloque_slug_deja_pris(monkeypatch):
    """Un slug déjà publié bloque même si le titre final diffère."""
    monkeypatch.setattr(bot, "fetch_article_context", lambda link, summary: summary)
    monkeypatch.setattr(
        bot,
        "rewrite_article_seo",
        lambda *a, **k: {
            "titre_seo": "Un titre totalement différent sur autre chose",
            "slug_url": "renault-clio-hybride",
            "nom_categorie": "Nouveautés",
            "slug_categorie": "nouveautes",
            "mots_cles_seo": [],
            "focus_keyword": "x",
            "mot_cle_photo": "x",
            "meta_description": "x",
            "contenu_html": "<p>x</p>",
        },
    )
    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("appel interdit")))
    bot.PUBLISHED_SLUGS.add("renault-clio-hybride")
    try:
        item = {
            "title": "Autre sujet automobile",
            "summary": "s",
            "link": "https://x.test/b",
            "score": 5,
            "category_slug": "nouveautes",
            "source_name": "x.test",
        }
        title, cat, indexed, status = bot.publish_candidate(
            item, list(PUBLIES), [], {"nouveautes": 3}
        )
        assert title is None and status == "doublon"
    finally:
        bot.PUBLISHED_SLUGS.discard("renault-clio-hybride")
