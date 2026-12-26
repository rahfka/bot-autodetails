"""Anti-plagiat : reformulation originale stricte + contrôle n-grammes.

Le prompt impose faits seulement, structure/angle propres, aucune suite
de plus de 6 mots reprise de la source, citations courtes attribuées
seulement. Avant publication, l'article (titre, méta, corps, FAQ) est
comparé au texte source fourni au modèle : plus longue suite commune
> 12 mots, au moins 2 suites d'au moins 10 mots, ou plus de 4 % de
mots couverts par des 7-grammes partagés = blocage fail-closed après
une relance unique. Une FAQ de secours qui recopie est retirée.
"""

import json

import pytest

import bot
from bot import evaluer_similarite_source

SOURCE = (
    "Le constructeur a annoncé le rappel de 45000 exemplaires de son SUV "
    "compact en raison d'un défaut de fixation du siège conducteur "
    "susceptible de se desserrer progressivement au fil des kilomètres. "
    "Les véhicules concernés ont été produits entre mars 2023 et "
    "novembre 2024 dans l'usine de Palencia, en Espagne. Les "
    "propriétaires seront contactés par courrier recommandé et invités "
    "à prendre rendez-vous dans le réseau de la marque, où la "
    "vérification et le remplacement des vis de fixation seront "
    "effectués gratuitement en moins d'une heure selon le constructeur. "
    "Aucun accident lié à ce défaut n'a été signalé à ce jour."
)

PHRASE_COPIEE = (
    "en raison d'un défaut de fixation du siège conducteur susceptible "
    "de se desserrer progressivement au fil des kilomètres"
)


def _remplissage(n: int, prefixe: str) -> str:
    return " ".join(f"{prefixe}{i}" for i in range(n))


def test_copie_integrale_bloquee():
    metriques = evaluer_similarite_source(SOURCE, SOURCE)
    assert metriques["bloque"]
    assert metriques["plus_longue_suite"] > bot.PLAGIAT_SUITE_MAX_MOTS
    assert metriques["part_recopiee"] > 0.9


def test_reformulation_originale_passe():
    article = (
        "45000 SUV compact rappelés : c'est la fixation du siège "
        "conducteur qui pose problème, ses vis pouvant prendre du jeu "
        "avec les kilomètres. Sont visés les exemplaires sortis de "
        "l'usine espagnole de Palencia entre mars 2023 et novembre 2024. "
        "Chaque propriétaire recevra un courrier recommandé l'invitant "
        "à passer dans le réseau de la marque : contrôle et "
        "remplacement des vis y seront gratuits, pour une intervention "
        "annoncée de moins d'une heure. À ce jour, aucun accident n'est "
        "à déplorer en lien avec ce défaut."
    )
    metriques = evaluer_similarite_source(article, SOURCE)
    assert not metriques["bloque"], metriques
    assert metriques["plus_longue_suite"] <= bot.PLAGIAT_SUITE_MAX_MOTS


def test_une_phrase_copiee_dans_un_long_article_bloque():
    article = (
        _remplissage(300, "propre")
        + " "
        + PHRASE_COPIEE
        + " "
        + _remplissage(300, "redaction")
    )
    metriques = evaluer_similarite_source(article, SOURCE)
    assert metriques["part_recopiee"] < bot.PLAGIAT_PART_MAX
    assert metriques["plus_longue_suite"] >= 18
    assert metriques["bloque"]


def test_copie_diffuse_par_morceaux_bloquee_par_la_part():
    source = " ".join(f"source{i}" for i in range(400))
    morceaux = [
        " ".join(f"source{i}" for i in range(debut, debut + 8))
        for debut in (0, 50, 100, 150, 200, 250)
    ]
    article = " ".join(
        f"{_remplissage(25, f'propre{k}_')} {morceau}"
        for k, morceau in enumerate(morceaux)
    )
    metriques = evaluer_similarite_source(article, source)
    assert metriques["plus_longue_suite"] == 8
    assert metriques["suites_longues"] == 0
    assert metriques["part_recopiee"] > bot.PLAGIAT_PART_MAX
    assert metriques["bloque"]


def test_citation_courte_entre_guillemets_exclue():
    article = (
        _remplissage(200, "propre")
        + " « aucun accident lié à ce défaut n'a été signalé », "
        "a précisé le constructeur. "
        + _remplissage(200, "redaction")
    )
    metriques = evaluer_similarite_source(article, SOURCE)
    assert not metriques["bloque"], metriques


def test_citation_trop_longue_bloquee():
    article = (
        _remplissage(200, "propre")
        + f" « {PHRASE_COPIEE} », a précisé le constructeur. "
        + _remplissage(200, "redaction")
    )
    assert evaluer_similarite_source(article, SOURCE)["bloque"]


def test_copie_sans_accents_ni_casse_detectee():
    article = (
        _remplissage(200, "propre")
        + " EN RAISON D'UN DEFAUT DE FIXATION DU SIEGE CONDUCTEUR "
        "SUSCEPTIBLE DE SE DESSERRER PROGRESSIVEMENT "
        + _remplissage(200, "redaction")
    )
    assert evaluer_similarite_source(article, SOURCE)["bloque"]


