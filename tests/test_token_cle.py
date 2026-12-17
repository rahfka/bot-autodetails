"""La demande de clé à brainbot doit présenter le token par bot (X-Bot-Token),
jamais le secret partagé (refusé en 403 par brainbot)."""
import importlib
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _bot(monkeypatch, token="jeton-test"):
    monkeypatch.setenv("BRAINBOT_URL", "https://brainbot.example")
    monkeypatch.setenv("BRAINBOT_BOT_TOKEN", token)
    monkeypatch.setenv("ORCHESTRATOR_SECRET", "secret-partage")
    import bot
    return importlib.reload(bot)


def test_request_key_utilise_x_bot_token(monkeypatch):
    bot = _bot(monkeypatch)
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"status": "ok", "key": "cle-llm-test"}
    with patch.object(bot.requests, "get", return_value=resp) as get:
        cle = bot.request_key_from_orchestrator("openrouter", "")
    assert cle == "cle-llm-test"
    headers = get.call_args.kwargs["headers"]
    assert headers.get("X-Bot-Token") == "jeton-test"
    assert "secret-partage" not in str(headers)


def test_sans_token_aucun_appel_brainbot(monkeypatch):
    bot = _bot(monkeypatch, token="")
    with patch.object(bot.requests, "get") as get:
        cle = bot.request_key_from_orchestrator("groq", "cle-env")
    assert cle == "cle-env"
    get.assert_not_called()
