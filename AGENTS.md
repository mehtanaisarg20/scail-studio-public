# Codex setup instructions

When asked to install or set up this repository on Windows:

1. Inspect `README.md`, `pc/runtime-config.json` if it exists, running companion health, existing data, Tailscale status/routes, and installed runtimes before changing anything.
2. Reuse the existing Wan2GP installation, Python environment, model store, FFmpeg, and SCAIL data. Do not clone/download a second engine, create a duplicate virtual environment, install PyTorch, download model weights, or move/delete user data.
3. Use `setup.ps1 -DetectOnly` to inspect, then `setup.ps1 -Auto` with explicit `-Wan2GPPath`, `-ComfyUIPath`, or `-DataPath` only when needed. A path can identify `wan2gp.exe`/`wgp.py` or `ComfyUI.exe`/its install folder. Wan2GP is required; ComfyUI is optional and is not a substitute engine.
4. Do not restart the companion while jobs are active. Setup checks queue/GPU activity and defers activation when busy. Once idle, rerun setup to activate the saved runtime configuration.
5. Preserve any existing Tailscale Serve route on HTTPS 8443 if it points elsewhere. If Tailscale is online, setup adds the route only when the slot is free, then reports the actual URL.
6. Verify the companion health endpoint and report the mobile URL plus pairing-token file path. Never print or commit the token itself.
7. Build/install Android only when requested or required by source changes. Preserve the installed signing identity, app data, and existing projects.
8. Never commit runtime config, credentials, user media, models, generated outputs, APKs, or files larger than 25 MB. Review the Git status and staged file list before any commit or push.

The local setup command is `./install.bat` or `./setup.ps1`. Keep all new runtime caches/data on the selected data drive where possible. Do not run Graphify unless the user explicitly requests it.
