"""API de chat Gemini — application Flask prête pour Vercel et exécutable en local.

Routes :
  GET  /            -> état du service
  GET  /chat        -> page web de chat (chat.html)
  GET  /api/health  -> santé, présence de la clé et du prompt
  GET  /api/models  -> modèles Gemini disponibles pour la clé
  POST /api/chat    -> réponse de Gemini à un message
"""

import copy
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import requests
from flask import Flask, Response, request

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
CONFIG_FILE = ROOT_DIR / "config.json"

DEFAULT_CONFIG = {
    "language": "Français",
    "providers": {
        "gemini": {
            "enabled": True,
            "api_key_env": "GEMINI_API_KEY",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
        }
    },
    "features": {"enable_history": True, "history_limit": 16},
    "defaults": {"temperature": 0.7, "max_tokens": 1400},
    "model": {"name": "gemini-3.5-flash-lite"},
    "system_prompt_file": "prompt.txt",
}

DEFAULT_PROMPT = (
    "Tu es un assistant utile, précis et direct. Réponds dans la langue de l'utilisateur."
)

MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 Mo
MAX_MESSAGE_CHARS = 20_000
MAX_IMAGES = 4
GEMINI_TIMEOUT = 90

ROLE_MAP = {"user": "user", "assistant": "model", "model": "model"}
IMAGE_DATA_URL = re.compile(r"^data:image/([a-z0-9.+-]+);base64,(.+)$", re.I | re.S)
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH


# ---------------------------------------------------------------------------
# Utilitaires
# ---------------------------------------------------------------------------


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def json_response(payload, status=200):
    body = json.dumps(payload, ensure_ascii=False)
    return Response(
        body, status=status, content_type="application/json; charset=utf-8"
    )


def error(message):
    return {"status": "error", "message": message}


def load_config():
    """Charge config.json par-dessus les valeurs par défaut.

    Retourne (config, error) : error vaut None si la configuration est saine.
    """
    config = copy.deepcopy(DEFAULT_CONFIG)
    if not CONFIG_FILE.exists():
        return config, None
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return config, f"config.json illisible ({exc}) — valeurs par défaut utilisées."
    if not isinstance(data, dict):
        return config, "config.json doit contenir un objet JSON — valeurs par défaut utilisées."

    for key, value in data.items():
        if isinstance(value, dict) and isinstance(config.get(key), dict):
            config[key] = {**config[key], **value}
        else:
            config[key] = value

    if not isinstance(config.get("model"), dict) or not str(
        config["model"].get("name") or ""
    ).strip():
        config["model"] = copy.deepcopy(DEFAULT_CONFIG["model"])
    return config, None


def gemini_model(config):
    return str((config.get("model") or {}).get("name") or DEFAULT_CONFIG["model"]["name"]).strip()


def gemini_base_url(config):
    provider = (config.get("providers") or {}).get("gemini") or {}
    fallback = DEFAULT_CONFIG["providers"]["gemini"]["base_url"]
    return str(provider.get("base_url") or fallback).rstrip("/")


def resolve_api_key(config):
    """Cherche la clé dans la variable d'environnement configurée, puis les noms usuels."""
    provider = (config.get("providers") or {}).get("gemini") or {}
    names = []
    configured = str(provider.get("api_key_env") or "").strip()
    if configured and ENV_NAME.match(configured):
        names.append(configured)
    for fallback in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if fallback not in names:
            names.append(fallback)
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def resolve_prompt_path(config):
    raw = str(config.get("system_prompt_file") or "prompt.txt").strip() or "prompt.txt"
    path = Path(raw)
    return path if path.is_absolute() else ROOT_DIR / path


def has_prompt_file(config):
    try:
        return bool(resolve_prompt_path(config).read_text(encoding="utf-8").strip())
    except OSError:
        return False


def get_system_prompt(config):
    """Lit le prompt système depuis le fichier configuré ; repli sur un prompt par défaut."""
    try:
        text = resolve_prompt_path(config).read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    return text or DEFAULT_PROMPT


