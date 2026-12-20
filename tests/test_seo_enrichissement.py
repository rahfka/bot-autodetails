"""Enrichissement SEO : maillage interne renforcé + FAQ structurée.

État mesuré le 20/12/2026 : un seul lien interne par article
(blockquote du LLM), aucune FAQ. Les fonctions testées ici sont pures.
"""
import json
import re

import bot


POSTS = [
    {"id": 88, "title": "Article A", "link": "https://www.autodetails.fr/a/", "categories": [4]},
    {"id": 85, "title": "Article B", "link": "https://www.autodetails.fr/b/", "categories": [3]},
    {"id": 82, "title": "Article C", "link": "https://www.autodetails.fr/c/", "categories": [2]},
    {"id": 79, "title": "Article D", "link": "https://www.autodetails.fr/d/", "categories": [2]},
    {"id": 76, "title": "Article E", "link": "https://www.autodetails.fr/e/", "categories": [2]},
]

FAQ_OK = [
    {"q": "Quelle est l'autonomie annoncée ?", "a": "L'article indique une autonomie mesurée selon le cycle européen, avec une valeur qui dépend de la version choisie et des conditions de conduite réelles."},
    {"q": "Quand le modèle arrive-t-il en concession ?", "a": "La commercialisation est annoncée dans le courant de l'année, avec des premières livraisons prévues peu après l'ouverture des commandes en France."},
]


def test_select_related_same_category_first():
    rel = bot.select_related_posts(POSTS, category_id=2, exclude_id=82, limit=3)
    assert [p["id"] for p in rel] == [79, 76, 88]


def test_select_related_excludes_self_and_link():
    rel = bot.select_related_posts(POSTS, exclude_link="https://www.autodetails.fr/a/", limit=3)
    assert 88 not in [p["id"] for p in rel]


def test_internal_links_block_escapes_titles():
    block = bot.build_internal_links_block(
        [{"title": 'Titre <b>"x"</b>', "link": "https://www.autodetails.fr/x/?a=1&b=2"}]
    )
    assert "<b>" not in block
    assert "&lt;b&gt;" in block
    assert "a=1&amp;b=2" in block
    assert block.startswith("<h2>À lire aussi</h2>")


def test_sanitize_faq_filters_bad_items():
    raw = [
        {"q": "Sans point d'interrogation", "a": "Réponse suffisamment longue pour passer le filtre de longueur minimal requis ici."},
        {"q": "Trop courte ?", "a": "Oui."},
        {"q": "Quelle est l'autonomie annoncée ?", "a": "L'article indique une autonomie mesurée selon le cycle européen, avec une valeur qui dépend de la version choisie et des conditions de conduite réelles."},
        {"q": "Quelle est l'autonomie annoncée ?", "a": "Doublon de la question précédente, qui doit être écarté par la déduplication sur la question normalisée."},
        "pas un dict",
    ]
    faq = bot.sanitize_faq(raw)
    assert len(faq) == 1
    assert faq[0]["q"].startswith("Quelle est")


def test_faq_block_contains_valid_faqpage_schema():
    block = bot.build_faq_block(FAQ_OK)
    assert "<h2>Questions fréquentes</h2>" in block
    m = re.search(r'application/ld\+json">(.*?)</script>', block, re.S)
    schema = json.loads(m.group(1))
    assert schema["@type"] == "FAQPage"
    assert len(schema["mainEntity"]) == 2
    assert schema["mainEntity"][0]["acceptedAnswer"]["text"] == FAQ_OK[0]["a"]


def test_enrich_is_idempotent_and_adds_marker():
    html = "<p>Corps de l'article.</p>"
    once = bot.enrich_article_html(html, POSTS[:2], FAQ_OK)
    assert bot.SEO_ENRICH_MARKER in once
    assert once.count("autodetails.fr/") >= 2
    twice = bot.enrich_article_html(once, POSTS[:2], FAQ_OK)
    assert twice == once


def test_enrich_without_content_adds_nothing():
    html = "<p>Corps.</p>"
    assert bot.enrich_article_html(html, [], []) == html


def test_newsarticle_replacement_keeps_faqpage():
    """Le remplacement du schéma provisoire ne doit pas écraser la FAQPage."""
    faq_script = bot.build_faq_block(FAQ_OK)
    content = (
        '<p>Texte.</p>\n<script type="application/ld+json">{"@type":"NewsArticle"}</script>\n'
        + faq_script
    )
    new_schema = '<script type="application/ld+json">{"@type":"NewsArticle","headline":"X"}</script>'
    out = re.sub(
        r'<script type="application/ld\+json">.*?</script>',
        new_schema,
        content,
        count=1,
        flags=re.DOTALL,
    )
    assert '"headline":"X"' in out
    assert "FAQPage" in out
