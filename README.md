# lynx-mcp

Serveur MCP local qui permet à Claude de lire et de modifier le projet ouvert dans
[LYNX SHARE](https://github.com/Ka1-S/LYNX-SHARE), par son API distante intégrée (`lynx-control/1`).

Projet personnel **non officiel**, sans lien avec les auteurs de LYNX. Testé avec LYNX SHARE 0.1.34 bêta
(version Microsoft Store) sous Windows 11. macOS et Linux sont prévus dans le code, mais pas testés.

## Activer et couper l'accès

L'API est désactivée par défaut dans LYNX, et ce serveur ne l'active jamais lui-même.

**Activer :** dans LYNX, *Options › Réglages généraux…*, cocher **« Laisser d'autres applis de ce PC
contrôler LYNX (API distante) »**. Un indicateur s'affiche sous la barre d'outils tant que l'accès est ouvert.

**Couper :** décocher la même case, ou fermer LYNX. L'accès s'arrête aussitôt : LYNX ferme le port et
supprime son fichier de connexion. À la prochaine activation, le jeton sera différent.

## Ce que l'accès permet

Tant que la case est cochée, un programme lancé **par ton compte sur ce PC** peut lire et modifier le projet
ouvert, comme si tu étais devant l'écran. Rien n'est exposé au réseau : LYNX n'écoute que sur `127.0.0.1`.

| Possible | Impossible par l'API |
|---|---|
| Lire tout le projet (notes, mixer, playlist, réglages de plugins) | Enregistrer le projet |
| Changer tempo, patterns, notes, clips, niveaux | Changer les réglages de LYNX |
| Charger ou retirer instruments et effets déjà connus de LYNX | Ajouter un nouveau sample ou un nouveau chemin |
| Lire, arrêter, annuler, rétablir | Écouter le résultat |

Rien n'est définitif avant que **tu** enregistres dans LYNX. Pour un morceau important, travaille sur une copie.

LYNX range un jeton secret dans un fichier que seul ton compte peut lire. Le serveur le lit à chaque appel,
s'en sert pour l'authentification, et ne le montre jamais : ni à Claude, ni dans un journal, ni dans une erreur.
Ne partage pas ce fichier (`connection.json`).

Ce que Claude lit du projet (noms, notes, réglages) part dans la conversation, comme le reste de vos échanges.

## Installation

Python 3.11 ou plus récent, et Claude Code.

```powershell
git clone https://github.com/TawanHoche/lynx-mcp.git
cd lynx-mcp
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
claude mcp add -s user lynx -- "$PWD\.venv\Scripts\python.exe" -m lynx_mcp
```

Ouvre ensuite une nouvelle session Claude Code. Pour retirer le serveur : `claude mcp remove -s user lynx`.

| Variable d'environnement | Effet |
|---|---|
| `LYNX_MCP_READ_ONLY=1` | N'expose que les outils de lecture |
| `LYNX_CONTROL_DISCOVERY` | Chemin absolu du fichier de connexion, si LYNX n'est pas à son emplacement habituel |

Le fichier de connexion est cherché dans le dossier de la version Microsoft Store
(`%LOCALAPPDATA%\Packages\KA1WARE.LYNXSHARE_…\LocalCache\Roaming\LYNX\control`), puis dans
`%APPDATA%\LYNX\control` (installeur classique).

## Outils

**Lecture :** `status`, `api_describe`, `session_inspect`, `changes`, `device_state`, `pattern_notes`,
`playlist_inspect`, `plugin_inspect`, `instrument_catalog`, `effect_catalog`, `project_read`.

**Écriture :**
- tempo et patterns : `tempo_set`, `pattern_create`, `pattern_clone`, `pattern_set`, `pattern_edit_notes`,
  `pattern_replace_notes` ;
- sons : `channel_create`, `instrument_replace`, `effect_load`, `effect_remove`, `plugin_parameters_set` ;
- niveaux et arrangement : `channel_set`, `mixer_set`, `playlist_edit` ;
- transport et historique : `transport_play`, `transport_stop`, `history_undo`, `history_redo` ;
- avancé : `project_edit` (JSON Patch sur le document natif).

**Hors ligne :** `export_audio` rend un projet **enregistré** en wav, flac, ogg ou mp3 avec `LYNX --export`,
sans l'API distante. LYNX ajoute un compte rendu `.txt` à côté. Aucun fichier existant n'est écrasé.

## Garde-fous

- **Repère obligatoire.** Chaque lecture rend un `guard`, que chaque écriture doit citer (seuls `transport_stop`
  et `export_audio` s'en passent). Si tu modifies le projet entre-temps, LYNX refuse l'écriture et Claude relit.
- **Aucun renvoi automatique.** Si la réponse d'une écriture se perd, l'outil répond `uncertain` et bloque
  toute écriture jusqu'à une nouvelle lecture.
- **Tes étapes d'annulation sont protégées.** `history_undo` n'annule que ce que ce serveur vient de faire, sauf
  demande explicite (`include_user_steps`).
- **LYNX doit prouver son identité** avant de recevoir quoi que ce soit, et son fichier de connexion est refusé
  s'il est partagé, si c'est un lien, ou s'il ne correspond pas à un LYNX ouvert.
- La plupart des écritures demandent que la lecture soit arrêtée, et toutes sont refusées pendant un
  enregistrement.

## Développement

```powershell
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest
```

Les tests utilisent un faux LYNX local : ils ne touchent jamais à un vrai projet.

Le client a été écrit d'après la [documentation du protocole](https://github.com/Ka1-S/LYNX-SHARE/blob/main/docs/REMOTE_CONTROL.md) ;
les noms et bornes des arguments ont été vérifiés dans les sources publiques de LYNX 0.1.34. Aucun code de LYNX
(AGPL-3.0) n'est repris ici. Ce dépôt est sous licence [MIT](LICENSE).
