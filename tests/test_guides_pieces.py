"""Maillage articles → guides pièces (20/12/2026)."""
import bot


def test_detect_battery_guide():
    guides = bot.detect_parts_guides("Batteries VE : l'Europe rattrape l'Asie")
    assert [g["slug"] for g in guides] == ["batteries"]
    assert guides[0]["url"] == "https://www.autodetails.fr/batteries/"


def test_detect_two_guides_max():
    guides = bot.detect_parts_guides(
        "Freinage régénératif, plaquettes, batterie et filtre à air : l'entretien complet"
    )
    assert len(guides) == 2
    assert guides[0]["slug"] == "freinage"


def test_no_guide_on_unrelated_text():
    assert bot.detect_parts_guides("Le nouveau SUV électrique dévoilé au salon") == []


def test_whole_token_matching():
    # « frein » ne doit pas matcher dans un mot plus long non pertinent.
    assert bot.detect_parts_guides("Un design effréné et audacieux") == []


def test_links_block_includes_guides():
    related = [{"title": "Article lié", "link": "https://www.autodetails.fr/x/"}]
    guides = bot.detect_parts_guides("Changer ses amortisseurs")
    block = bot.build_internal_links_block(related, guides)
    assert "https://www.autodetails.fr/amortisseurs/" in block
    assert "Guide : Amortisseurs" in block


def test_enrich_includes_guides_and_is_idempotent():
    guides = bot.detect_parts_guides("Essuie-glaces : quand changer les balais")
    out = bot.enrich_article_html("<p>Texte.</p>", [], [], guides)
    assert "https://www.autodetails.fr/essuie-glaces/" in out
    assert bot.enrich_article_html(out, [], [], guides) == out


def test_guides_block_marker():
    block = bot.build_guides_block(bot.detect_parts_guides("Filtre à huile et filtration"))
    assert bot.GUIDES_MARKER in block
    assert "https://www.autodetails.fr/filtration/" in block
