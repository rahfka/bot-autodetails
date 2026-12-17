"""Valeurs d'environnement factices pour importer bot.py en test.

bot.py lit WP_URL / WP_USER / WP_APP_PASSWORD dès l'import : on pose des
valeurs de test avant tout import du module. Aucun appel réseau n'est fait ici.
"""

import os

os.environ.setdefault("WP_URL", "https://example.test")
os.environ.setdefault("WP_USER", "test-user")
os.environ.setdefault("WP_APP_PASSWORD", "test-pass")