def test_source_trop_courte_controle_limite_sans_blocage():
    metriques = evaluer_similarite_source(SOURCE, "Rappel de SUV compact.")
    assert metriques["controle_limite"]
    assert not metriques["bloque"]


def test_bloc_maillage_interne_exclu():
    article = (
        "<p><strong>Chapô propre.</strong></p>"
        "<blockquote><em>À lire aussi : "
        f"<a href='https://example.test/x'>{PHRASE_COPIEE}</a></em></blockquote>"
        f"<p>{_remplissage(200, 'propre')}</p>"
    )
    assert not evaluer_similarite_source(article, SOURCE)["bloque"]


# ------------------------------------------------------------- intégration
def _article_json(avec_copie: bool, avec_faq: bool = True) -> str:
    copie = f"<p>Le rappel intervient {PHRASE_COPIEE}.</p>" if avec_copie else ""
    contenu = (
        f"<p><strong>SUV compact rappelé : {_remplissage(60, 'chapo')}</strong></p>"
        "<h2>L'essentiel à retenir</h2><ul><li>Point un développé ici.</li></ul>"
        f"<h2>Modèles concernés</h2><p>{_remplissage(200, 'modeles')}</p>"
        f"{copie}"
        f"<h2>Démarche pour les propriétaires</h2><p>{_remplissage(200, 'demarche')}</p>"
    )
    article = {
        "titre_seo": "Rappel SUV compact : le siège conducteur en cause",
        "slug_url": "rappel-suv-compact-siege",
        "meta_description": (
            "45000 SUV compact rappelés pour un défaut de fixation du "
            "siège conducteur : modèles concernés et démarche à suivre."
        ),
        "mots_cles_seo": ["SUV compact", "Rappel", "Siège conducteur"],
        "contenu_html": contenu,
        "mot_cle_photo": "car seat",
        "nom_categorie": "Actualité",
    }
    if avec_faq:
        article["faq"] = [
            {
                "q": "Que doivent faire les propriétaires concernés ?",
                "a": (
                    "Attendre le courrier du constructeur puis prendre "
                    "rendez-vous dans le réseau pour la vérification "
                    "gratuite des vis de fixation du siège conducteur."
                ),
            }
        ]
    return json.dumps(article)


def _run(monkeypatch, responses):
    calls = []

    def fake_llm(prompt):
        calls.append(prompt)
        return responses[min(len(calls) - 1, len(responses) - 1)]

    monkeypatch.setattr(bot, "call_llm_json", fake_llm)
    result = bot.rewrite_article_seo(
        "Rappel massif d'un SUV compact pour un siège défectueux",
        SOURCE,
        "https://example.test",
        [],
        "actualite",
    )
    return result, calls


def test_prompt_impose_originalite_stricte(monkeypatch):
    _, calls = _run(monkeypatch, [_article_json(False)])
    prompt = calls[0]
    assert "ORIGINALITÉ STRICTE (ANTI-PLAGIAT)" in prompt
    assert "plus de 6 mots consécutifs" in prompt
    assert "propre structure et ton propre angle" in prompt
    assert "citation courte, 12 mots maximum" in prompt
    assert "attribuée nommément à la personne" in prompt
    assert "contrôle automatique" in prompt


def test_copie_puis_reecriture_propre_publie(monkeypatch):
    result, calls = _run(
        monkeypatch, [_article_json(True), _article_json(False)]
    )
    assert len(calls) == 2
    assert "IMPORTANT ANTI-PLAGIAT" in calls[1]
    assert "defaut de fixation du siege conducteur" in calls[1]
    assert result["titre_seo"]


def test_copie_persistante_bloquee_fail_closed(monkeypatch):
    calls = []

    def fake_llm(prompt):
        calls.append(prompt)
        return _article_json(True)

    monkeypatch.setattr(bot, "call_llm_json", fake_llm)
    with pytest.raises(ValueError, match="anti-plagiat"):
        bot.rewrite_article_seo(
            "Rappel massif d'un SUV compact pour un siège défectueux",
            SOURCE,
            "https://example.test",
            [],
            "actualite",
        )
    assert len(calls) == 2


def test_faq_de_secours_qui_recopie_est_retiree(monkeypatch):
    faq_copiee = json.dumps(
        {
            "faq": [
                {
                    "q": "Pourquoi ce rappel est-il organisé ?",
                    "a": (
                        f"Le rappel intervient {PHRASE_COPIEE}, ce qui "
                        "impose une vérification rapide dans le réseau."
                    ),
                }
            ]
        }
    )
    result, calls = _run(
        monkeypatch, [_article_json(False, avec_faq=False), faq_copiee]
    )
    # 1 rédaction propre + 1 FAQ de secours, retirée par le contrôle.
    assert len(calls) == 2
    assert "questions fréquentes" in calls[1]
    assert "desserrer progressivement" not in result["contenu_html"]
    assert "Questions fréquentes" not in result["contenu_html"]