def clamp_number(value, default, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


# ---------------------------------------------------------------------------
# Construction de la requête Gemini
# ---------------------------------------------------------------------------


def text_of(content):
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        pieces = []
        for item in content:
            if isinstance(item, str):
                pieces.append(item)
            elif isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                pieces.append(item["text"])
        return "\n".join(pieces).strip()
    return ""


def sanitize_history(history, config):
    """Garde uniquement les tours user/assistant valides, dans la limite configurée."""
    if not isinstance(history, list):
        return []
    features = config.get("features") or {}
    try:
        limit = int(features.get("history_limit", 16))
    except (TypeError, ValueError):
        limit = 16
    limit = max(0, min(limit, 100))
    if limit == 0:
        return []
    clean = []
    for item in history[-limit:]:
        if not isinstance(item, dict):
            continue
        role = ROLE_MAP.get(str(item.get("role", "")).lower())
        text = text_of(item.get("content"))
        if role and text:
            clean.append({"role": role, "text": text})
    return clean


def collect_turns(config, body):
    """Construit les tours de parole : [{'role': 'user'|'model', 'text': ...}]."""
    raw_messages = body.get("messages")
    if isinstance(raw_messages, list) and raw_messages:
        turns = []
        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            role = ROLE_MAP.get(str(item.get("role", "")).lower())
            text = text_of(item.get("content"))
            if role and text:
                turns.append({"role": role, "text": text})
        return turns

    turns = []
    features = config.get("features") or {}
    if features.get("enable_history", True):
        turns.extend(sanitize_history(body.get("history"), config))
    message = body.get("message")
    if isinstance(message, str) and message.strip():
        turns.append({"role": "user", "text": message.strip()})
    return turns


def merge_consecutive(turns):
    merged = []
    for turn in turns:
        if merged and merged[-1]["role"] == turn["role"]:
            merged[-1]["text"] = merged[-1]["text"] + "\n\n" + turn["text"]
        else:
            merged.append(dict(turn))
    return merged


def parse_images(raw_images):
    """Convertit des data URL d'images (data:image/...;base64,...) en parts Gemini."""
    parts = []
    if not isinstance(raw_images, list):
        return parts
    for item in raw_images[:MAX_IMAGES]:
        if not isinstance(item, str):
            continue
        match = IMAGE_DATA_URL.match(item.strip())
        if not match:
            continue
        subtype = match.group(1).lower()
        subtype = "jpeg" if subtype == "jpg" else subtype
        parts.append({"inlineData": {"mimeType": f"image/{subtype}", "data": match.group(2)}})
    return parts


def build_contents(turns, images):
    contents = []
    for index, turn in enumerate(turns):
        parts = [{"text": turn["text"]}]
        if images and index == len(turns) - 1 and turn["role"] == "user":
            parts.extend(images)
        contents.append({"role": turn["role"], "parts": parts})
    return contents


# ---------------------------------------------------------------------------
# Appel Gemini
# ---------------------------------------------------------------------------


def extract_error_message(response):
    try:
        payload = response.json()
        message = str((payload.get("error") or {}).get("message") or "").strip()
        if message:
            return message
    except ValueError:
        pass
    return (response.text or "").strip()[:300] or "erreur inconnue"


def gemini_text(data):
    pieces = []
    for candidate in data.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content") or {}
        for part in content.get("parts") or []:
            if isinstance(part, dict) and isinstance(part.get("text"), str) and not part.get("thought"):
                pieces.append(part["text"])
    return "\n".join(pieces).strip()


def call_gemini(config, api_key, system_prompt, contents, temperature, max_tokens):
    model = gemini_model(config)
    url = f"{gemini_base_url(config)}/models/{model}:generateContent"
    payload = {
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": int(max_tokens),
        },
    }
    if system_prompt:
        payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

    try:
        response = requests.post(
            url,
            json=payload,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            timeout=GEMINI_TIMEOUT,
        )
    except requests.exceptions.Timeout:
        return {"ok": False, "message": "[Gemini] Délai dépassé.", "status": 504}
    except requests.exceptions.RequestException as exc:
        return {"ok": False, "message": f"[Gemini] Requête impossible : {exc}", "status": 502}

    if not response.ok:
        return {
            "ok": False,
            "message": f"[Gemini] Erreur {response.status_code} : {extract_error_message(response)}",
            "status": 502,
        }

    try:
        data = response.json()
    except ValueError:
        return {"ok": False, "message": "[Gemini] Réponse illisible.", "status": 502}

    text = gemini_text(data)
    if text:
        return {"ok": True, "text": text, "model": model}

    block_reason = (data.get("promptFeedback") or {}).get("blockReason")
    if block_reason:
        return {"ok": False, "message": f"Réponse bloquée par Gemini ({block_reason}).", "status": 422}
    candidates = data.get("candidates") or []
    first = candidates[0] if candidates and isinstance(candidates[0], dict) else {}
    return {"ok": False, "message": f"[Gemini] Réponse vide (finishReason={first.get('finishReason')}).", "status": 502}


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.after_request
def add_cors_headers(response):
    response.headers.setdefault("Access-Control-Allow-Origin", "*")
    response.headers.setdefault("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    response.headers.setdefault("Access-Control-Allow-Headers", "Content-Type, Authorization")
    return response


@app.errorhandler(404)
def handle_not_found(_err):
    return json_response(error("Route introuvable."), 404)


@app.errorhandler(405)
def handle_method_not_allowed(_err):
    return json_response(error("Méthode non autorisée."), 405)


@app.errorhandler(413)
def handle_too_large(_err):
    return json_response(error("Requête trop volumineuse (10 Mo maximum)."), 413)


@app.get("/")
def root():
    config, _config_error = load_config()
    return json_response(
        {
            "status": "success",
            "message": "Gemini Chat API is running",
            "version": "1.0",
            "model": gemini_model(config),
            "routes": ["GET /", "GET /chat", "GET /api/health", "GET /api/models", "POST /api/chat"],
            "timestamp": utc_now(),
        }
    )


@app.get("/chat")
def chat_page():
    page = ROOT_DIR / "chat.html"
    try:
        html = page.read_text(encoding="utf-8")
    except OSError:
        return json_response(error("Page de chat introuvable (chat.html)."), 404)
    return Response(html, status=200, content_type="text/html; charset=utf-8")


@app.get("/api/health")
def health():
    config, config_error = load_config()
    api_key = resolve_api_key(config)
    return json_response(
        {
            "status": "success",
            "service": "healthy" if api_key else "missing_api_key",
            "model": gemini_model(config),
            "has_gemini_key": bool(api_key),
            "has_prompt_file": has_prompt_file(config),
            "config_ok": config_error is None,
            "config_error": config_error,
            "timestamp": utc_now(),
        }
    )


@app.get("/api/models")
def models():
    config, _config_error = load_config()
    api_key = resolve_api_key(config)
    if not api_key:
        return json_response(
            error("Clé API manquante : définis la variable d'environnement GEMINI_API_KEY."),
            500,
        )
    try:
        response = requests.get(
            f"{gemini_base_url(config)}/models",
            headers={"x-goog-api-key": api_key},
            params={"pageSize": 100},
            timeout=30,
        )
    except requests.exceptions.RequestException as exc:
        return json_response(error(f"[Gemini] Requête impossible : {exc}"), 502)
    if not response.ok:
        return json_response(
            error(f"[Gemini] Erreur {response.status_code} : {extract_error_message(response)}"),
            502,
        )
    try:
        payload = response.json()
    except ValueError:
        return json_response(error("[Gemini] Réponse illisible."), 502)

    names = []
    for item in payload.get("models") or []:
        if not isinstance(item, dict):
            continue
        methods = item.get("supportedGenerationMethods") or []
        name = str(item.get("name") or "")
        if name.startswith("models/"):
            name = name[len("models/"):]
        if name and "generateContent" in methods:
            names.append(name)
    names.sort()
    return json_response(
        {
            "status": "success",
            "count": len(names),
            "models": names,
            "default": gemini_model(config),
            "timestamp": utc_now(),
        }
    )


@app.post("/api/chat")
def chat():
    config, _config_error = load_config()

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return json_response(error("Corps de requête invalide : envoie un objet JSON."), 400)

    turns = merge_consecutive(collect_turns(config, body))
    if not turns:
        return json_response(error("Le champ 'message' est requis."), 400)
    if turns[-1]["role"] != "user":
        return json_response(error("Le dernier message doit venir de l'utilisateur."), 400)
    user_input = turns[-1]["text"]
    if len(user_input) > MAX_MESSAGE_CHARS:
        return json_response(
            error(f"Message trop long ({len(user_input)} caractères, maximum {MAX_MESSAGE_CHARS})."),
            400,
        )

    api_key = resolve_api_key(config)
    if not api_key:
        return json_response(
            error("Clé API manquante : définis la variable d'environnement GEMINI_API_KEY."),
            500,
        )

    defaults = config.get("defaults") or {}
    temperature = clamp_number(
        body.get("temperature"),
        clamp_number(defaults.get("temperature"), 0.7, 0.0, 2.0),
        0.0,
        2.0,
    )
    max_tokens = int(
        clamp_number(
            body.get("max_tokens"),
            clamp_number(defaults.get("max_tokens"), 1400, 1, 8192),
            1,
            8192,
        )
    )

    payload_messages = build_contents(turns, parse_images(body.get("images")))
    result = call_gemini(
        config, api_key, get_system_prompt(config), payload_messages, temperature, max_tokens
    )
    if not result.get("ok"):
        return json_response(error(result.get("message", "Erreur Gemini.")), result.get("status", 502))

    return json_response(
        {
            "status": "success",
            "message": user_input,
            "response": result["text"],
            "model": result["model"],
            "provider": "gemini",
            "language": str(config.get("language") or "Français"),
            "timestamp": utc_now(),
        }
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
