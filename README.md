# SCAIL Studio

SCAIL Studio is an Android controller and Windows companion for local video-person replacement. The companion uses an existing Wan2GP installation and its models; Android handles project setup, uploads, masking review, render jobs, and results.

## One-time setup on Windows

1. Clone this repository and open PowerShell in its folder.
2. Run `install.bat` (or `powershell -ExecutionPolicy Bypass -File .\setup.ps1`).
3. If setup does not find your installation automatically, paste the path to your existing `wan2gp.exe`, `wgp.py`, or Wan2GP folder. You may optionally link `ComfyUI.exe` or a ComfyUI folder too.
4. Setup reuses Wan2GP's Python environment and model directory, discovers FFmpeg, writes a private local configuration, and starts the companion. It does not download model weights or create another Python environment.
5. If Tailscale is installed and signed in, setup safely configures HTTPS access without replacing a different existing Tailscale Serve route. Otherwise use the displayed LAN URL while the phone and PC share Wi-Fi.
6. In SCAIL Studio on the phone, open **Connect** and enter the displayed Mobile companion URL and the pairing token from the displayed file path.

For automated setup, inspect the PC first and run `./setup.ps1 -Auto`; specify `-Wan2GPPath` (and optionally `-ComfyUIPath`) when auto-detection finds multiple installs. `./setup.ps1 -DetectOnly` reports detected installs without changing files. `./install.bat -NoStart` saves configuration without starting/restarting the companion.

## Runtime roles

- **Wan2GP** is required for SCAIL video generation and SAM3 tracking.
- **ComfyUI** is optional. The setup stores a link to an existing install when supplied; it does not start ComfyUI or treat it as a Wan2GP replacement.
- FFmpeg and ffprobe are discovered from the existing install or `PATH`.
- FaceForge and upscaling remain optional integrations and are linked only when already present.

Local paths live in ignored `pc/runtime-config.json`; `pc/runtime-config.example.json` documents its shape. Default new-clone data lives under `local-data/`. Existing SCAIL data is reused when setup finds its database, and setup lets you provide `-DataPath` to preserve a nonstandard data location.

## Development

Use the existing Java 17 and Android SDK installation:

Debug builds use the local Android debug keystore by default. To update an existing installation signed with a different Android debug keystore, set `SCAIL_DEBUG_KEYSTORE` to that keystore's path before building. Keep the keystore outside the repository.

```powershell
./gradlew.bat testDebugUnitTest
./gradlew.bat assembleDebug
```

Instrumented tests require a configured emulator/device:

```powershell
./gradlew.bat connectedDebugAndroidTest
```

The companion reuses the selected Wan2GP Python environment. `setup.ps1` checks only the modules used by the companion, installs only missing small runtime packages without dependency upgrades, and refuses to install/replace PyTorch. For focused backend checks, activate that selected Python and run `python -m unittest discover -s pc -p 'test_*.py'`.

## Privacy and external assets

Runtime configuration, pairing token, databases, user media, model files, generated outputs, APKs, and credentials are excluded from Git. See [SECURITY.md](SECURITY.md) for reporting a security issue. External runtimes and models remain governed by their own upstream licenses; see [`runtime-assets.json`](runtime-assets.json).

## License

No license is provided for this repository yet. Standard copyright applies; upstream components retain their own licenses.
