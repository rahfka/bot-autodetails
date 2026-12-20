"""Les liens internes vont au milieu de l'article, la FAQ reste en fin."""
from bot import insert_block_middle, enrich_article_html, SEO_ENRICH_MARKER


def _article(n=6):
    return "\n".join(f"<p>Paragraphe {i} du corps de l'article, assez long pour compter.</p>" for i in range(1, n + 1))


def test_insertion_au_milieu():
    out = insert_block_middle(_article(6), "<h2>À lire aussi</h2>")
    avant, apres = out.split("<h2>À lire aussi</h2>")
    assert avant.count("</p>") >= 2
    assert apres.count("</p>") >= 1


def test_enrich_liens_milieu_faq_fin():
    related = [{"id": 1, "title": "Article lié", "link": "https://www.autodetails.fr/x/"}]
    faq = [{"q": "Question ?", "a": "Réponse complète et factuelle."}]
    out = enrich_article_html(_article(6), related, faq)
    assert SEO_ENRICH_MARKER in out
    avant_liens, apres_liens = out.split("À lire aussi")
    assert avant_liens.count("</p>") >= 2
    assert "Questions fréquentes" in apres_liens or "faq" in out.lower()
    # La FAQ reste après le dernier paragraphe du corps.
    assert out.rindex("Question ?") > out.rindex("Paragraphe 6")


def test_enrich_idempotent():
    related = [{"id": 1, "title": "Article lié", "link": "https://www.autodetails.fr/x/"}]
    out1 = enrich_article_html(_article(6), related, [])
    out2 = enrich_article_html(out1, related, [])
    assert out1 == out2
