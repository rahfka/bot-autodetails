"""Schedule de secours du workflow cron.yml : créneaux impairs 7h-21h Paris.

GitHub planifie en UTC : il faut un cron hiver (Paris UTC+1) et un cron
été (Paris UTC+2), plus la garde saison qui écarte le cron hors saison
(sinon les deux crons réunis donneraient un run toutes les heures).
"""

import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

CRON_YML = (
    Path(__file__).resolve().parents[1] / ".github" / "workflows" / "cron.yml"
).read_text(encoding="utf-8")

PARIS = ZoneInfo("Europe/Paris")
CRENEAUX_IMPAIRS = [7, 9, 11, 13, 15, 17, 19, 21]


def _crons() -> list[str]:
    return re.findall(r'-\s+cron:\s*"([^"]+)"', CRON_YML)


def _heures_paris(cron: str, jour: datetime) -> list[int]:
    minute, heures = cron.split()[0], cron.split()[1]
    assert minute == "0"
    return sorted(
        datetime(
            jour.year, jour.month, jour.day, int(h), tzinfo=timezone.utc
        )
        .astimezone(PARIS)
        .hour
        for h in heures.split(",")
    )


def test_deux_crons_hiver_et_ete():
    assert _crons() == [
        "0 6,8,10,12,14,16,18,20 * * *",
        "0 5,7,9,11,13,15,17,19 * * *",
    ]


def test_cron_hiver_creneaux_impairs_paris():
    hiver = datetime(2027, 1, 15, tzinfo=timezone.utc)  # Paris UTC+1
    assert _heures_paris(_crons()[0], hiver) == CRENEAUX_IMPAIRS


def test_cron_ete_creneaux_impairs_paris():
    ete = datetime(2027, 7, 15, tzinfo=timezone.utc)  # Paris UTC+2
    assert _heures_paris(_crons()[1], ete) == CRENEAUX_IMPAIRS


def test_garde_saison_et_concurrency():
    # La garde compare le cron déclencheur à l'offset Paris du moment et
    # conditionne toutes les étapes suivantes (checkout, Python, bot).
    assert "github.event.schedule" in CRON_YML
    assert "TZ=Europe/Paris date +%z" in CRON_YML
    assert CRON_YML.count("if: steps.garde.outputs.run == 'true'") == 4
    # Jamais deux runs en parallèle (quota compté en début de run).
    assert "group: bot-autodetails" in CRON_YML
    assert "cancel-in-progress: false" in CRON_YML
    # Le dispatch manuel/brainbot reste possible.
    assert "workflow_dispatch:" in CRON_YML
