# SCAIL Studio

SCAIL Studio is an Android controller and Windows companion for local video-person replacement workflows. The Android app manages projects, media transfer, person-mask review, render jobs, and results. The companion connects those projects to locally installed processing tools.

This repository contains application source and tests. It does **not** contain model weights, user media, generated videos, APKs, the companion database, or pairing credentials.

## Repository layout

- `app/` — Android application and Android tests.
- `pc/` — Windows companion API, render/mask integration, and Python tests.
- `gradle/` — Gradle wrapper configuration and dependency catalog.

## Build and test

The Android project uses Java 17, Android SDK 36, and the included Gradle wrapper:

```powershell
./gradlew.bat testDebugUnitTest
./gradlew.bat assembleDebug
```

Android instrumentation tests require a configured emulator or device:

```powershell
./gradlew.bat connectedDebugAndroidTest
```

The companion is designed to run on Windows alongside an existing Wan2GP installation and its compatible Python environment. It uses local processing dependencies and model files rather than downloading them from this repository. Run the focused companion tests with that environment's Python and `pytest`; the companion's runtime and model dependencies are specific to the workstation setup.

The checked-in Windows launch scripts currently reflect the original workstation layout. Review and adapt local paths before running a clone on another PC. Do not commit those local paths' credentials, model files, generated media, or runtime database.

## Security and privacy

- Keep pairing tokens, API keys, signing keys, passwords, local databases, and `.env` files out of Git.
- Use environment variables or an ignored local configuration file for credentials. Commit only placeholder examples such as `.env.example`.
- Keep personal source clips, references, masks, and generated results local. Git is not a media catalog or backup for large binary outputs.
- See [SECURITY.md](SECURITY.md) for reporting a security issue.

## License

No license is provided yet. Until the project owner adds one, standard copyright applies and reuse or redistribution is not granted by this repository.
