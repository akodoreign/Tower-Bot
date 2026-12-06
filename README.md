# TowerBot

TowerBot runs a tabletop RPG campaign from Discord. Players can pick up missions, follow faction news, and see the consequences of a session. The DM gets a web dashboard for managing the campaign and preparing the next adventure. MySQL stores the world state so NPCs, parties, and reputations carry over between sessions.

## What’s in the bot

- **Mission board and module builder:** Generate missions with encounters, locations, rewards, and downloadable adventure documents. A separate quality trainer grades generated modules and flags critiques it could not score.
- **Campaign dashboard:** Browse missions, NPCs, factions, maps, and player listings. The dashboard distinguishes player-facing material from DM-only information.
- **Local text and art:** The GPU queue coordinates text and image jobs. Ollama handles local model requests; the optional Basalt adapter routes supported non-streaming Qwen4 chat to a configured Basalt server. ComfyUI supplies image workflows.
- **Tower Control (optional, Windows):** A separate LAN control page can start or stop the bot, show service status, and open Prompt Studio even when the main bot is stopped. Keep this service off public tunnels.

## Run your own campaign

Start with [the Windows setup guide](SETUP.md) and the placeholder settings in [`.env.example`](.env.example). Use your own Discord application, MySQL database, channel IDs, and campaign material. The guided setup script is [`setup_new_campaign.ps1`](setup_new_campaign.ps1). With dependencies and services configured, run `python main.py` from the repository root to start the bot and its dashboard.

Optional services are configured separately: `COMFY_URL` selects the image server; `BASALT_QWEN_URL` is the Basalt server root, **without** `/v1`. Leave it unset if you do not use Basalt. The repository does not include model weights, live Discord credentials, player memory, database backups, or private training material as part of this source refresh.

## Where to look

| Location | Purpose |
| --- | --- |
| `src/mission_builder/` | Mission assembly and encounter generation |
| `src/db_api.py` and `database_schema.sql` | Campaign persistence |
| `Webpage/app.py` | Web dashboard |
| `src/gpu_queue.py` and `src/basalt_qwen.py` | GPU scheduling and optional Qwen4 routing |
| `control_panel/` | Separate Windows service control UI |
| `tests/` | Regression tests; use a disposable configuration, never a production database |
