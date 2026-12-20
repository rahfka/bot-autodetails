"""Régression du 20/12/2026 : le remplacement du schéma NewsArticle
provisoire écrasait le script FAQPage (premier dans le contenu) et
dupliquait le NewsArticle sur les articles du jour."""
import re

import bot

FAQ_SCRIPT = '<script type="application/ld+json">{"@type": "FAQPage", "mainEntity": []}</script>'
NEWS_SCRIPT = '<script type="application/ld+json">{"@type": "NewsArticle", "headline": "x"}</script>'


def test_remplacement_ne_touche_que_newsarticle():
    content = f"<p>texte</p>{FAQ_SCRIPT}{NEWS_SCRIPT}"
    updated = '<script type="application/ld+json">{"@type": "NewsArticle", "headline": "y"}</script>'
    out = re.sub(
        r'<script type="application/ld\+json">(?:(?!</script>).)*?"NewsArticle"(?:(?!</script>).)*?</script>',
        updated,
        content,
        count=1,
        flags=re.DOTALL,
    )
    assert '"FAQPage"' in out
    assert out.count('"NewsArticle"') == 1
    assert '"headline": "y"' in out


def test_reparation_dedoublonne_et_reconstruit_faqpage():
    content = (
        "<p>texte</p>"
        "<h2>Questions fréquentes</h2>"
        "<h3>Quel prix ?</h3><p>419 €.</p>"
        "<h3>Quand ?</h3><p>Après l'achat.</p>"
        f"{NEWS_SCRIPT}{NEWS_SCRIPT}"
    )
    out = bot.repair_article_schemas(content)
    assert out.count('"NewsArticle"') == 1
    assert '"FAQPage"' in out
    assert "Quel prix ?" in out.split('"FAQPage"')[1]


def test_reparation_idempotente():
    content = f"<p>texte</p>{FAQ_SCRIPT}{NEWS_SCRIPT}"
    assert bot.repair_article_schemas(content) == content
    once = bot.repair_article_schemas(
        "<h2>Questions fréquentes</h2><h3>Q ?</h3><p>R.</p>" + NEWS_SCRIPT + NEWS_SCRIPT
    )
    assert bot.repair_article_schemas(once) == once
