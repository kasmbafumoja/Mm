# API chat Gemini

API REST minimale pour discuter avec Gemini (texte et images), prête à être déployée sur Vercel ou lancée en local.

## Contenu

| Fichier | Rôle |
|---|---|
| `app.py` | Point d'entrée Vercel : expose l'instance Flask `app` |
| `api/index.py` | Application Flask : toutes les routes |
| `chat.html` | Page web de chat servie sur `/chat` (et utilisable seule dans un navigateur) |
| `config.json` | Réglages (modèle, température, prompt, historique) — aucune clé dedans |
| `prompt.txt` | Prompt système de l'assistant |
| `server.py` | Lancement local (`python server.py`) |
| `vercel.json` | Durée maximale de la fonction (60 s) |
| `.python-version` | Version Python pour Vercel (3.12) |
| `requirements.txt` | Dépendances (`flask`, `requests`) |
| `.env.example` | Modèle de variables d'environnement |
| `tests/test_api.py` | Tests automatiques (`pytest`) |

## Démarrage local

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export GEMINI_API_KEY=ta_cle_gemini
python server.py
```

Le serveur écoute sur `http://localhost:8080`.

## Déploiement Vercel

Vercel détecte Flask depuis `requirements.txt` et l'instance `app` de `app.py` : aucune commande de build ni dossier de sortie à régler, toutes les routes passent par l'application Flask.

1. Pousser le dossier dans un dépôt GitHub (ou lancer `vercel` depuis le dossier).
2. Sur Vercel : **Add New… > Project**, importer le dépôt. Le framework doit être détecté comme **Flask** ; sinon choisir Flask dans **Framework Preset**.
3. **Settings > Environment Variables** : ajouter `GEMINI_API_KEY` avec ta clé, puis redéployer (un changement de variable ne s'applique qu'au déploiement suivant).
4. Ouvrir `https://<ton-projet>.vercel.app/api/health` : `has_gemini_key: true` et `has_prompt_file: true` confirment que tout est prêt ; la page de chat est sur `https://<ton-projet>.vercel.app/chat`.

En ligne de commande : `npm i -g vercel`, puis `vercel` (ou `vercel --prod`) depuis le dossier du projet, et `vercel dev` pour tester en local.

La clé ne doit jamais être écrite dans un fichier du dépôt : elle est lue uniquement dans la variable d'environnement.

## Routes

### `GET /chat`

Page web de chat : on y écrit un message, la réponse s'affiche. Elle appelle `POST /api/chat` et `GET /api/health` de la même origine ; ouverte comme simple fichier, elle demande l'adresse de l'API dans **Réglages**.

### `GET /api/health`

État du service et présence de la clé et du prompt.

```json
{"status": "success", "service": "healthy", "model": "gemini-3.5-flash-lite", "has_gemini_key": true, "has_prompt_file": true, "config_ok": true, "config_error": null}
```

### `GET /api/models`

Liste des modèles Gemini utilisables avec la clé (ceux qui acceptent `generateContent`), triés par nom. `default` indique le modèle configuré dans `config.json`.

### `POST /api/chat`

```bash
curl -X POST https://<ton-projet>.vercel.app/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"message": "Bonjour, présente-toi en une phrase."}'
```

Réponse :

```json
{"status": "success", "message": "Bonjour, présente-toi en une phrase.", "response": "...", "model": "gemini-3.5-flash-lite", "provider": "gemini", "language": "Français", "timestamp": "..."}
```

Champs acceptés :

| Champ | Type | Description |
|---|---|---|
| `message` | string | Message de l'utilisateur (obligatoire, sauf si `messages` est fourni) |
| `history` | liste | Tours précédents `{"role": "user" \| "assistant", "content": "..."}` ; les rôles `system` sont ignorés et la longueur est limitée par `features.history_limit` |
| `messages` | liste | Format conversation complet `{"role": "user" \| "assistant", "content": "..."}` ; le dernier doit être un message utilisateur, le prompt système reste celui de `prompt.txt` |
| `images` | liste | Jusqu'à 4 images en data URL : `data:image/jpeg;base64,...` |
| `temperature` | nombre | 0 à 2 (défaut : `defaults.temperature`) |
| `max_tokens` | entier | 1 à 8192 (défaut : `defaults.max_tokens`) |

Codes d'erreur : `400` requête invalide, `404` route inconnue, `422` réponse bloquée par Gemini, `500` clé manquante, `502` erreur Gemini ou réseau, `504` délai dépassé (90 s).

## Configuration (`config.json`)

- `model.name` : modèle utilisé, par exemple `gemini-3.5-flash-lite` ou `gemini-3.5-flash`.
- `system_prompt_file` : chemin du prompt système, relatif à la racine (`prompt.txt`).
- `providers.gemini.api_key_env` : nom de la variable d'environnement qui contient la clé (`GEMINI_API_KEY`).
- `features.enable_history` / `history_limit` : active et borne l'historique envoyé par le client.
- `defaults.temperature` / `defaults.max_tokens` : valeurs par défaut.

## Tests

```bash
pip install pytest
python -m pytest -q
```
