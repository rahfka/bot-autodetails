import bot

def test_menu_categories_editoriales():
    assert list(bot.CATEGORIES)==["actualite","design-2027"]
    assert bot.CATEGORIES["actualite"]=={"name":"Actualité","target":1}
    assert bot.CATEGORIES["design-2027"]=={"name":"Design 2027","target":1}

def test_flux_rappels_salons_design_interieur():
    actu=" ".join(bot.ACTUALITE_RSS_SOURCES); design=" ".join(bot.DESIGN_2027_RSS_SOURCES)
    assert "rappel" in actu and "salon" in actu
    assert "2027" in design and "int%C3%A9rieur" in design

def test_classification():
    assert bot.detect_category_slug("Salon auto : concept design dévoilé","habitacle futuriste")=="actualite"
    assert bot.detect_category_slug("Nouvel intérieur 2027","habitacle, console centrale et matériaux")=="design-2027"
    assert bot.detect_category_slug("Rappel pièce de freinage","modèles concernés")=="actualite"

def test_images_categories():
    assert "auto show" in " ".join(bot._CATEGORY_IMAGE_FALLBACKS["actualite"])
    assert "interior" in " ".join(bot._CATEGORY_IMAGE_FALLBACKS["design-2027"])


def test_lien_marchand_non_affilie_retire():
    out=bot.enforce_affiliate_links('<p><a href="https://www.auto-doc.fr/search?keyword=filtre">Filtre</a></p>')
    assert "auto-doc.fr" not in out and "Filtre" in out

def test_lien_affilie_tracke_sponsored():
    out=bot.enforce_affiliate_links('<p><a href="https://dorinebeaumont.com/g/x/?ulp=https://www.auto-doc.fr/search">Pièce</a></p>')
    assert "dorinebeaumont" in out and "sponsored" in out and "nofollow" in out
