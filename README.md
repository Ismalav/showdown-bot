# IAASUKA Next

Bot Pokémon Showdown avec une IA qui apprend (PyTorch), et une application Windows avec mises à jour intégrées.
> Le code de l'application est dans le dossier [`showdown github/`](showdown%20github/).

## Installer (Windows)

Télécharge `IAASUKA-Next-Setup-<version>.exe` dans les [Releases](https://github.com/Ismalav/showdown-bot/releases/latest), puis lance-le.

- Au **premier lancement**, l'application installe son moteur IA (Python + PyTorch, environ 300 Mo, quelques minutes). Une connexion internet est nécessaire.
- **Mises à jour** : quand une nouvelle version est publiée, un encart « Mise à jour disponible » apparaît dans l'application. « Installer et redémarrer » suffit.
- Tes cerveaux, statistiques et équipes sont dans `%APPDATA%\iaasuka-next\data`. Les mises à jour n'y touchent jamais.

## L'IA (v3)

| | Ancienne IA (v2) | IAASUKA v3 |
|---|---|---|
| Victoires contre le bot heuristique de référence | 15 % | ~50 % (voir `iaasuka_v3_best.pt.json`) |
| Ce que voit le réseau | 50 valeurs, dont l'efficacité des types toujours à 0 (bug) | ~210 valeurs : dégâts estimés de chaque attaque, KO possibles, vitesse, menace adverse pour chaque remplaçant, terrain, pièges… |
| Actions | 4 attaques + 6 changements | 4 attaques, 4 attaques + Téracristal, 5 changements (actions impossibles masquées) |
| Apprentissage | REINFORCE combat par combat, récompense de victoire jamais apprise | Imitation d'un expert, puis PPO sur des lots de 256 combats joués en parallèle |
| Sauvegarde | Un fichier par checkpoint (300+ fichiers) | `iaasuka_v3_best.pt` n'est remplacé que s'il gagne plus souvent lors d'une évaluation de 400 combats |

Entraînement (onglet *Entraînement*) :
1. **Imitation** : le réseau apprend à jouer comme un joueur heuristique solide (≈ 90 % de coups identiques).
2. **Renforcement** : il joue contre un mélange d'adversaires (heuristique, MaxBasePower, aléatoire, ses meilleures versions précédentes) et s'améliore à partir des résultats.
3. **Évaluation** tous les N combats : 400 combats contre l'heuristique. Le niveau affiché est ce taux de victoire.

En ligne, le cerveau v3 joue son meilleur coup. Si l'apprentissage en ligne est activé, il apprend dans une copie (`iaasuka_v3_online.pt`) : le cerveau `best` n'est jamais abîmé par une mauvaise série.

### Spécialisation BSS Reg M-D

L'IA s'entraîne aussi en **[Gen 9 Champions] BSS Reg M-D** (`gen9championsbssregmd`, 3 sur 6 en simple).

- Peu de replays publics de bon niveau existent pour ce format : les équipes adverses sont générées à partir des statistiques Smogon (Reg M-C), puis l'IA progresse par renforcement.
- Cerveaux BSS : `iaasuka_v3_bss_*.pt` (le cerveau Random Battle reste `iaasuka_v3_best.pt`).
- Équipe testée pour l'IA : `runtime/teams/iaasuka-bss-claude.txt` (69 % de victoires contre le bot de référence).
- En ligne : calculateur de dégâts (calc Smogon) et réflexes de KO / changement quand aucune attaque ne fait de dégâts.

Prévu : le format en double (VGC 2026 Reg M-D), que l'IA v3 ne gère pas encore.

## Développement

```bash
npm install
cd runtime/pokemon-showdown && npm install && cd ../..
python -m venv .venv
.venv\Scripts\python -m pip install -r runtime/requirements-dev.txt
npm run start:all        # interface web sur http://127.0.0.1:5177
npm run app:dev          # même chose dans la fenêtre de l'application
npm test                 # vérification TypeScript + tests Python
```

`LANCER_WEB.bat` / `LANCER_APP.bat` font l'installation et le lancement en un double-clic depuis le dépôt.

### Publier une nouvelle version

```bash
npm run release                       # 2.0.0 -> 2.0.1
npm run release -- minor "Notes…"     # 2.0.1 -> 2.1.0 avec notes de version
```

Le script construit l'installeur et l'archive de mise à jour, puis crée la release GitHub (`gh` doit être connecté). Les applications installées proposent la mise à jour dans les 6 heures, ou au prochain lancement.

Le cerveau livré avec l'application est `runtime/models/iaasuka_v3_best.pt`.

## Architecture

```
electron/main.cjs          Application : écran de démarrage, installation de Python, fenêtre, mises à jour
electron/python-setup.cjs  Installe Python + PyTorch dans %LOCALAPPDATA%\IAASUKA\python (une seule fois)
electron/updater.cjs/.ps1  Mise à jour depuis les releases GitHub
src/server.ts              Interface + API (port 5177), lance Showdown et le moteur IA
runtime/pokemon-showdown/  Serveur Showdown local (port 8000) pour l'entraînement
runtime/server.py          Moteur IA (port 50562) : entraînement, mode en ligne, stats, équipes
runtime/ai/                IA v3 : encodage du combat, réseau, joueur, PPO
runtime/train_v3.py        Entraînement v3
runtime/online_runner.py   Session sur le ladder officiel
runtime/train_local.py     Ancienne IA (v2), conservée pour les anciens cerveaux
public/                    Interface (index.html, app.js, i18n.js, app.css)
```

Tous les serveurs écoutent uniquement sur `127.0.0.1`.

## À propos

Projet créé par Ismalav. Une IA a aidé à la création de l'application.
