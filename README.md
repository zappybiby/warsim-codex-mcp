# Warsim MCP

Play Warsim from Codex and follow the campaign in an optional desktop companion.

## Requirements

- Windows and the Steam edition of Warsim: The Realm of Aslona (tested with 1.3.5)
- 64-bit Python 3.11 or later on PATH, with Tkinter for the companion
- Git and the Codex CLI

## Run

Open Warsim from Steam and leave it running. Use PowerShell to register the server and start Codex.

```powershell
git clone https://github.com/zappybiby/warsim-codex-mcp.git
cd warsim-codex-mcp
codex mcp add warsim -- python "$PWD\warsim_mcp.py"
codex
```

Ask Codex to read the current Warsim screen. To see the desktop panels, ask it to open the companion.
