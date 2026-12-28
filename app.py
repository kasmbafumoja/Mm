"""Point d'entrée Vercel : expose l'instance Flask `app` à la racine du projet.

Vercel détecte Flask depuis `requirements.txt` et cherche `app` dans `app.py`
(ou `index.py`, `server.py`, `main.py`, `wsgi.py`, `asgi.py`) à la racine.
"""

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from api.index import app  # noqa: E402,F401
