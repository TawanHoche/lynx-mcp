# lynx-mcp

A local MCP server that lets Claude read and edit the project open in
[LYNX SHARE](https://github.com/Ka1-S/LYNX-SHARE), through its built-in Remote Control API (`lynx-control/1`).

**Unofficial** personal project, not affiliated with the authors of LYNX. Tested with LYNX SHARE 0.1.34 beta
(Microsoft Store build) on Windows. The code also covers macOS and Linux, but that has not been tested.

Tool descriptions and error messages are in French.

## Turning access on and off

The API is off by default in LYNX, and this server never turns it on by itself.

**On:** in LYNX, open *Settings › General* and tick **"Let other apps on this PC control LYNX (Remote API)"**.
An indicator stays visible under the toolbar while access is open.

**Off:** untick the same box, or close LYNX. Access stops right away: LYNX closes the port and deletes its
connection file. The next time you turn it on, the token will be different.

## What access allows

While the box is ticked, any program running **under your account on this computer** can read and edit the open
project, as if you were at the keyboard. Nothing is exposed to the network: LYNX only listens on `127.0.0.1`.

| Possible | Not possible through the API |
|---|---|
| Read the whole project (notes, mixer, playlist, plugin settings) | Save the project |
| Change tempo, patterns, notes, clips and levels | Change LYNX settings |
| Load or remove instruments and effects LYNX already knows | Add a new sample or a new file path |
| Play, stop, undo, redo | Listen to the result |

Nothing is final until **you** save in LYNX. For a song that matters, work on a copy.

LYNX keeps a secret token in a file that only your account can read. The server reads it on every call, uses it to
authenticate, and never shows it: not to Claude, not in a log, not in an error. Do not share that file
(`connection.json`).

Whatever Claude reads from the project (names, notes, settings) becomes part of the conversation, like anything
else you send it.

## Installation

You need Python 3.11 or later, and Claude Code.

```powershell
git clone https://github.com/TawanHoche/lynx-mcp.git
cd lynx-mcp
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
claude mcp add -s user lynx -- "$PWD\.venv\Scripts\python.exe" -m lynx_mcp
```

Then open a new Claude Code session. To remove the server: `claude mcp remove -s user lynx`.

| Environment variable | Effect |
|---|---|
| `LYNX_MCP_READ_ONLY=1` | Only exposes the read tools |
| `LYNX_CONTROL_DISCOVERY` | Absolute path of the connection file, if LYNX does not keep it in its usual place |

On Windows, the connection file is looked up in the Microsoft Store build's folder
(`%LOCALAPPDATA%\Packages\KA1WARE.LYNXSHARE_…\LocalCache\Roaming\LYNX\control`) and in `%APPDATA%\LYNX\control`
(regular installer).

## Tools

**Read:** `status`, `api_describe`, `session_inspect`, `changes`, `device_state`, `pattern_notes`,
`playlist_inspect`, `plugin_inspect`, `instrument_catalog`, `effect_catalog`, `project_read`.

**Write:**
- tempo and patterns: `tempo_set`, `pattern_create`, `pattern_clone`, `pattern_set`, `pattern_edit_notes`,
  `pattern_replace_notes`;
- sounds: `channel_create`, `instrument_replace`, `effect_load`, `effect_remove`, `plugin_parameters_set`;
- levels and arrangement: `channel_set`, `mixer_set`, `playlist_edit`;
- transport and history: `transport_play`, `transport_stop`, `history_undo`, `history_redo`;
- advanced: `project_edit` (JSON Patch on the native document).

**Offline:** `export_audio` renders a **saved** project to wav, flac, ogg or mp3 with `LYNX --export`, without the
Remote API. LYNX also writes a `.txt` report next to the audio file. Existing files are never overwritten.

## Safeguards

- **Every write needs a guard.** Each read returns a `guard` that every write must quote (only `transport_stop` and
  `export_audio` do without). If you edit the project in the meantime, LYNX refuses the write and Claude has to
  read the project again.
- **No automatic retry.** If the response to a write is lost, the tool reports `uncertain` and blocks further
  guarded writes until the project has been read again.
- **Your undo steps are protected.** `history_undo` only undoes what this server just did, unless explicitly told
  otherwise (`include_user_steps`).
- **LYNX must prove its identity** before it receives any request. Its connection file is refused if it is shared
  with other accounts, if it is a link, or if it does not match a running LYNX.
- Most writes require playback to be stopped, and all of them are refused while recording.

## Development

```powershell
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest
```

The tests run against a local fake LYNX and never touch a real project.

The client was written from the
[protocol documentation](https://github.com/Ka1-S/LYNX-SHARE/blob/main/docs/REMOTE_CONTROL.md); argument names and
limits were checked against the public LYNX 0.1.34 sources. No LYNX code (AGPL-3.0) is included. This repository
is under the [MIT](LICENSE) license.
