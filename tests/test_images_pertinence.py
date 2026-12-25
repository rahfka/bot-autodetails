import importlib.util, os, sys, types
os.environ.setdefault("WP_URL", "https://example.invalid")
os.environ.setdefault("WP_USER", "test")
os.environ.setdefault("WP_APP_PASS", "test")
spec = importlib.util.spec_from_file_location("ad_bot", os.path.join(os.path.dirname(__file__), "..", "bot.py"))
bot = importlib.util.module_from_spec(spec)
sys.modules.setdefault("feedparser", types.ModuleType("feedparser"))
spec.loader.exec_module(bot)


def test_train_rejete():
    assert not bot._image_title_relevant("File:DD51 PP SalonCar Naniwa Bantan-Line.jpg", "Salon car")


def test_epave_rejetee():
    assert not bot._image_title_relevant("File:Abandoned car in Marine Park (10852p).jpg", "Voitures car")


def test_suv_accepte():
    assert bot._image_title_relevant("File:GMC Hummer EV SUV 001.jpg", "SUV car")


def test_motcle_marque_sans_salon():
    post = {"title": {"rendered": "Découvrez les concept-cars nouveaux du Salon Bruxelles"}, "categories": [3]}
    assert bot._backfill_keyword_for_post(post, {3: "design-2027"}) == "futuristic car interior"
    post2 = {"title": {"rendered": "Le nouveau SUV électrique Volkswagen cartonne en Chine"}, "categories": [2]}
    assert bot._backfill_keyword_for_post(post2, {2: "actualite"}) == "Volkswagen car"


def test_image_1919_rejetee():
    assert bot._image_is_vintage("File:1919 Ford Model T touring car.jpg")
    assert not bot._image_title_relevant("File:1919 Ford Model T touring car.jpg", "electric car")
    assert not bot._image_is_vintage("File:2024 Volkswagen ID.4 electric car.jpg")
