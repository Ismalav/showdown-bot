# IAASUKA Next

Bot Pokémon Showdown avec IA (PyTorch) et interface de contrôle web / bureau.

- **Entraînement local** : l'IA joue contre des bots (Random → MaxBasePower → Heuristique) sur un serveur Showdown local, avec un curriculum en 5 phases.
- **Mode en ligne** : l'IA joue sur le ladder officiel de Pokémon Showdown et continue d'apprendre après chaque combat.
- **Interface** : suivi en direct (niveau, winrate, logs), gestion des équipes par format, choix du cerveau (`.pt`), statistiques.

## Lancer (Windows)

Prérequis : [Node.js](https://nodejs.org/) 18+ et [Python](https://www.python.org/downloads/windows/) 3.10 à 3.13.

| Fichier | Effet |
|---|---|
| `LANCER_WEB.bat` | Démarre tout et ouvre l'interface dans le navigateur (http://127.0.0.1:5177) |
| `LANCER_APP.bat` | Même chose dans une fenêtre d'application (Electron) |

Au premier lancement, les dépendances sont installées automatiquement : environnement Python `.venv`, PyTorch, et modules Node. Ça prend quelques minutes.

Sur Mac : `launch-mac.command` / `launch-app-mac.command`.

## Lancer à la main

```bash
npm install
cd runtime/pokemon-showdown && npm install && cd ../..
python -m venv .venv
.venv\Scripts\python -m pip install -r runtime/requirements-dev.txt
npm run start:all        # puis ouvrir http://127.0.0.1:5177
```

## Architecture

```
src/server.ts              Interface web + API (port 5177), démarre les deux services ci-dessous
runtime/pokemon-showdown/  Serveur Showdown local (port 8000) pour l'entraînement
runtime/server.py          Moteur Python / Flask (port 50562) : entraînement, mode en ligne, stats, équipes
runtime/train_local.py     IA : observation, réseau, choix des coups, apprentissage, boucle d'entraînement
runtime/online_runner.py   Session sur le ladder officiel
runtime/models/            Cerveaux sauvegardés (.pt)
public/index.html          Interface
```

Tous les serveurs écoutent uniquement sur `127.0.0.1` : personne d'autre sur le réseau ne peut piloter le bot ni ton compte.

## Tests

```bash
npm test          # vérification TypeScript + tests Python
```

Pour tester le mode en ligne sans le ladder officiel, on peut faire jouer deux instances l'une contre l'autre sur le serveur local :
définir `IAASUKA_SHOWDOWN_WS=ws://localhost:8000/showdown/websocket` avant de lancer `runtime/online_runner.py`.

## Variables d'environnement

| Variable | Défaut | Rôle |
|---|---|---|
| `PORT` | `5177` | Port de l'interface |
| `PYTHON_CMD` | `.venv` détecté | Python à utiliser |
| `AUTO_START_SERVICES` | `0` (`1` avec `start:all`) | Démarrer Showdown + moteur Python automatiquement |
| `IAASUKA_BACKEND_PORT` | `50562` | Port du moteur Python |
| `IAASUKA_SHOWDOWN_WS` | serveur officiel | Serveur utilisé par le mode en ligne |

## Créer l'application installable

- Windows : `npm run app:build:win` (installeur) ou `npm run app:build:win:portable`
- macOS : `npm run app:build`
