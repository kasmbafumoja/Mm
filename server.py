"""Serveur local pour l'API de chat Gemini.

Usage :
    export GEMINI_API_KEY=...
    python server.py
"""

import os

from app import app

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    debug = os.environ.get("FLASK_DEBUG") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
