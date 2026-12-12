"""Small, local-only runtime configuration for the Windows companion.

The companion reuses an installed Wan2GP Python environment and model store.
This module never creates an environment or downloads runtime/model assets.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Mapping, Any

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path(os.environ.get("SCAIL_RUNTIME_CONFIG", Path(__file__).with_name("runtime-config.json")))


def _read_config(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read SCAIL runtime configuration at {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"SCAIL runtime configuration must be a JSON object: {path}")
    return value


def _path(value: Any, root: Path, fallback: Path | None = None) -> Path | None:
    if value is None or not str(value).strip():
        return fallback
    raw = os.path.expandvars(os.path.expanduser(str(value).strip()))
    result = Path(raw)
    return (root / result).resolve() if not result.is_absolute() else result.resolve()


def _data_default(root: Path) -> Path:
    # Preserve the existing external SCAIL data directory when this repo is
    # cloned beside the conventional APks folder. Fresh clones stay self-local.
    anchor = Path(root.anchor) if root.anchor else root
    existing = anchor / "APks" / "SCAILStudio"
    if (existing / "studio.sqlite3").is_file():
        return existing
    return root / "local-data"


def _find_wan2gp_default(root: Path) -> Path:
    candidates = [root.parent / "Wan2GP", root / "Wan2GP"]
    anchor = Path(root.anchor) if root.anchor else root
    candidates.append(anchor / "Wan2GP")
    return next((p.resolve() for p in candidates if (p / "wgp.py").is_file() and (p / "shared" / "api.py").is_file()), candidates[0].resolve())


def load_runtime_config(
    path: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load local config with environment overrides and repo-relative defaults."""
    env = os.environ if environ is None else environ
    config_path = Path(path) if path is not None else CONFIG_PATH
    if not config_path.is_absolute():
        config_path = (REPO_ROOT / config_path).resolve()
    data = _read_config(config_path)

    def value(key: str, env_key: str | None = None, *aliases: str) -> Any:
        for name in (env_key, *aliases):
            if name and env.get(name):
                return env[name]
        return data.get(key)

    root = _path(value("studioRoot", "SCAIL_STUDIO_ROOT"), REPO_ROOT) or REPO_ROOT
    data_root = _path(value("dataRoot", "SCAIL_DATA_ROOT"), root, _data_default(root))
    wan_root = _path(value("wan2gpRoot", "SCAIL_WAN2GP_ROOT", "WAN2GP_ROOT"), root, _find_wan2gp_default(root))
    wan_python = _path(value("wan2gpPython", "SCAIL_WAN2GP_PYTHON"), root,
                        wan_root / "venv" / "Scripts" / "python.exe" if wan_root else None)

    comfy_root = _path(value("comfyUiRoot", "SCAIL_COMFYUI_ROOT"), root)
    comfy_exe = _path(value("comfyUiExecutable", "SCAIL_COMFYUI_EXE"), root,
                       comfy_root / "ComfyUI.exe" if comfy_root else None)
    ffmpeg_value = value("ffmpeg", "SCAIL_FFMPEG")
    ffprobe_value = value("ffprobe", "SCAIL_FFPROBE")
    ffmpeg = _path(ffmpeg_value, root) or (Path(shutil.which("ffmpeg") or "ffmpeg.exe"))
    ffprobe = _path(ffprobe_value, root) or (Path(shutil.which("ffprobe") or "ffprobe.exe"))

    faceforge_root = _path(value("faceForgeBridgeRoot", "SCAIL_FACEFORGE_BRIDGE_ROOT"), root,
                            root / "optional" / "FaceForgeBridge")
    faceforge_models = _path(value("faceForgeModels", "SCAIL_FACEFORGE_MODELS"), root,
                             root / "optional" / "FaceForgeModels")
    upscale_root = _path(value("upscaleRoot", "SCAIL_UPSCALE_ROOT"), root,
                         root / "optional" / "Upscaler")
    upscale_worker = _path(value("upscaleWorker", "SCAIL_UPSCALE_WORKER"), root,
                           faceforge_root / "worker_upscale_video.py" if faceforge_root else None)
    gpu_lease = _path(value("gpuLeasePath", "SCAIL_GPU_LEASE_PATH"), root)

    return {
        "studioRoot": root,
        "dataRoot": data_root,
        "wan2gpRoot": wan_root,
        "wan2gpPython": wan_python,
        "comfyUiRoot": comfy_root,
        "comfyUiExecutable": comfy_exe,
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "faceForgeUrl": str(value("faceForgeUrl", "SCAIL_FACEFORGE_URL") or "http://127.0.0.1:8777"),
        "faceForgeBridgeRoot": faceforge_root,
        "faceForgePrivateScans": _path(value("faceForgePrivateScans", "SCAIL_FACEFORGE_PRIVATE_SCANS"), root,
                                         faceforge_root / "private-face-scans" if faceforge_root else None),
        "faceForgeModels": faceforge_models,
        "upscaleRoot": upscale_root,
        "upscalePython": _path(value("upscalePython", "SCAIL_UPSCALE_PYTHON"), root,
                                upscale_root / "venv" / "Scripts" / "python.exe" if upscale_root else None),
        "upscaleWorker": upscale_worker,
        "gpuLeasePath": gpu_lease,
        "companionPort": int(value("companionPort", "SCAIL_STUDIO_PORT") or 8766),
        "tailnetUrl": str(value("tailnetUrl", "SCAIL_TAILNET_URL") or ""),
    }


def valid_wan2gp(root: str | Path, python: str | Path | None = None) -> bool:
    base = Path(root)
    interpreter = Path(python) if python else base / "venv" / "Scripts" / "python.exe"
    return (base / "wgp.py").is_file() and (base / "shared" / "api.py").is_file() and interpreter.is_file()


def valid_comfyui(root: str | Path, executable: str | Path | None = None) -> bool:
    base = Path(root)
    exe = Path(executable) if executable else base / "ComfyUI.exe"
    return exe.is_file() or (base / "main.py").is_file()
