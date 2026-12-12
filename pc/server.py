from __future__ import annotations

import asyncio
import base64
import ctypes
import contextvars
import hashlib
import io
import json
import logging
import os
import re
import secrets
import socket
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import uuid
from contextlib import contextmanager, nullcontext
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field
from pc.runtime_config import load_runtime_config
from troubleshooting import recovery_for
from media_vault import decrypt_bytes, decrypt_file, encrypt_bytes, encrypt_file, is_encrypted

RUNTIME_CONFIG = load_runtime_config()
ROOT = RUNTIME_CONFIG["studioRoot"]
DATA = RUNTIME_CONFIG["dataRoot"]
LOGS = DATA / "logs"
DB = DATA / "studio.sqlite3"
TEST_APK = DATA / "SCAIL-Studio-v1.9.63-runtime-setup.apk"
TEST_APK_DOWNLOAD_TOKEN = DATA / "test-candidate" / "download-id.txt"
DELIVERY_ROOT = DATA / "My Videos"
PRIVATE_MEDIA_WORK = DATA / "private-work"
TOKEN_FILE = ROOT / "pairing-token.txt"
WANGP = RUNTIME_CONFIG["wan2gpRoot"]
FFMPEG = RUNTIME_CONFIG["ffmpeg"]
FFPROBE = RUNTIME_CONFIG["ffprobe"]
FACEFORGE = RUNTIME_CONFIG["faceForgeUrl"]
FACEFORGE_BRIDGE_ROOT = RUNTIME_CONFIG["faceForgeBridgeRoot"]
FACEFORGE_PRIVATE_SCANS = RUNTIME_CONFIG["faceForgePrivateScans"]
FACEFORGE_MODELS = RUNTIME_CONFIG["faceForgeModels"]
UPSCALE_ROOT = RUNTIME_CONFIG["upscaleRoot"]
UPSCALE_PY = RUNTIME_CONFIG["upscalePython"]
UPSCALE_WORKER = RUNTIME_CONFIG["upscaleWorker"]
DATA.mkdir(parents=True, exist_ok=True)
LOGS.mkdir(parents=True, exist_ok=True)
for p in (ROOT, DATA):
    p.mkdir(parents=True, exist_ok=True)
if not TOKEN_FILE.exists():
    TOKEN_FILE.write_text(secrets.token_urlsafe(32), encoding="utf-8")
TOKEN = TOKEN_FILE.read_text(encoding="utf-8").strip()

app = FastAPI(title="SCAIL Studio Companion", version="1.0.0")
logger=logging.getLogger("scailstudio.api")
_queue: asyncio.Queue[str] = asyncio.Queue()
_worker_started = False
_worker_lock = asyncio.Lock()
_preview_generation_lock = threading.Lock()
_recovery_lock = threading.RLock()
_verified_artifact_files: dict[str, tuple[int, int, str, bool]] = {}
_artifact_hash_cache: dict[str, tuple[int, int, str]] = {}
_faceforge_start_lock=threading.Lock()
_faceforge_start_process:subprocess.Popen|None=None
_faceforge_start_state={"state":"unknown","message":"Bridge status has not been checked."}
_preview_source_hashes: dict[str, tuple[int, int, str]] = {}
_request_client_origin = contextvars.ContextVar("scail_client_origin", default="unknown")
_media_path_overrides = contextvars.ContextVar("scail_media_path_overrides", default={})
_media_path_originals = contextvars.ContextVar("scail_media_path_originals", default={})


@app.middleware("http")
async def request_correlation(request: Request, call_next):
    request.state.request_id=request.headers.get("X-Request-ID") or uuid.uuid4().hex
    raw_origin=(request.headers.get("X-Scail-Client") or "unknown").strip().lower()
    origin=raw_origin if raw_origin in {"android", "hermes"} else "unknown"
    origin_token=_request_client_origin.set(origin)
    try:
        response=await call_next(request)
    except Exception:
        logger.exception("Unhandled request failure request_id=%s method=%s path=%s",request.state.request_id,request.method,request.url.path)
        message="The PC companion could not accept this request. Retry once the connection is stable."
        error={"code":"internal_error","message":message,"requestId":request.state.request_id}
        error.update(recovery_for(message))
        response=JSONResponse(status_code=500,content={"error":error})
    response.headers["X-Request-ID"]=request.state.request_id
    _request_client_origin.reset(origin_token)
    return response


@app.exception_handler(HTTPException)
async def structured_http_error(request: Request, exc: HTTPException):
    message=str(exc.detail.get("message", "")) if isinstance(exc.detail,dict) else str(exc.detail)
    code={401:"unauthorized",404:"not_found",409:"stale_or_conflicting_input",422:"invalid_input",503:"queue_unavailable"}.get(exc.status_code,"request_rejected")
    recovery=recovery_for(f"{message} HTTP {exc.status_code}")
    error={"code":code,"message":message,"requestId":getattr(request.state,"request_id","")}
    error.update(recovery)
    return JSONResponse(status_code=exc.status_code,content={"detail":exc.detail,"error":error},headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def structured_validation_error(request: Request, exc: RequestValidationError):
    message="Some required details are missing or invalid. Review the current step and try again."
    error={"code":"invalid_input","message":message,"requestId":getattr(request.state,"request_id","")}
    error.update(recovery_for(message))
    # Keep the field-level diagnostics useful to support without returning body contents.
    error["invalidFields"]=[{"location":[str(part) for part in item.get("loc",())],"reason":str(item.get("msg","invalid value"))} for item in exc.errors()]
    return JSONResponse(status_code=422,content={"detail":message,"error":error})


@contextmanager
def prevent_system_sleep(execution_state=None):
    """Keep Windows awake only while this companion is executing an owned job."""
    setter = execution_state
    if setter is None and os.name == "nt":
        try:
            setter = ctypes.WinDLL("kernel32", use_last_error=True).SetThreadExecutionState
            setter.argtypes = [ctypes.c_uint]
            setter.restype = ctypes.c_uint
        except Exception as exc:
            print(f"[SCAIL Studio] Could not request sleep prevention: {exc}", flush=True)
            setter = None
    engaged = False
    if setter is not None:
        try:
            # ES_CONTINUOUS | ES_SYSTEM_REQUIRED. Leave display sleep policy alone.
            engaged = bool(setter(0x80000001))
            if not engaged:
                print("[SCAIL Studio] Windows did not accept the temporary system-awake request", flush=True)
        except Exception as exc:
            print(f"[SCAIL Studio] Sleep-prevention request failed: {exc}", flush=True)
    try:
        yield engaged
    finally:
        if engaged:
            try:
                setter(0x80000000)  # ES_CONTINUOUS: return to the user's normal sleep policy.
            except Exception as exc:
                print(f"[SCAIL Studio] Could not restore normal sleep policy: {exc}", flush=True)
_wan_session = None
_queue_loop: asyncio.AbstractEventLoop | None = None
_worker_process_lock=threading.Lock()
_worker_processes:dict[str,subprocess.Popen]={}


class JobCancelled(Exception):
    """Raised when a companion job receives the user's cancel request."""


def cancel_requested(job_id:str)->bool:
    try:
        with db() as conn:
            row=conn.execute("SELECT cancel_requested FROM jobs WHERE id=?",(job_id,)).fetchone()
    except sqlite3.OperationalError as exc:
        # Some isolated worker tests invoke the CLI wrapper without a companion DB.
        if "no such table" in str(exc) or "no such column" in str(exc): return False
        raise
    return bool(row and row["cancel_requested"])


def check_job_cancelled(job_id:str) -> None:
    if cancel_requested(job_id): raise JobCancelled("Cancelled by you")


def register_worker_process(job_id:str,process:subprocess.Popen) -> None:
    with _worker_process_lock: _worker_processes[job_id]=process


def unregister_worker_process(job_id:str,process:subprocess.Popen) -> None:
    with _worker_process_lock:
        if _worker_processes.get(job_id) is process: _worker_processes.pop(job_id,None)


def stop_worker_process(process:subprocess.Popen) -> None:
    """Stop only this job's registered worker process tree."""
    if process.poll() is not None: return
    if os.name=="nt":
        try:
            subprocess.run(["taskkill","/PID",str(process.pid),"/T","/F"],capture_output=True,timeout=10)
        except (OSError,subprocess.TimeoutExpired):
            try: process.terminate()
            except OSError: pass
    else:
        try: process.terminate()
        except OSError: pass
    try: process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try: process.kill()
        except OSError: pass
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: pass


def request_faceforge_cancel(bridge_job_id:str) -> None:
    import urllib.request
    req=urllib.request.Request(FACEFORGE+"/jobs/"+str(bridge_job_id)+"/cancel",data=b"{}",headers={"Content-Type":"application/json"},method="POST")
    with urllib.request.urlopen(req,timeout=8): pass


@contextmanager
def db():
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS projects(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL,
          reference_path TEXT, video_path TEXT, control_path TEXT, guide_path TEXT,
          pose_path TEXT, guide_choice TEXT, width INTEGER, height INTEGER,
          reference_filename TEXT, reference_bytes INTEGER,
          video_filename TEXT, video_bytes INTEGER,
          fps REAL, frames INTEGER, mask_path TEXT, mask_points TEXT NOT NULL DEFAULT '[]',
          settings TEXT NOT NULL DEFAULT '{}', raw_path TEXT, face_path TEXT, upscale_path TEXT,
          stage TEXT NOT NULL DEFAULT 'draft', progress REAL NOT NULL DEFAULT 0,
          message TEXT NOT NULL DEFAULT 'Choose media', error TEXT NOT NULL DEFAULT '')
        ;
        CREATE TABLE IF NOT EXISTS jobs(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
          kind TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL,
          started REAL, ended REAL, progress REAL NOT NULL DEFAULT 0,
          stage TEXT NOT NULL, message TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
          idempotency_key TEXT UNIQUE, settings TEXT NOT NULL DEFAULT '{}',
          cancel_requested INTEGER NOT NULL DEFAULT 0)
        ;
        CREATE INDEX IF NOT EXISTS jobs_project_created ON jobs(project_id, created DESC);
        CREATE TABLE IF NOT EXISTS job_request_keys(
          key TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
          project_id TEXT NOT NULL, kind TEXT NOT NULL, request_hash TEXT
        );
        CREATE TABLE IF NOT EXISTS events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL REFERENCES jobs(id),
          at REAL NOT NULL, stage TEXT NOT NULL, progress REAL NOT NULL, message TEXT NOT NULL)
        ;
        CREATE TABLE IF NOT EXISTS upload_sessions(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), role TEXT NOT NULL,
          filename TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, chunk_size INTEGER NOT NULL,
          status TEXT NOT NULL DEFAULT 'uploading', created REAL NOT NULL,
          UNIQUE(project_id,role,sha256))
        ;
        CREATE TABLE IF NOT EXISTS prepared_references(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
          status TEXT NOT NULL, route TEXT NOT NULL, source_revision TEXT NOT NULL,
          source_path TEXT NOT NULL, source_sha256 TEXT NOT NULL, preparation_version INTEGER NOT NULL,
          fit_mode TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
          image_path TEXT, image_sha256 TEXT, mask_path TEXT, mask_sha256 TEXT,
          transform_json TEXT NOT NULL DEFAULT '{}', seed INTEGER, job_id TEXT,
          approved INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, error TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS output_artifacts(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
          job_id TEXT NOT NULL, source_artifact_id TEXT, kind TEXT NOT NULL, path TEXT NOT NULL,
          sha256 TEXT NOT NULL, created REAL NOT NULL,
          UNIQUE(job_id,kind)
        );
        CREATE TABLE IF NOT EXISTS face_scans(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
          raw_artifact_id TEXT NOT NULL, raw_sha256 TEXT NOT NULL,
          people_json TEXT NOT NULL, created REAL NOT NULL, job_id TEXT, descriptor_sha256 TEXT
        );
        CREATE TABLE IF NOT EXISTS worker_handles(
          job_id TEXT PRIMARY KEY REFERENCES jobs(id), bridge_job_id TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS render_standby(
          id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
          created REAL NOT NULL, status TEXT NOT NULL DEFAULT 'ready',
          display_name TEXT NOT NULL DEFAULT '', settings TEXT NOT NULL,
          request_key TEXT UNIQUE, request_hash TEXT NOT NULL, job_id TEXT,
          error TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS render_standby_created ON render_standby(created DESC);
        CREATE TABLE IF NOT EXISTS clip_catalog(
          id TEXT PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL,
          display_name TEXT NOT NULL, favorite INTEGER NOT NULL DEFAULT 0,
          tags TEXT NOT NULL DEFAULT '[]', source_project_id TEXT NOT NULL,
          video_path TEXT NOT NULL, video_sha256 TEXT NOT NULL,
          mask_path TEXT NOT NULL, mask_sha256 TEXT NOT NULL,
          mask_metadata TEXT NOT NULL, mask_points TEXT NOT NULL,
          frames INTEGER NOT NULL, fps REAL NOT NULL, width INTEGER NOT NULL,
          height INTEGER NOT NULL, start_frame INTEGER NOT NULL, end_frame INTEGER NOT NULL,
          video_filename TEXT NOT NULL DEFAULT '', video_bytes INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS clip_catalog_favorites ON clip_catalog(favorite,updated DESC);
        CREATE UNIQUE INDEX IF NOT EXISTS clip_catalog_content ON clip_catalog(video_sha256,mask_sha256,start_frame,end_frame);
        CREATE INDEX IF NOT EXISTS prepared_refs_project_created ON prepared_references(project_id,created DESC);
        ;
        """)
        scan_columns={str(row["name"]) for row in conn.execute("PRAGMA table_info(face_scans)")}
        project_columns={str(row["name"]) for row in conn.execute("PRAGMA table_info(projects)")}
        for column,definition in (("reference_filename","TEXT"),("reference_bytes","INTEGER"),
                                  ("video_filename","TEXT"),("video_bytes","INTEGER")):
            if column not in project_columns: conn.execute(f"ALTER TABLE projects ADD COLUMN {column} {definition}")
        if "job_id" not in scan_columns: conn.execute("ALTER TABLE face_scans ADD COLUMN job_id TEXT")
        if "descriptor_sha256" not in scan_columns: conn.execute("ALTER TABLE face_scans ADD COLUMN descriptor_sha256 TEXT")
        job_columns={str(row["name"]) for row in conn.execute("PRAGMA table_info(jobs)")}
        if "cancel_requested" not in job_columns: conn.execute("ALTER TABLE jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
        # If the companion stopped between claiming a standby item and queuing
        # its render, replay is safe because launch uses a durable idempotency key.
        conn.execute("UPDATE render_standby SET status='ready',error='' WHERE status='starting' AND job_id IS NULL")
        # A model worker may outlive the companion. Never enqueue its work a
        # second time merely because the companion restarted.
        conn.execute("UPDATE jobs SET status='interrupted',stage='interrupted',message='Companion restarted during this job. Checking its worker before the queue continues.' WHERE status='running'")
        conn.execute("UPDATE projects SET stage='interrupted',message='Checking the previous worker after companion restart' WHERE stage='running'")


def authenticate(x_scail_token: str | None) -> None:
    if not x_scail_token or not secrets.compare_digest(x_scail_token, TOKEN):
        raise HTTPException(status_code=401, detail="Pairing token is missing or incorrect")


def project_dir(project_id: str) -> Path:
    path = (DATA / "projects" / project_id).resolve()
    root = (DATA / "projects").resolve()
    if root not in path.parents:
        raise HTTPException(400, "Invalid project ID")
    return path


def _path_key(value: str | Path) -> str:
    return str(Path(value).resolve()).casefold()


@contextmanager
def materialize_media_paths(paths: list[str | Path]):
    """Expose encrypted uploads as short-lived worker inputs, then remove them."""
    PRIVATE_MEDIA_WORK.mkdir(parents=True, exist_ok=True)
    work = PRIVATE_MEDIA_WORK / uuid.uuid4().hex
    work.mkdir(parents=True, exist_ok=False)
    overrides = dict(_media_path_overrides.get())
    originals = dict(_media_path_originals.get())
    created: list[Path] = []
    try:
        for value in paths:
            if not value:
                continue
            encrypted = Path(value)
            if not is_encrypted(encrypted):
                continue
            key = _path_key(encrypted)
            if key in overrides:
                continue
            plaintext = work / encrypted.with_suffix("").name
            decrypt_file(encrypted, plaintext)
            overrides[key] = str(plaintext)
            # `_path_key` is case-folded for Windows lookup. Keep the original
            # resolved spelling separately so revision hashes remain identical
            # before and during temporary decryption.
            originals[key] = str(encrypted.resolve())
            created.append(plaintext)
        token = _media_path_overrides.set(overrides)
        originals_token = _media_path_originals.set(originals)
        try:
            yield overrides
        finally:
            _media_path_originals.reset(originals_token)
            _media_path_overrides.reset(token)
    finally:
        for plaintext in created:
            try:
                plaintext.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            work.rmdir()
        except OSError:
            pass


def resolve_media_path(value: str | Path | None) -> str | None:
    if not value:
        return None
    return _media_path_overrides.get().get(_path_key(value), str(value))


def stable_media_path(value: str | Path) -> str:
    key=_path_key(value)
    for encrypted,plaintext in _media_path_overrides.get().items():
        if _path_key(plaintext)==key:
            return _media_path_originals.get().get(encrypted,encrypted)
    return str(Path(value).resolve())


def resolve_media_settings(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: resolve_media_settings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_media_settings(item) for item in value]
    if isinstance(value, str):
        return resolve_media_path(value)
    return value


def derived_dir(project_id: str) -> Path:
    """Namespace previews and conditioning by the installed source media revision."""
    project=get_project(project_id)
    return project_dir(project_id)/"media"/media_revision(project)


def media_revision(project: dict[str,Any]) -> str:
    settings=project.get("settings") if isinstance(project.get("settings"),dict) else {}
    if settings.get("_mediaRevisionOverride"):
        return str(settings["_mediaRevisionOverride"])
    revision=[]
    for field in ("reference_path","video_path"):
        value=project.get(field)
        if value:
            path=Path(value)
            try:
                stat=path.stat();revision.append((field,str(path.resolve()),stat.st_size,stat.st_mtime_ns))
            except OSError:
                revision.append((field,str(path.resolve()),"missing"))
    return hashlib.sha256(json.dumps(revision,separators=(",",":")).encode()).hexdigest()[:20]


def video_revision(project: dict[str,Any]) -> str:
    settings=project.get("settings") if isinstance(project.get("settings"),dict) else {}
    if settings.get("_videoRevisionOverride"):
        return str(settings["_videoRevisionOverride"])
    value=project.get("video_path")
    if not value: return ""
    path=Path(value)
    try: stat=path.stat(); identity=(str(path.resolve()),stat.st_size,stat.st_mtime_ns)
    except OSError: identity=(str(path.resolve()),"missing")
    return hashlib.sha256(json.dumps(identity,separators=(",",":")).encode()).hexdigest()[:20]


def reference_source(project: dict[str,Any], route: str) -> tuple[Path,str]:
    if route=="original":
        path=Path(project.get("reference_path") or "")
    elif route=="guide":
        path=Path(project.get("guide_path") or "")
        if project.get("guide_media_revision")!=project.get("media_revision"):
            raise HTTPException(409,"The Qwen guide belongs to older media. Regenerate it before preparing the reference.")
    else:
        raise HTTPException(422,"Choose Original photo or Qwen result.")
    if not path.is_file(): raise HTTPException(409,"The selected appearance image is missing. Return to Step 4 and choose it again.")
    return path,file_hash(path)


def reference_revision(project: dict[str,Any], route: str) -> str:
    path,digest=reference_source(project,route)
    source=[route,stable_media_path(path),digest]
    if route=="guide": source.append(str(project.get("guide_media_revision") or ""))
    return hashlib.sha256(json.dumps(source,separators=(",",":")).encode()).hexdigest()[:24]


def get_prepared_reference(artifact_id: str, project_id: str | None = None) -> dict[str,Any]:
    with db() as conn:
        row=conn.execute("SELECT * FROM prepared_references WHERE id=?",(artifact_id,)).fetchone()
    if row is None or (project_id and row["project_id"]!=project_id): raise HTTPException(404,"Prepared appearance reference not found")
    result=dict(row)
    try: result["transform"]=json.loads(result.pop("transform_json") or "{}")
    except (TypeError,ValueError): result["transform"]={}
    return result


def register_output_artifact(project_id: str,job_id: str,kind: str,path: Path,source_artifact_id:str|None=None) -> dict[str,Any]:
    path=Path(path)
    if not path.is_file(): raise RuntimeError(f"Cannot register missing {kind} output")
    artifact={"id":uuid.uuid4().hex,"project_id":project_id,"job_id":job_id,"source_artifact_id":source_artifact_id,"kind":kind,
              "path":str(path),"sha256":file_hash(path),"created":time.time()}
    with db() as conn:
        conn.execute("INSERT INTO output_artifacts(id,project_id,job_id,source_artifact_id,kind,path,sha256,created) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(job_id,kind) DO UPDATE SET source_artifact_id=excluded.source_artifact_id,path=excluded.path,sha256=excluded.sha256,created=excluded.created",
            (artifact["id"],project_id,job_id,source_artifact_id,kind,str(path),artifact["sha256"],artifact["created"]))
        row=conn.execute("SELECT id,project_id,job_id,source_artifact_id,kind,path,sha256,created FROM output_artifacts WHERE job_id=? AND kind=?",(job_id,kind)).fetchone()
    return dict(row)


def resolve_latest_output_artifact(project_id:str,kind:str,job_id:str|None=None)->dict[str,Any]:
    with db() as conn:
        if job_id: row=conn.execute("SELECT * FROM output_artifacts WHERE project_id=? AND kind=? AND job_id=? ORDER BY created DESC LIMIT 1",(project_id,kind,job_id)).fetchone()
        else: row=conn.execute("SELECT * FROM output_artifacts WHERE project_id=? AND kind=? ORDER BY created DESC LIMIT 1",(project_id,kind)).fetchone()
    if row is None: raise HTTPException(404,"Saved output not found")
    artifact=dict(row);path=Path(artifact["path"])
    if not path.is_file() or not secrets.compare_digest(file_hash(path),str(artifact["sha256"])): raise HTTPException(409,"Saved output failed its integrity check")
    return artifact


def project_output_artifacts(project_id: str) -> list[dict[str,Any]]:
    with db() as conn:
        rows=conn.execute("""SELECT a.id,a.job_id,a.source_artifact_id,a.kind,a.path,a.sha256,a.created,j.settings AS job_settings
            FROM output_artifacts a LEFT JOIN jobs j ON j.id=a.job_id
            WHERE a.project_id=? ORDER BY a.created DESC""",(project_id,)).fetchall()
    faces_by_job={str(row["job_id"]):str(row["id"]) for row in rows if row["kind"]=="face"}
    path_rows: dict[str,list[Any]]={}
    for row in rows:
        try: path_key=str(Path(row["path"]).resolve()).casefold()
        except (OSError,TypeError,ValueError): path_key=str(row["path"]).casefold()
        path_rows.setdefault(path_key,[]).append(row)
    duplicate_path_status: dict[str,tuple[bool,str]]={}
    for path_key,group in path_rows.items():
        if len(group)<2: continue
        path=Path(group[0]["path"])
        try:
            if path.is_file():
                stat=path.stat();signature=(stat.st_size,stat.st_mtime_ns,"")
                cached=_artifact_hash_cache.get(path_key)
                if cached is not None and cached[:2]==signature[:2]: current_hash=cached[2]
                else:
                    current_hash=file_hash(path);_artifact_hash_cache[path_key]=(stat.st_size,stat.st_mtime_ns,current_hash)
                    if len(_artifact_hash_cache)>256: _artifact_hash_cache.pop(next(iter(_artifact_hash_cache)))
            else: current_hash=""
        except OSError:
            current_hash=""
        for row in group:
            expected=str(row["sha256"] or "")
            ok=bool(current_hash and expected and secrets.compare_digest(current_hash,expected))
            duplicate_path_status[str(row["id"])]=(ok,"This saved file was replaced by another run. Its preview may be historical; this download is unavailable." if not ok else "")
    result=[]
    for row in rows:
        item=dict(row)
        if str(item.get("id")) in duplicate_path_status:
            item["integrityOk"],item["integrityMessage"]=duplicate_path_status[str(item["id"])]
        raw_settings=item.pop("job_settings",None)
        try: settings=json.loads(raw_settings or "{}")
        except (TypeError,ValueError,json.JSONDecodeError): settings={}
        if item.get("kind")=="raw":
            item["requestedFaceModel"]=settings.get("faceModel")
            item["requestedSourceFace"]=bool(settings.get("sourceFace"))
            item["requestedFaceTargetMode"]=settings.get("faceTargetMode","selected_actor")
            item["requestedUpscale"]=bool(settings.get("autoUpscale"))
            with db() as conn:
                scan=conn.execute("SELECT id FROM face_scans WHERE project_id=? AND raw_artifact_id=? ORDER BY created DESC LIMIT 1",(project_id,item["id"])).fetchone()
            item["faceScanId"]=str(scan["id"]) if scan else ""
        elif item.get("kind")=="upscaled":
            item["inputArtifactId"]=(faces_by_job.get(str(item["job_id"])) if settings.get("faceModel") or settings.get("sourceFace") else None) or settings.get("_inputArtifactId") or item.get("source_artifact_id") or ""
        result.append(item)
    return result


def tracked_mask_ready(project: dict[str,Any]) -> bool:
    path=Path(project.get("mask_path") or "")
    if not path.is_file(): return False
    try:
        meta=json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        source_frames=int(project.get("frames") or 0)
        start=int(meta.get("startFrame",0));end=int(meta.get("endFrame",source_frames-1))
        tracked_frames=end-start+1
        return ((meta.get("videoRevision")==video_revision(project) or meta.get("mediaRevision")==media_revision(project))
                and meta.get("points")==project.get("mask_points")
                and start>=0 and end<source_frames and tracked_frames>0
                and meta.get("frames")==tracked_frames
                and int(meta.get("sourceFrames",source_frames))==source_frames
                and meta.get("maskBytes")==path.stat().st_size)
    except (OSError,TypeError,ValueError,KeyError): return False


def clear_mask_after_tracking_failure(project_id: str, message: str) -> None:
    """Keep a failed rebuild from exposing an older, unreviewed track as ready."""
    with db() as conn:
        conn.execute("UPDATE projects SET mask_path=NULL,stage='failed',message=?,error=? WHERE id=?",
                     (message[:500],message[:500],project_id))


def file_hash(path: Path) -> str:
    path=Path(path)
    if path.suffix==".scailenc":
        match=re.search(r"-([0-9a-f]{64})(?:\.[^.]+)?\.scailenc$",path.name,re.IGNORECASE)
        if match: return match.group(1).lower()
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def preview_source_hash(path: Path) -> str:
    """Hash an immutable result once per on-disk revision, avoiding full-video rehashes on every poll."""
    stat=path.stat();key=str(path.resolve());signature=(stat.st_size,stat.st_mtime_ns)
    cached=_preview_source_hashes.get(key)
    if cached and cached[:2]==signature: return cached[2]
    digest=file_hash(path);_preview_source_hashes[key]=(signature[0],signature[1],digest)
    if len(_preview_source_hashes)>256: _preview_source_hashes.pop(next(iter(_preview_source_hashes)))
    return digest


def saved_face_model_names() -> list[str]:
    """List real saved identities, excluding scratch/test tensors."""
    if not FACEFORGE_MODELS.is_dir():
        return []
    return sorted(path.name for path in FACEFORGE_MODELS.glob("*.safetensors")
                  if path.is_file() and not any(tag in path.stem.casefold() for tag in ("test", "old", "texture_bank")))


def event(job_id: str, stage: str, progress: float, message: str) -> None:
    check_job_cancelled(job_id)
    with db() as conn:
        conn.execute("UPDATE jobs SET stage=?,progress=?,message=? WHERE id=?", (stage, progress, message, job_id))
        conn.execute("INSERT INTO events(job_id,at,stage,progress,message) VALUES(?,?,?,?,?)", (job_id,time.time(),stage,progress,message))
        conn.execute("UPDATE projects SET stage=?,progress=?,message=? WHERE id=(SELECT project_id FROM jobs WHERE id=?)", (stage,progress,message,job_id))


class ProgressHeartbeat:
    """Repeat the last real stage while a long blocking SAM3 call is active.

    Heartbeats keep the phone informed that the worker is alive, but retain the
    last measured progress value so waiting time is never presented as work.
    """
    def __init__(self, job_id: str, interval: float = 15.0):
        self.job_id=job_id
        self.interval=interval
        self._lock=threading.Lock()
        self._stop=threading.Event()
        self._stage="starting"
        self._progress=0.02
        self._message="Preparing mask tracking"
        self._thread: threading.Thread | None=None

    def update(self, stage: str, progress: float, message: str) -> None:
        with self._lock:
            self._stage=stage
            self._progress=max(0.0,min(1.0,float(progress)))
            self._message=message
        event(self.job_id,stage,self._progress,message)

    def start(self) -> None:
        self._thread=threading.Thread(target=self._run,name=f"mask-progress-{self.job_id[:8]}",daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval+1)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            with self._lock:
                stage,progress,message=self._stage,self._progress,self._message
            try: event(self.job_id,stage,progress,f"Still working · {message}")
            except JobCancelled: return


def friendly_job_error(error: str) -> str:
    """Keep mobile errors actionable; tracebacks stay in the PC diagnostic log."""
    lines = str(error or "").splitlines()
    first_line = lines[0].strip() if lines else ""
    if "could not extract the image reference mask" in str(error).lower():
        return "SCAIL-2 could not extract a usable person mask from the approved appearance reference. Review the prepared reference in Step 4 before retrying."
    # Prefer the explicit best-candidate summary. The diagnostic also lists
    # every intermediate sliding-window file (81f, 153f, ...); parsing the
    # first parenthesized frame count reports the first window as the result.
    best_match=re.search(r"best candidate had\s+(\d+)\s+of\s+(\d+)\s+frames",str(error),re.IGNORECASE)
    if best_match:
        actual,expected=map(int,best_match.groups())
        missing=max(0,expected-actual)
        return f"Render rejected: Wan2GP's best candidate contained {actual} of {expected} frames ({missing} missing). The incomplete video was not promoted. See the PC diagnostic log."
    frame_match=re.search(r"complete (\d+)-frame.*?\((\d+)f\s+(\d+)x(\d+)\)",str(error),re.IGNORECASE)
    if frame_match:
        expected,actual=map(int,frame_match.groups()[:2])
        return f"Render rejected: Wan2GP produced {actual} of {expected} requested frames. The incomplete video was not promoted."
    if "mostly black" in str(error).lower() or "almost entirely black" in str(error).lower():
        return "Render rejected: Wan2GP returned an almost entirely black video before export. The blank candidate was not promoted. See the PC diagnostic log."
    return first_line[:500]


def _canonical_settings(value: str | dict[str, Any]) -> str:
    try:
        parsed=json.loads(value) if isinstance(value,str) else value
    except (TypeError,ValueError,json.JSONDecodeError):
        parsed={"_raw":str(value)}
    return json.dumps(parsed,sort_keys=True,separators=(",",":"),ensure_ascii=False)


def retry_attempt_count(project_id: str, kind: str, settings: str | dict[str, Any]) -> int:
    canonical=_canonical_settings(settings)
    with db() as conn:
        rows=conn.execute("SELECT settings FROM jobs WHERE project_id=? AND kind=? AND status='failed'",(project_id,kind)).fetchall()
    return sum(_canonical_settings(row["settings"])==canonical for row in rows)


def retry_allowed(status: str, failed_attempts: int) -> bool:
    """A deliberate retry may create a new attempt after an earlier one stops."""
    return status in ("failed","canceled")


def track_selection_changed(settings: dict[str, Any], project: dict[str, Any]) -> bool:
    """A failed track can be retried only while its captured points are current."""
    if settings.get("_maskPointsSnapshot") is None:
        return True
    try:
        snapshot=settings.get("_maskPointsSnapshot") or []
        current=project.get("mask_points") or []
        return not secrets.compare_digest(mask_points_revision(snapshot),mask_points_revision(current))
    except (TypeError,ValueError):
        return True


def stale_track_retry_message() -> str:
    return "These mask points changed after the failed attempt. Open Create → Step 3, review the current Include/Exclude dots, then build the mask again."


def job_task_details(kind: str, settings: dict[str, Any], project: dict[str, Any]) -> tuple[str,str]:
    """Return user-facing model/configuration and safe input-name summaries."""
    name=str(project.get("name") or "Project")
    ref=Path(str(project.get("reference_path") or "")).name or "no reference"
    video=Path(str(project.get("video_path") or "")).name or "no driver video"
    frames=0
    if kind=="render":
        start=int(settings.get("startFrame",0) or 0)
        end=settings.get("endFrame")
        source_frames=int(project.get("frames") or 0)
        frames=(int(end)-start+1) if end is not None else max(0,source_frames-start)
        resolution=str(settings.get("resolution") or "832x480")
        lora=str(settings.get("lora") or "none").replace("rank128","LightX2V rank-128").replace("rank64","LightX2V rank-64")
        cache=str(settings.get("cache") or "off").replace("tea_15","TeaCache 1.5x").replace("tea_175","TeaCache 1.75x").replace("mag_15","MagCache 1.5x")
        pad=int(settings.get("_tailPadFrames",0) or 0)
        details=(f"SCAIL-2 14B INT8 · {settings.get('steps') or 8} steps · {resolution} · "
                 f"CFG {settings.get('cfg',1)} / shift {settings.get('shift',1)} · {lora} · {cache} · seed {settings.get('seed',42017)} · {frames} source frames"+
                 (f" · {pad} tail frames padded then trimmed" if pad else ""))
    elif kind=="qwen":
        details=f"Qwen Image 2.1 guide · {settings.get('resolution',640)}px · seed {settings.get('seed',42017)}"
    elif kind=="track":
        source_frames=int(project.get("frames") or 0)
        start=int(settings.get("startFrame",0) or 0);end=int(settings.get("endFrame",source_frames-1) or 0)
        frames=max(0,end-start+1)
        width=int(project.get("width") or 0);height=int(project.get("height") or 0)
        dimensions=f" · {width}×{height}" if width and height else ""
        scope="full clip" if start==0 and end>=source_frames-1 else f"frames {start+1}–{end+1}"
        details=f"SAM3 mask · {frames} frames selected of {source_frames} total · {scope}{dimensions} · {len(settings.get('_maskPointsSnapshot') or project.get('mask_points') or [])} correction points"
    elif kind=="mask_preview":
        details=f"SAM3 mask preview · source frame {settings.get('frame','?')}"
    elif kind=="finish":
        face=settings.get("faceModel") or ("reference face" if settings.get("sourceFace") else "FaceForge off")
        details=f"FaceForge {face} · AI Upscaler Next Real-ESRGAN 2x"
    else:
        details=kind.replace("_"," ").title()
    chosen=settings.get("referenceChoice")
    reference_use=(f" · Applied reference: {('Qwen guide from ' if chosen=='guide' else 'original photo ' if chosen=='original' else '')}{ref}" if kind=="render" else "")
    fps=float(project.get("fps") or 0)
    # Preserve useful detail for short clips; whole-second rounding reports
    # a nine-frame (~0.4s) QA sample as "0s" in the mobile Jobs card.
    duration=(f"{frames/fps:.2f} s" if kind=="render" and fps>0 and frames/fps<10
              else format_duration(frames/fps) if kind=="render" and fps>0 else "")
    return details,f"Project: {name}{reference_use} · Driver: {video}"+(f" · {frames} frames"+(f" / {duration}" if duration else "") if kind=="render" else "")


def job_media_changed(row: Any, settings: dict[str,Any]) -> bool:
    expected=settings.get("_mediaRevision")
    if expected:
        return expected!=derived_dir(row["project_id"]).name
    project=get_project(row["project_id"])
    created=float(row["created"])
    return any(Path(project[field]).stat().st_mtime>created+.001
               for field in ("reference_path","video_path") if project.get(field))


def public_job(row: Any) -> dict[str, Any]:
    out = dict(row)
    out["cancelRequested"] = bool(out.get("cancel_requested", 0))
    out["error"] = friendly_job_error(out.get("error", ""))
    if out.get("status") in ("failed", "canceled", "interrupted"):
        out.update(recovery_for(out.get("error") or out.get("message") or ""))
    try: settings=json.loads(out.get("settings") or "{}")
    except (TypeError,ValueError,json.JSONDecodeError): settings={}
    try:
        origin=str(settings.get("_clientOrigin") or "unknown")
        out["clientOrigin"] = origin if origin in {"android", "hermes"} else "unknown"
        out["clientOriginLabel"] = {"android":"SCAIL Studio app", "hermes":"Hermes workflow", "unknown":"Source unknown"}.get(out["clientOrigin"], "Source unknown")
        with db() as conn:
            project=conn.execute("SELECT name,reference_path,video_path,frames,fps,mask_points FROM projects WHERE id=?",(out.get("project_id"),)).fetchone()
        project=dict(project) if project else {}
        try: project["mask_points"]=json.loads(project.get("mask_points") or "[]")
        except (TypeError,ValueError,json.JSONDecodeError): project["mask_points"]=[]
        out["taskDetails"],out["inputSummary"]=job_task_details(out.get("kind",""),settings,project)
        attempts=retry_attempt_count(out.get("project_id",""),out.get("kind",""),settings)
        out["sameConfigFailures"]=attempts
        out["retryAllowed"]=retry_allowed(out.get("status",""),attempts)
        if out.get("status") in ("failed","canceled") and out.get("kind")!="finish" and job_media_changed(out,settings):
            out["retryAllowed"]=False
            out["retryBlockedReason"]="The project media changed. Start a new render using the current video and reference."
        elif out.get("status") in ("failed","canceled") and out.get("kind")=="track" and track_selection_changed(settings,project):
            out["retryAllowed"]=False
            out["retryBlockedReason"]=stale_track_retry_message()
        else:
            out["retryBlockedReason"]=""
    except Exception:
        out["taskDetails"]=out.get("kind","").replace("_"," ").title()
        out["inputSummary"]=""
        out["retryAllowed"]=retry_allowed(out.get("status",""),0)
        out["retryBlockedReason"]=""
    out["diagnosticAvailable"] = (LOGS / f"{out.get('id', '')}.log").is_file()
    return out


def safe_delivery_name(value: str, fallback: str = "SCAIL video") -> str:
    """Create a readable Windows-safe name for user-facing deliverables."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(value or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:72]
    return cleaned or fallback


def new_delivery_folder(project_name: str) -> Path:
    DELIVERY_ROOT.mkdir(parents=True, exist_ok=True)
    return DELIVERY_ROOT


def metadata_path_for(raw_path: str | Path) -> Path:
    raw = Path(raw_path)
    per_result=raw.with_suffix(".json")
    if raw.parent.resolve()==DELIVERY_ROOT.resolve(): return per_result
    if per_result.is_file(): return per_result
    # Keep reading metadata written by older releases that used one sidecar per folder.
    legacy=raw.parent / "Settings and timings.json"
    return legacy if legacy.is_file() else per_result


def spec_path_for(raw_path: str | Path) -> Path:
    raw = Path(raw_path)
    per_result = raw.with_name(f"{raw.stem}__SPEC.txt")
    if raw.parent.resolve()==DELIVERY_ROOT.resolve(): return per_result
    if per_result.is_file(): return per_result
    legacy=raw.parent / "Settings and timings.txt"
    if legacy.is_file(): return legacy
    old_spec=raw.parent / "SPEC.txt"
    return old_spec if old_spec.is_file() else per_result


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return (f"{hours}h " if hours else "") + (f"{minutes}m " if hours or minutes else "") + f"{secs}s"


def get_project(project_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Project not found")
    out = dict(row)
    for key in ("mask_points", "settings"):
        try: out[key] = json.loads(out[key] or "{}")
        except Exception: out[key] = [] if key == "mask_points" else {}
    out["media_revision"]=media_revision(out)
    out["video_revision"]=video_revision(out)
    for field in ("reference_path", "video_path"):
        out[field]=resolve_media_path(out.get(field))
    out["mask_ready"]=tracked_mask_ready(out)
    mask_meta={}
    if out["mask_ready"]:
        mask_meta=json.loads(Path(out["mask_path"]).with_suffix(".json").read_text(encoding="utf-8"))
    out["mask_sha256"]=mask_meta.get("maskSha256","")
    out["mask_start_frame"]=int(mask_meta.get("startFrame",0)) if out["mask_ready"] else -1
    out["mask_end_frame"]=int(mask_meta.get("endFrame",int(out.get("frames") or 1)-1)) if out["mask_ready"] else -1
    out["mask_source_frames"]=int(mask_meta.get("sourceFrames",out.get("frames") or 0)) if out["mask_ready"] else 0
    out["mask_manifest"]={"artifactId":str(mask_meta.get("maskSha256") or ""),
        "producerJobId":str(mask_meta.get("producerJobId") or ""),
        "pointRevision":str(mask_meta.get("pointRevision") or ""),
        "videoRevision":str(mask_meta.get("videoRevision") or ""),
        "startFrame":out["mask_start_frame"],"endFrame":out["mask_end_frame"],
        "correctionFrames":sorted({int(x.get("sourceFrame",x.get("frame",0))) for x in (mask_meta.get("correctionAnchors") or mask_meta.get("points") or [])}),
        "correctionAnchors":list(mask_meta.get("correctionAnchors") or []),
        "issues":list(mask_meta.get("reviewIssues") or [])} if out["mask_ready"] else None
    guide_meta={}
    guide_path=Path(out["guide_path"]) if out.get("guide_path") else None
    if guide_path and guide_path.is_file():
        out["guide_sha256"]=file_hash(guide_path)
        try: guide_meta=json.loads(guide_path.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError,ValueError): guide_meta={}
    else:
        out["guide_sha256"]=""
    ref_path=Path(out["reference_path"]) if out.get("reference_path") else None
    out["reference_sha256"]=file_hash(ref_path) if ref_path and ref_path.is_file() else ""
    out["guide_job_id"]=str(guide_meta.get("job_id") or "")
    out["guide_media_revision"]=str(guide_meta.get("media_revision") or "")
    out["guide_seed"]=int(guide_meta.get("seed",-1) or -1)
    approval=(out["settings"].get("referenceApproval") or {}) if isinstance(out.get("settings"),dict) else {}
    prepared=None
    try:
        if approval.get("artifactId"):
            prepared=get_prepared_reference(str(approval["artifactId"]),out["id"])
            if prepared.get("source_revision")!=reference_revision(out,prepared["route"]): prepared["current"]=False
            else: prepared["current"]=True
            prepared["approved"]=bool(prepared.get("status")=="ready" and prepared.get("approved")
                and prepared["current"] and prepared.get("image_sha256")==approval.get("imageSha256")
                and prepared.get("mask_sha256")==approval.get("maskSha256"))
        else:
            with db() as conn: latest=conn.execute("SELECT id FROM prepared_references WHERE project_id=? ORDER BY created DESC LIMIT 1",(out["id"],)).fetchone()
            if latest: prepared=get_prepared_reference(str(latest["id"]),out["id"]); prepared["current"]=prepared.get("source_revision")==reference_revision(out,prepared["route"]); prepared["approved"]=False
    except HTTPException:
        prepared=None
    out["prepared_reference"]=prepared
    out["output_artifacts"]=project_output_artifacts(str(out["id"]))
    if prepared and prepared.get("approved"):
        approved=prepared["image_path"]
        out["approved_reference_artifact_id"]=prepared["id"]
    elif out.get("guide_choice")=="guide":
        valid=(approval.get("choice")=="guide" and approval.get("guideSha256")==out["guide_sha256"]
               and approval.get("guideJobId")==out["guide_job_id"]
               and approval.get("mediaRevision")==out["media_revision"]
               and out["guide_media_revision"]==out["media_revision"])
        approved=out.get("guide_path") if valid else None
    else:
        approved=out.get("reference_path") if out.get("guide_choice")=="original" else None
    out["approved_reference_sha256"]=file_hash(Path(approved)) if approved and Path(approved).is_file() else ""
    out["mask_status"]="Tracked person mask ready" if out["mask_ready"] else "Build the person mask before rendering"
    return out


def _run(cmd: list[str], timeout: int = 3600) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "Command failed")[-5000:])
    return result


def media_info(path: Path) -> dict[str, Any]:
    result = _run([str(FFPROBE), "-v", "error", "-count_frames", "-show_entries", "stream=codec_type,width,height,avg_frame_rate,r_frame_rate,nb_read_frames,duration:stream_tags=rotate:stream_side_data=rotation:format=duration", "-of", "json", str(path)])
    data = json.loads(result.stdout)
    streams=data.get("streams",[])
    stream=next((s for s in streams if s.get("codec_type")=="video"),None)
    if stream is None: raise RuntimeError(f"No video stream in {path}")
    fps_s = stream.get("avg_frame_rate", "0/1").split("/")
    fps = float(fps_s[0]) / max(float(fps_s[1]), 1) if len(fps_s) == 2 else 0.0
    nominal_s = stream.get("r_frame_rate", "0/1").split("/")
    nominal_fps = float(nominal_s[0]) / max(float(nominal_s[1]), 1) if len(nominal_s) == 2 else 0.0
    frames = int(stream.get("nb_read_frames") or 0)
    if not frames:
        frames = max(1, round(float(data.get("format", {}).get("duration", 0)) * fps))
    rotation=0
    for item in stream.get("side_data_list",[]):
        if "rotation" in item: rotation=int(round(float(item["rotation"])))%360;break
    if rotation==0:
        try: rotation=int(round(float(stream.get("tags",{}).get("rotate",0))))%360
        except (TypeError,ValueError): rotation=0
    width,height=int(stream["width"]),int(stream["height"])
    display_width,display_height=display_dimensions(width,height,rotation)
    return {"width": display_width, "height": display_height, "codedWidth":width,"codedHeight":height,"rotation":rotation,"fps": fps,"nominal_fps":nominal_fps, "frames": frames, "duration": frames / fps if fps else 0,"has_audio":any(s.get("codec_type")=="audio" for s in streams)}


def prepare_control_video(source: Path, output: Path, width: int, height: int, start_frame: int = 0, end_frame: int | None = None, tail_pad_frames: int = 0) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    # Keep the full picture; letterbox into the generation canvas rather than stretching/cropping.
    info=media_info(source)
    end_frame=info["frames"]-1 if end_frame is None else end_frame
    # Wan2GP uses an integer control FPS. Preserve exact frame indices and give
    # every decoded frame a matching CFR timestamp; passthrough VFR timestamps
    # can make its final sliding window decode fewer frames than requested.
    control_fps=max(1,int(round(info.get("fps") or info.get("nominal_fps") or 25)))
    trim=f"trim=start_frame={start_frame}:end_frame={end_frame+1},setpts=PTS-STARTPTS,"
    vf = trim+f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    if tail_pad_frames>0: vf+=f",tpad=stop_mode=clone:stop={int(tail_pad_frames)}"
    vf+=f",setpts=N/({control_fps}*TB)"
    _run([str(FFMPEG), "-y", "-i", str(source), "-vf", vf, "-map", "0:v:0", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-r", str(control_fps), "-fps_mode", "cfr", str(output)], timeout=7200)
    prepared=media_info(output)
    expected_frames=end_frame-start_frame+1+int(tail_pad_frames)
    if prepared["frames"]!=expected_frames or abs(prepared["fps"]-control_fps)>0.001:
        output.unlink(missing_ok=True)
        raise RuntimeError(f"Prepared control video must be constant {control_fps} fps with exactly {expected_frames} frames; got {prepared['frames']} frames at {prepared['fps']:.6f} fps")


def decode_mask_preview_frame(source: Path, frame_index: int, width: int = 832, height: int = 480) -> tuple[Any, int, int]:
    """Decode and letterbox one exact source frame without transcoding the whole clip."""
    if frame_index < 0:
        raise ValueError("Mask preview frame must be a non-negative source-frame index")
    vf=(f"select=eq(n\\,{frame_index}),scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1")
    decoded=subprocess.run(
        [str(FFMPEG), "-v", "error", "-i", str(source), "-vf", vf,
         "-vsync", "0", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        capture_output=True, timeout=120)
    if decoded.returncode:
        raise RuntimeError(decoded.stderr.decode("utf-8", errors="replace")[-2000:])
    expected=width*height*3
    if len(decoded.stdout)!=expected:
        raise RuntimeError(f"Mask preview frame decode mismatch: got {len(decoded.stdout)} bytes, expected {expected}")
    import numpy as np
    return np.frombuffer(decoded.stdout,dtype=np.uint8).reshape(height,width,3),width,height


def scail2_legal_model_frames(source_frames: int) -> int:
    """Wan's temporal VAE grid is 4n+1; round upward to preserve source coverage."""
    source_frames=max(5,int(source_frames))
    return ((source_frames-1+3)//4)*4+1


def wan_generation_stage(phase: str, message: str, gen: dict[str, Any]) -> str:
    text=(str(phase or "")+" "+str(message or "")).casefold()
    if "vae decoding" in text or "decoding" in text: return "decoding"
    if "denoising" in text or "sampling" in text or (isinstance(gen.get("progress_args"),(list,tuple)) and gen.get("progress_args")):
        return "sampling"
    if "encoding image features" in text: return "encoding_image_features"
    if "text encoder" in text or "encoding text" in text: return "encoding_text"
    if "mask" in text and ("prepar" in text or "process" in text): return "preparing_mask"
    if "loading" in text or "load model" in text: return "loading_model"
    return re.sub(r"[^a-z0-9]+","_",str(phase or "preparing").casefold()).strip("_") or "preparing"


def black_video_fraction(path: Path) -> float:
    """Return the fraction of the clip flagged as black by FFmpeg's full-frame detector."""
    result=subprocess.run([str(FFMPEG),"-hide_banner","-i",str(path),"-vf","blackdetect=d=0:pix_th=0.10","-an","-f","null","-"],
        capture_output=True,text=True,timeout=1800,encoding="utf-8",errors="replace")
    if result.returncode: raise RuntimeError((result.stderr or result.stdout or "Black-frame validation failed")[-2000:])
    duration=media_info(path)["duration"]
    if duration<=0: raise RuntimeError("Cannot validate black-frame content of a zero-duration video")
    black_seconds=sum(float(x) for x in re.findall(r"black_duration:\s*([0-9.]+)",result.stderr+result.stdout))
    return min(1.0,black_seconds/duration)


def validate_faceforge_video(source: Path, candidate: Path) -> dict[str, Any]:
    """Reject a FaceForge result that cannot safely replace its immutable source artifact."""
    if not candidate.is_file() or candidate.stat().st_size < 1024:
        raise RuntimeError("FaceForge finished without a readable video file; the raw render is still available.")
    source_info=media_info(source);candidate_info=media_info(candidate)
    expected=(source_info["frames"],source_info["width"],source_info["height"])
    actual=(candidate_info["frames"],candidate_info["width"],candidate_info["height"])
    if expected != actual or abs(float(source_info.get("nominal_fps") or source_info["fps"])-float(candidate_info.get("nominal_fps") or candidate_info["fps"])) > .01:
        raise RuntimeError(f"FaceForge output failed validation: expected {expected[0]} frames at {source_info['fps']:.3f} fps and {expected[1]}x{expected[2]}, got {actual[0]} at {candidate_info['fps']:.3f} fps and {actual[1]}x{actual[2]}. The raw render is still available.")
    if source_info.get("has_audio") and not candidate_info.get("has_audio"):
        raise RuntimeError("FaceForge output lost the source audio track; the raw render is still available.")
    if black_video_fraction(candidate) >= .90:
        raise RuntimeError("FaceForge output is almost entirely black and was not added to Results. The raw render is still available.")
    return candidate_info


def source_point_to_canvas(x: float, y: float, source_w: int, source_h: int, canvas_w: int, canvas_h: int) -> tuple[float,float]:
    """Map normalized taps on the unpadded source into the letterboxed model canvas."""
    source_ratio=source_w/max(source_h,1); canvas_ratio=canvas_w/max(canvas_h,1)
    if canvas_ratio>source_ratio:
        content_w=max(1,min(canvas_w,round(canvas_h*source_ratio/2)*2)); content_h=canvas_h
    else:
        content_w=canvas_w; content_h=max(1,min(canvas_h,round(canvas_w/source_ratio/2)*2))
    pad_x=(canvas_w-content_w)/2; pad_y=(canvas_h-content_h)/2
    return (min(1,max(0,(pad_x+x*content_w)/canvas_w)),min(1,max(0,(pad_y+y*content_h)/canvas_h)))


def display_dimensions(width: int, height: int, rotation: int) -> tuple[int,int]:
    return (height,width) if rotation%360 in (90,270) else (width,height)


def points_for_trim(points: list[dict[str, Any]], start_frame: int, end_frame: int) -> list[dict[str, Any]]:
    """Keep anchors inside an inclusive source-frame range and rebase them to the clip."""
    local=[]
    for point in points:
        source_frame=int(point.get("frame",0))
        if start_frame<=source_frame<=end_frame:
            trim_frame=source_frame-start_frame
            if not 0<=trim_frame<=end_frame-start_frame:
                raise ValueError(f"Correction at source frame {source_frame+1} has an invalid trim-relative frame.")
            local.append(dict(point,sourceFrame=source_frame,trimFrame=trim_frame,frame=trim_frame))
    return local


def tracking_points_for_range(points: list[dict[str, Any]], total_frames: int,
                              start_frame: int, end_frame: int) -> list[dict[str, Any]]:
    """Validate every editor point before mapping it to trim-relative SAM3 indices."""
    for point in points:
        try: source_frame=int(point.get("frame",0))
        except (TypeError,ValueError): raise ValueError("A correction has no valid source-frame index. Reopen the mask editor and add it again.")
        if source_frame<0 or source_frame>=total_frames:
            raise ValueError(f"Correction frame {source_frame+1} is outside the uploaded video ({total_frames} frames). Reopen the mask editor and correct its frame.")
        if source_frame<start_frame or source_frame>end_frame:
            raise ValueError(f"Correction at source frame {source_frame+1} is outside the selected clip ({start_frame+1}–{end_frame+1}). Move or remove that correction, then rebuild the mask.")
    return points_for_trim(points,start_frame,end_frame)


def tracked_mask_slice(mask_start: int, mask_end: int, source_frames: int,
                       render_start: int, render_end: int) -> tuple[int,int] | None:
    """Map an approved full-source or exact-trim mask onto a render clip."""
    if mask_start==0 and mask_end==source_frames-1:
        return render_start,render_end
    if mask_start==render_start and mask_end==render_end:
        return 0,render_end-render_start
    return None


def mask_range_matches_selection(mask_start: int, mask_end: int, source_frames: int,
                                 selected_start: int, selected_end: int) -> bool:
    return tracked_mask_slice(mask_start,mask_end,source_frames,selected_start,selected_end) is not None


def should_reuse_tracked_mask(points: list[dict[str, Any]], start_frame: int, end_frame: int,
                              require_tracked_mask: bool) -> bool:
    """A required verified full-source mask is reusable for every in-range trim."""
    trimmed=points_for_trim(points,start_frame,end_frame)
    # Optional legacy behavior only reuses an unverified mask when the range
    # leaves every source-frame point unchanged (sourceFrame/trimFrame metadata
    # added by the mapper is intentionally ignored for this comparison).
    if require_tracked_mask: return True
    if len(trimmed)!=len(points): return False
    return all(int(local.get("frame",-1))==int(source.get("frame",-2))
               for source,local in zip(points,trimmed))


def sampling_progress(message: str, gradio_percent: float | None) -> float:
    """Return project progress for Wan2GP's 84–98% sampling phase."""
    window_match=re.search(r"Sliding Window\s+(\d+)/(\d+)",message,re.IGNORECASE)
    step_match=re.search(r"(?:^|\s)(\d+)/(\d+)\s*\[",message)
    if window_match and step_match:
        window_index,window_count=map(int,window_match.groups())
        step_index,step_count=map(int,step_match.groups())
        if window_count>0 and step_count>0:
            fraction=((max(1,window_index)-1)+min(step_index,step_count)/step_count)/window_count
            return .84+.14*min(1.0,max(0.0,fraction))
    # When Wan2GP does not expose step counters (the SCAIL callback sometimes
    # reports only elapsed/estimated denoising time), publish a labelled
    # estimate instead of leaving the phone at a frozen 84% for the whole run.
    time_match=re.search(r"\|\s*((?:\d+h\s*)?(?:\d+m\s*)?\d+(?:\.\d+)?s)\s*/\s*((?:\d+h\s*)?(?:\d+m\s*)?\d+(?:\.\d+)?s)",message,re.IGNORECASE)
    if time_match:
        def seconds(value: str) -> float:
            return sum(float(amount)*(3600 if unit.lower()=="h" else 60 if unit.lower()=="m" else 1)
                       for amount,unit in re.findall(r"(\d+(?:\.\d+)?)\s*([hms])",value,re.IGNORECASE))
        elapsed,total=map(seconds,time_match.groups())
        if total>0:
            return .84+.14*min(1.0,max(0.0,elapsed/total))
    # A Gradio percentage is often progress of an inner stage (prompt encoding,
    # mask creation, or one window), not sampling progress across the full job.
    # Hold the project at the sampling baseline until a step counter or ETA arrives.
    return .84


class SamplingStepTracker:
    """Format Wan2GP's scheduled step counters and estimate remaining sampling time."""
    def __init__(self) -> None:
        self.previous: tuple[int, int, int] | None = None
        self.previous_at: float | None = None
        self.step_seconds: list[float] = []

    def update(self, gen: dict[str, Any], message: str, now: float | None = None) -> str:
        now = time.monotonic() if now is None else now
        args = gen.get("progress_args") or gen.get("last_progress_args")
        step_index = step_count = 0
        if isinstance(args, (list, tuple)) and args and isinstance(args[0], (list, tuple)) and len(args[0]) >= 2:
            try:
                step_index, step_count = int(args[0][0]), int(args[0][1])
            except (TypeError, ValueError):
                step_index = step_count = 0
        match = re.search(r"(?:^|\s)(\d+)/(\d+)\s*\[", message)
        if (step_index <= 0 or step_count <= 0) and match:
            step_index, step_count = map(int, match.groups())
        if step_count <= 0 or step_index <= 0:
            return message or "Sampling · waiting for step update"

        window = max(1, int(gen.get("window_no", 1) or 1))
        windows = max(window, int(gen.get("total_windows", 1) or 1))
        key = (window, step_index, step_count)
        if key != self.previous:
            if self.previous and self.previous_at is not None:
                old_window, old_step, old_count = self.previous
                elapsed = now - self.previous_at
                if old_window == window and old_count == step_count and step_index > old_step and 0.05 <= elapsed <= 3600:
                    self.step_seconds.append(elapsed / (step_index - old_step))
                    self.step_seconds = self.step_seconds[-5:]
            self.previous, self.previous_at = key, now

        parts = [f"Window {window}/{windows}", f"Step {min(step_index, step_count)}/{step_count}"]
        if self.step_seconds:
            average = sum(self.step_seconds) / len(self.step_seconds)
            remaining_steps = max(0, windows * step_count - ((window - 1) * step_count + min(step_index, step_count)))
            parts.append(f"avg {format_duration(average)}/step")
            parts.append(f"~{format_duration(average * remaining_steps)} remaining")
        else:
            parts.append("measuring step time")
        phase = str(gen.get("progress_phase", ("", 0))[0] if isinstance(gen.get("progress_phase"), (tuple, list)) else "")
        if phase and phase.casefold() not in ("denoising", "sampling"):
            parts.append(phase)
        return " · ".join(parts)


def select_complete_video_candidate(candidates: list[dict[str, Any]], expected_frames: int,
                                    expected_width: int, expected_height: int) -> dict[str, Any]:
    """Select the newest Wan2GP output that satisfies the requested full-clip contract."""
    frame_matching=[item for item in candidates if int(item.get("frames",0))==expected_frames
              and int(item.get("width",0))==expected_width and int(item.get("height",0))==expected_height]
    matching=[item for item in frame_matching if item.get("contentValid",True)]
    if frame_matching and not matching:
        raise RuntimeError(f"Wan2GP returned an almost entirely black {expected_frames}-frame render before app export; black-frame checks rejected the candidate(s).")
    if not matching:
        observed_candidates=sorted(candidates,key=lambda item:int(item.get("frames",0)),reverse=True)
        observed=", ".join(f"{item.get('path')} ({item.get('frames')}f {item.get('width')}x{item.get('height')})"
                           for item in observed_candidates) or "no decodable output files"
        best=max(candidates,key=lambda item:int(item.get("frames",0)),default=None)
        best_status=(f"Wan2GP's best candidate had {int(best.get('frames',0))} of {expected_frames} frames at "
                     f"{int(best.get('width',0))}x{int(best.get('height',0))}; " if best else "")
        raise RuntimeError(f"{best_status}no complete {expected_frames}-frame {expected_width}x{expected_height} video was returned; candidates: {observed}")
    return max(matching,key=lambda item:(float(item.get("modified",0)),str(item.get("path",""))))


def resolve_scail_sampling(args: dict[str, Any], installed_loras: list[str]) -> dict[str, Any]:
    """Resolve SCAIL settings without dropping a requested adapter for cache-off runs."""
    preset=str(args.get("preset","fast_480p"))
    if preset=="original_quality":
        return {"steps":int(args.get("steps") or 40),"cfg":float(args.get("cfg") if args.get("cfg") is not None else 5.0),
                "shift":float(args.get("shift") if args.get("shift") is not None else 3.0),"lora_name":"","cache":"","cache_multiplier":0.0}
    medium=preset=="medium_480p"
    steps=int(args.get("steps") or (12 if medium else 8))
    cfg=float(args.get("cfg") if args.get("cfg") is not None else 1.0)
    shift=float(args.get("shift") if args.get("shift") is not None else 1.0)
    requested_lora=str(args.get("lora") or ("rank128" if medium else "none"))
    if medium and requested_lora=="none" and not bool(args.get("loraOverride")): requested_lora="rank128"
    lora_name=""
    if requested_lora in ("rank128","rank64"):
        lora_name=next((name for name in installed_loras if requested_lora in name.lower() and "lightx2v" in name.lower()),"")
        if not lora_name:
            raise RuntimeError(f"The selected {requested_lora} LightX2V adapter is not installed for SCAIL-2")
    cache_setting=str(args.get("cache") or ("tea_15" if medium else "off"))
    if medium and cache_setting=="off": cache_setting="tea_15"
    cache="mag" if cache_setting.startswith("mag") else ("tea" if cache_setting.startswith("tea") else "")
    multiplier=(1.75 if cache_setting=="tea_175" else 1.5) if cache=="tea" else (1.5 if cache else 0.0)
    return {"steps":steps,"cfg":cfg,"shift":shift,"lora_name":lora_name,"cache":cache,"cache_multiplier":multiplier}


def frame_path(project_id: str, frame_index: int) -> Path:
    p = get_project(project_id)
    if not p.get("video_path"):
        raise HTTPException(409, "Upload a video first")
    source_frames=int(p.get("frames") or 0)
    if frame_index < 0 or frame_index >= source_frames:
        raise HTTPException(416, f"Frame {frame_index+1} is outside this {source_frames}-frame video")
    # Use the same immutable project snapshot for both the input video and cache
    # namespace. A video replacement racing this request must never place an old
    # frame under the new video's cache directory.
    target = project_dir(project_id) / "media" / media_revision(p) / "preview" / f"frame-{frame_index:06d}.jpg"
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        # Seeking by frame_index / avg_frame_rate can show a neighboring frame
        # on VFR clips. SAM3 uses an exact decoded frame index, so the editor
        # must display that same source frame before accepting normalized taps.
        temp=target.with_name(target.stem+".part.jpg")
        temp.unlink(missing_ok=True)
        _run([str(FFMPEG), "-y", "-v", "error", "-i", p["video_path"],
              "-vf", f"select=eq(n\\,{frame_index})", "-vsync", "0", "-frames:v", "1", "-q:v", "2", str(temp)])
        if not temp.is_file() or temp.stat().st_size == 0:
            temp.unlink(missing_ok=True)
            raise HTTPException(404, f"Could not decode source frame {frame_index+1}; choose another frame or reload the video")
        os.replace(temp,target)
    return target


def clear_mask_previews(project_id: str) -> None:
    preview=derived_dir(project_id)/"preview"
    if preview.is_dir():
        for cached in preview.glob("mask-preview-*.png"):
            cached.unlink(missing_ok=True)
            cached.with_suffix(".json").unlink(missing_ok=True)


def mask_frame_path(project_id: str, frame_index: int) -> Path:
    p=get_project(project_id)
    target=project_dir(project_id)/"media"/media_revision(p)/"preview"/f"tracked-mask-{str(p.get('mask_sha256') or 'untracked')[:20]}-{frame_index:06d}.png"
    target.parent.mkdir(parents=True,exist_ok=True)
    if not p.get("mask_path"):
        preview=latest_mask_preview_path_for_project(project_id,p,frame_index)
        if preview: return preview
        raise HTTPException(409,"Generate a mask preview or track the person through the clip first")
    if target.is_file(): return target
    metadata_path=Path(p["mask_path"]).with_suffix(".json")
    try:
        mask_meta=json.loads(metadata_path.read_text(encoding="utf-8"))
        track_start=int(mask_meta.get("startFrame",0))
        track_end=int(mask_meta.get("endFrame",int(p.get("frames") or 1)-1))
    except (OSError,ValueError,TypeError):
        track_start=0;track_end=int(p.get("frames") or 1)-1
    if frame_index<track_start or frame_index>track_end:
        raise HTTPException(409,f"This mask covers source frames {track_start+1}–{track_end+1}. Choose that clip range or rebuild the mask for this range.")
    if not target.exists():
        import numpy as np
        from PIL import Image
        extracted=target.with_name(target.stem+"-canvas.png")
        local_frame=frame_index-track_start
        _run([str(FFMPEG),"-y","-i",p["mask_path"],"-vf",f"select=eq(n\,{max(0,local_frame)})","-vsync","0","-frames:v","1",str(extracted)])
        # The uploaded video is encrypted at rest. Geometry is already
        # recorded from the validated upload, so overlay generation must not
        # decode that encrypted file just to learn its aspect ratio.
        source_w=int(p.get("width") or 0); source_h=int(p.get("height") or 0)
        if source_w<=0 or source_h<=0:
            # Compatibility for old project rows that predate persisted source
            # dimensions. The authenticated frame route handles decryption.
            src=Image.open(frame_path(project_id,frame_index)); source_w,source_h=src.size; src.close()
        mask=Image.open(extracted).convert("RGB"); extracted.unlink(missing_ok=True)
        mw,mh=mask.size; source_ratio=source_w/max(source_h,1); canvas_ratio=mw/max(mh,1)
        if canvas_ratio>source_ratio:
            content_w=max(1,min(mw,round(mh*source_ratio))); left=(mw-content_w)//2; mask=mask.crop((left,0,left+content_w,mh))
        elif canvas_ratio<source_ratio:
            content_h=max(1,min(mh,round(mw/source_ratio))); top=(mh-content_h)//2; mask=mask.crop((0,top,mw,top+content_h))
        rgb=np.asarray(mask,dtype=np.uint8)
        blue=(rgb[:,:,2]>100)&(rgb[:,:,2]>rgb[:,:,0]*1.25)&(rgb[:,:,2]>rgb[:,:,1]*1.25)
        overlay=np.zeros((rgb.shape[0],rgb.shape[1],4),dtype=np.uint8)
        overlay[:,:,:3]=(24,144,255); overlay[:,:,3]=blue.astype(np.uint8)*132
        Image.fromarray(overlay,"RGBA").save(target)
    if not target.exists(): raise HTTPException(404,"Mask frame is not available")
    return target


def mask_points_revision(points: list[dict[str, Any]]) -> str:
    return hashlib.sha256(_canonical_settings(points).encode("utf-8")).hexdigest()


def mask_preview_cache_path(project_id: str, frame_index: int, job_id: str,
                            media_rev: str | None = None, video_rev: str | None = None,
                            point_rev: str | None = None) -> Path:
    project=get_project(project_id)
    media_rev=media_rev or project["media_revision"]
    video_rev=video_rev or video_revision(project)
    point_rev=point_rev or mask_points_revision(project.get("mask_points") or [])
    return project_dir(project_id)/"media"/media_rev/"preview"/f"mask-preview-{video_rev[:16]}-{point_rev[:16]}-{job_id}-{frame_index:06d}.png"


def mask_preview_artifact_for_job(project_id: str, frame_index: int, job_id: str,
                                 video_rev: str | None = None, point_rev: str | None = None,
                                 media_rev: str | None = None) -> Path:
    """Resolve and validate the durable preview emitted by this exact job."""
    path=mask_preview_cache_path(project_id,frame_index,job_id,media_rev,video_rev,point_rev)
    if not path.is_file():
        raise RuntimeError("SAM3 preview worker returned without saving this job's frame overlay")
    try:
        metadata=json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError,ValueError) as exc:
        raise RuntimeError("SAM3 preview artifact metadata is missing or invalid; preview the frame again") from exc
    project=get_project(project_id)
    expected_video=video_rev or video_revision(project)
    expected_points=point_rev or mask_points_revision(project.get("mask_points") or [])
    expected_media=media_rev or project["media_revision"]
    if (metadata.get("kind")!="single_frame_preview" or int(metadata.get("frame",-1))!=frame_index
            or metadata.get("producerJobId")!=job_id
            or not secrets.compare_digest(str(metadata.get("mediaRevision") or ""),str(expected_media))
            or not secrets.compare_digest(str(metadata.get("videoRevision") or ""),str(expected_video))
            or not secrets.compare_digest(str(metadata.get("pointRevision") or ""),str(expected_points))):
        raise RuntimeError("SAM3 preview artifact does not match this job's frame, video and correction snapshot")
    digest=file_hash(path)
    if not secrets.compare_digest(str(metadata.get("artifactId") or ""),digest):
        raise RuntimeError("SAM3 preview artifact changed after it was saved; preview the frame again")
    return path


def latest_mask_preview_path_for_project(project_id: str, project: dict[str,Any], frame_index: int) -> Path | None:
    video_rev=video_revision(project)[:16]
    points_rev=mask_points_revision(project.get("mask_points") or [])[:16]
    folder=project_dir(project_id)/"media"/media_revision(project)/"preview"
    candidates=list(folder.glob(f"mask-preview-{video_rev}-{points_rev}-*-{frame_index:06d}.png")) if folder.is_dir() else []
    return max(candidates,key=lambda path:path.stat().st_mtime_ns) if candidates else None


def latest_mask_preview_path(project_id: str, frame_index: int) -> Path | None:
    return latest_mask_preview_path_for_project(project_id,get_project(project_id),frame_index)


def current_mask_preview_review(project_id: str, frame_index: int) -> dict[str, Any] | None:
    """Return only a preview matching the current video and correction revisions."""
    path=latest_mask_preview_path(project_id,frame_index)
    if path is None or not path.is_file(): return None
    try: metadata=json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError,ValueError,json.JSONDecodeError): return None
    project=get_project(project_id)
    if (metadata.get("kind")!="single_frame_preview"
            or metadata.get("videoRevision")!=video_revision(project)
            or metadata.get("pointRevision")!=mask_points_revision(project.get("mask_points") or [])):
        return None
    return metadata


def mask_preview_correction_issue(project_id: str, frame_index: int) -> str | None:
    """Return a still-current failed anchor review so tracking cannot repeat it."""
    metadata=current_mask_preview_review(project_id,frame_index)
    if metadata is None: return None
    if metadata.get("reviewState")=="needs_correction":
        return str(metadata.get("reviewMessage") or "The saved frame preview found a correction that the mask does not honor. Edit the points and preview again.")
    return None


def wan_session():
    global _wan_session
    if _wan_session is None:
        sys.path.insert(0, str(WANGP))
        from shared.api import WanGPSession
        _wan_session = WanGPSession(root=WANGP, output_dir=DATA / "renders", console_output=False, console_isatty=False)
        _wan_session.ensure_ready()
    return _wan_session


def wan_generation_lock(client: str | None = None, job_id: str | None = None, operation: str = "SCAIL Studio GPU job"):
    """Acquire Wan2GP's in-process lock and the cross-process SAM3/Wan GPU lease."""
    # `_GENERATION_LOCK` belongs to shared.api, not the imported WebUI module.
    # api_cli imports and holds this exact lock around inference and model release.
    sys.path.insert(0, str(WANGP))
    from shared.api import _GENERATION_LOCK
    return _SharedWanGenerationLease(_GENERATION_LOCK,client,job_id,operation)


class _SharedWanGenerationLease:
    """Use the same Windows byte-range lease as Hermes SAM3 discovery."""
    lease_path = RUNTIME_CONFIG["gpuLeasePath"] or (DATA / "gpu_exclusive.lock")

    def __init__(self, local_lock, client: str | None = None, job_id: str | None = None, operation: str = "SCAIL Studio GPU job"):
        self.local_lock=local_lock
        self.client=client or _request_client_origin.get()
        self.job_id=job_id
        self.operation=operation
        self.stream=None

    def __enter__(self):
        self.local_lock.acquire()
        try:
            self.lease_path.parent.mkdir(parents=True,exist_ok=True)
            self.stream=self.lease_path.open("a+b")
            deadline=time.monotonic()+1800
            while True:
                try:
                    self.stream.seek(0)
                    if os.name=="nt":
                        import msvcrt
                        msvcrt.locking(self.stream.fileno(),msvcrt.LK_NBLCK,1)
                    else:
                        import fcntl
                        fcntl.flock(self.stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                    break
                except (OSError, BlockingIOError):
                    if time.monotonic()>=deadline:
                        raise TimeoutError("Timed out waiting for the shared Wan2GP/SAM3 GPU lease. Check whether Hermes is still running a SAM3 workflow, then retry.")
                    time.sleep(.5)
            owner={"pid":os.getpid(),"client":self.client,"operation":self.operation,"jobId":self.job_id,"acquiredAt":time.time()}
            self.owner_path=self.lease_path.with_suffix(self.lease_path.suffix+".owner.json")
            self.owner_path.write_text(json.dumps(owner),encoding="utf-8")
            return self
        except BaseException:
            if self.stream:
                self.stream.close();self.stream=None
            self.local_lock.release()
            raise

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.stream:
                try:
                    if os.name=="nt":
                        import msvcrt
                        self.stream.seek(0);msvcrt.locking(self.stream.fileno(),msvcrt.LK_UNLCK,1)
                    else:
                        import fcntl
                        fcntl.flock(self.stream.fileno(),fcntl.LOCK_UN)
                finally:
                    self.stream.close();self.stream=None
            try:
                owner=json.loads(self.owner_path.read_text(encoding="utf-8"))
                if owner.get("pid")==os.getpid(): self.owner_path.unlink(missing_ok=True)
            except (OSError,ValueError,AttributeError): pass
        finally:
            self.local_lock.release()


def sam3_selected_object_mask(outputs: dict[str, Any], target_object_id: int, height: int, width: int, palette: Any, color_map: dict[int, Any]):
    """Color only the requested SAM3 instance; never infer identity from area/order."""
    import numpy as np
    from preprocessing.sam3.preprocessor import _sam3_outputs_to_binary_mask
    raw_ids=outputs.get("out_obj_ids") if isinstance(outputs,dict) else None
    if raw_ids is None:
        raise RuntimeError("SAM3 did not return object identities for the tracked mask. Review prompts and retry.")
    ids=np.asarray(raw_ids).reshape(-1).astype(int).tolist()
    if target_object_id not in ids:
        return np.zeros((height,width,3),dtype=np.uint8)
    return _sam3_outputs_to_binary_mask(outputs,height,width,color_palette=palette,
        object_color_map=color_map,max_colored_objects=1,fill_hole_area=0)


def sam3_tracker_offload_policy(frame_count: int, free_gpu_bytes: int, total_gpu_bytes: int) -> dict[str, Any]:
    """Use Wan2GP's faster resident mode only for measured short-clip headroom."""
    resident = int(frame_count) <= 24 and int(free_gpu_bytes) >= 4 * 1024**3 and int(total_gpu_bytes) >= 5 * 1024**3
    return {"offload_video_to_cpu": not resident, "offload_state_to_cpu": not resident,
            "mode": "gpu-resident" if resident else "low-memory-cpu-offload"}


def sam3_native_point_payload(points: list[list[float]], labels: list[int], torch_module):
    """Keep click coordinates in predictor-native float32 even under BF16 autocast."""
    return (torch_module.as_tensor(points, dtype=torch_module.float32),
            torch_module.as_tensor(labels, dtype=torch_module.int32))


def sam3_reference_point_payload(points: list[dict[str, Any]], torch_module):
    """Reference-editor clicks are normalized; SAM3 scales them when rel_coordinates=True.

    Do not multiply normalized x/y by the canvas dimensions here. The predictor
    would scale those pixel coordinates a second time, sending corrections far
    outside the image and effectively ignoring Include/Exclude taps.
    """
    coords=[[float(point["x"]),float(point["y"])] for point in points]
    labels=[int(point.get("label",1)) for point in points]
    return sam3_native_point_payload(coords,labels,torch_module)


def sam3_reference_target_object_id(outputs: dict[str, Any], points: list[dict[str, Any]], height: int, width: int) -> int:
    """Bind reference corrections to the detected person nearest the Include anchors.

    SAM3 may return several instances and their order is not stable. Choose by
    prompt geometry, never by list position or largest-area fallback.
    """
    import numpy as np
    from PIL import Image
    from preprocessing.sam3.preprocessor import _to_numpy

    if not isinstance(outputs,dict) or outputs.get("out_binary_masks") is None or outputs.get("out_obj_ids") is None:
        raise RuntimeError("SAM3 did not return identified person masks for reference correction. Rebuild the reference mask and try again.")
    masks=_to_numpy(outputs["out_binary_masks"])
    if masks.ndim==2: masks=masks[None]
    elif masks.ndim==4 and masks.shape[1]==1: masks=masks[:,0]
    elif masks.ndim>3: masks=masks.reshape((-1,*masks.shape[-2:]))
    ids=_to_numpy(outputs["out_obj_ids"]).reshape(-1)
    if len(ids)!=len(masks) or not len(masks):
        raise RuntimeError("SAM3 returned inconsistent person identities for reference correction. Rebuild the reference mask and try again.")
    includes=[p for p in points if int(p.get("label",1))==1]
    excludes=[p for p in points if int(p.get("label",1))==0]
    if not includes:
        raise ValueError("Add at least one Include mark so reference corrections can target the intended person.")

    def pixel(point):
        return (min(width-1,max(0,int(round(float(point["x"])*(width-1))))),
                min(height-1,max(0,int(round(float(point["y"])*(height-1))))))
    include_xy=[pixel(p) for p in includes]; exclude_xy=[pixel(p) for p in excludes]
    scored=[]
    for index,(object_id,raw) in enumerate(zip(ids,masks)):
        binary=np.asarray(raw).astype(bool)
        if binary.shape!=(height,width):
            binary=np.asarray(Image.fromarray(binary.astype(np.uint8)*255).resize((width,height),Image.Resampling.NEAREST))>0
        if not binary.any():
            continue
        # A two-pixel tolerance handles raster-edge rounding; distances resolve
        # include points that intentionally add a small area beyond the seed.
        import cv2
        distance=cv2.distanceTransform((~binary).astype(np.uint8),cv2.DIST_L2,3)
        include_hits=sum(bool(binary[max(0,y-2):min(height,y+3),max(0,x-2):min(width,x+3)].any()) for x,y in include_xy)
        exclude_hits=sum(bool(binary[y,x]) for x,y in exclude_xy)
        distance_sum=sum(float(distance[y,x]) for x,y in include_xy)
        scored.append(((include_hits,-exclude_hits,-distance_sum,int(binary.sum()),-index),int(object_id)))
    if not scored:
        raise RuntimeError("SAM3 found no usable person mask to refine. Rebuild the reference mask and try again.")
    return max(scored,key=lambda item:item[0])[1]


def sam3_clean_reference_correction_mask(mask_rgb: Any, points: list[dict[str, Any]], max_hole_area: int = 64,
                                         max_speckle_area: int = 16):
    """Clean only tiny mask defects, while preserving every Include/Exclude click."""
    import cv2
    import numpy as np
    if mask_rgb.ndim!=3 or mask_rgb.shape[2]!=3:
        return mask_rgb
    height,width=mask_rgb.shape[:2]
    selected=((mask_rgb[:,:,2]>0)&(mask_rgb[:,:,2]>mask_rgb[:,:,0])).astype(np.uint8)
    if not selected.any(): return mask_rgb
    def points_honored(candidate):
        rgb=np.zeros((height,width,3),dtype=np.uint8);rgb[candidate!=0]=(0,0,255)
        return all(sam3_anchor_is_honored(rgb,p,lambda x,y:(x,y)) for p in points)

    # Fill only enclosed pinholes, never exterior background. Point anchors are
    # checked after each component so a deliberate Exclude hole stays open.
    count,labels,stats,_=cv2.connectedComponentsWithStats(1-selected,connectivity=8)
    for component in range(1,count):
        x,y,w,h,area=stats[component]
        if area<=max_hole_area and x>0 and y>0 and x+w<width and y+h<height:
            candidate=selected.copy();candidate[labels==component]=1
            if points_honored(candidate): selected=candidate
    # Drop only tiny isolated speckles and retain any component carrying an
    # Include anchor. This is analogous to SAM's optional sprinkle cleanup.
    count,labels,stats,_=cv2.connectedComponentsWithStats(selected,connectivity=8)
    for component in range(1,count):
        if int(stats[component,cv2.CC_STAT_AREA])>max_speckle_area: continue
        candidate=selected.copy();candidate[labels==component]=0
        if points_honored(candidate): selected=candidate
    cleaned=np.zeros_like(mask_rgb);cleaned[selected!=0]=(0,0,255)
    return cleaned


def sam3_enable_native_refinement(predictor) -> None:
    """Allow this predictor's interactive decoder to consume previous mask logits."""
    tracker = getattr(getattr(predictor, "model", None), "tracker", None)
    # SAM3.1 wraps the actual video tracker in Sam3MultiplexPredictorWrapper.
    model = getattr(tracker, "model", tracker)
    if model is not None and hasattr(model, "iter_use_prev_mask_pred"):
        model.iter_use_prev_mask_pred = True
    if model is not None and hasattr(model, "add_all_frames_to_correct_as_cond"):
        # A refined anchor must replace its original conditioning output;
        # otherwise preflight drops the new non-conditioning output and the
        # following frames propagate from the old uncorrected mask.
        model.add_all_frames_to_correct_as_cond = True
    propagate = getattr(tracker, "propagate_in_video", None)
    if callable(propagate) and not getattr(tracker, "_scail_safe_propagation", False):
        preflight = getattr(tracker, "propagate_in_video_preflight", None)
        if callable(preflight):
            def safe_preflight(state, *args, **kwargs):
                sam3_promote_refined_anchor_outputs(state)
                result = preflight(state, *args, **kwargs)
                sam3_reconcile_tracker_state(state)
                return result
            tracker.propagate_in_video_preflight = safe_preflight
        def safe_propagate(state, *args, **kwargs):
            sam3_reconcile_tracker_state(state)
            return propagate(state, *args, **kwargs)
        tracker.propagate_in_video = safe_propagate
        tracker._scail_safe_propagation = True


def sam3_anchor_failure(point: dict[str, Any], point_number: int, source_frame: int) -> str:
    """Explain that the model output violated the requested Include/Exclude polarity."""
    x=float(point.get("x",.5)); y=float(point.get("y",.5))
    if int(point.get("label",1)) == 1:
        return (f"SAM3 did not honor Include at source frame {source_frame}, point {point_number} (x={x:.4f}, y={y:.4f}): "
                "the requested replacement point is outside the selected mask. Keep the Include intent and retry the preview; "
                "if it still fails, refine the point on the intended person and preview again.")
    return (f"Exclude correction at source frame {source_frame}, point {point_number} (x={x:.4f}, y={y:.4f}) "
            "is still inside the selected mask: SAM3 did not honor this Exclude. The point belongs on the area/person "
            "to leave unchanged, even when that area is blue in the failed preview. Keep it there and retry the preview; "
            "if the area remains blue, add or refine an Exclude correction there. Do not move it outside the area to exclude.")


def sam3_anchor_export_failure(point: dict[str, Any], point_number: int, source_frame: int) -> str:
    """Use polarity-specific wording for final-mask validation without blaming valid Exclude placement."""
    return ("SAM3 did not honor the correction. " + sam3_anchor_failure(point,point_number,source_frame)
            + " The exported track is not attachable; correct this frame and rebuild.")


def sam3_anchor_is_honored(mask: Any, point: dict[str, Any], to_canvas_point) -> bool:
    """Check Include/Exclude polarity on the same raster pixel used for the final track."""
    import numpy as np
    height,width=mask.shape[:2]
    x,y=to_canvas_point(float(point.get("x",.5)),float(point.get("y",.5)))
    px=min(width-1,max(0,int(round(x*(width-1)))));py=min(height-1,max(0,int(round(y*(height-1)))))
    radius=max(1,int(round(min(width,height)*.004)))
    crop=mask[max(0,py-radius):min(height,py+radius+1),max(0,px-radius):min(width,px+radius+1)]
    selected=((crop[:,:,2]>0)&(crop[:,:,2]>crop[:,:,0])) if crop.ndim==3 else crop.astype(bool)
    if int(point.get("label",1))==1:
        return bool(np.any(selected))
    # Exclude is a safety constraint: the exact reviewed pixel must remain
    # background; nearby foreground is irrelevant for a point just outside an edge.
    center_y=min(selected.shape[0]-1,max(0,py-max(0,py-radius)))
    center_x=min(selected.shape[1]-1,max(0,px-max(0,px-radius)))
    return not bool(selected[center_y,center_x])


def sam3_prompt_with_refinement(predictor, request: dict[str, Any], points: list[dict[str, Any]],
                                to_canvas_point, extract_mask, *, cancel_check=None, diagnostics=None):
    """Retry an unsatisfied mixed prompt using SAM3's tracked-frame refinement lifecycle.

    Each refinement resends the complete point set for the same object; no pixels
    are fabricated and failed predictions still fail the caller's review gate.
    """
    attempt_started = time.monotonic()
    response = predictor.handle_request(request)
    sam3_reconcile_tracker_output_indices(predictor, request["session_id"])
    mask = extract_mask(response.get("outputs"))
    def record(candidate):
        if diagnostics is not None:
            import numpy as np
            selected=(candidate[:,:,2]>candidate[:,:,0]) if candidate.ndim==3 else candidate.astype(bool)
            failures=[index for index,p in enumerate(points,1) if not sam3_anchor_is_honored(candidate,p,to_canvas_point)]
            diagnostics.append({"coverage":round(float(np.mean(selected)),6),"unhonored":len(failures),
                                "unhonoredPointNumbers":failures,"elapsedSeconds":round(time.monotonic()-attempt_started,3)})
    record(mask)
    mixed = any(int(p.get("label", 1)) == 1 for p in points) and any(int(p.get("label", 1)) == 0 for p in points)
    if not mixed:
        return mask
    refined = False
    for _ in range(2):
        if all(sam3_anchor_is_honored(mask, point, to_canvas_point) for point in points):
            break
        if cancel_check:
            cancel_check()
        attempt_started = time.monotonic()
        # A point prompt initially creates a conditioning frame. Propagating
        # that one frame marks it tracked, so subsequent clicks enter SAM3's
        # refinement path and can use the previous predicted mask.
        stream = {"type": "propagate_in_video", "session_id": request["session_id"],
                  "propagation_direction": "forward", "start_frame_index": request["frame_index"],
                  "max_frame_num_to_track": 0}
        for _frame in predictor.handle_stream_request(stream):
            if cancel_check:
                cancel_check()
        response = predictor.handle_request(request)
        sam3_reconcile_tracker_output_indices(predictor, request["session_id"])
        mask = extract_mask(response.get("outputs"))
        record(mask)
        refined = True
    if refined and all(sam3_anchor_is_honored(mask, point, to_canvas_point) for point in points):
        mask = sam3_clean_refinement_speckles(mask, points, to_canvas_point)
    return mask


def sam3_clean_refinement_speckles(mask, points, to_canvas_point):
    """Remove only tiny isolated pixels/holes if all reviewed clicks stay valid."""
    import cv2
    import numpy as np
    if mask.ndim != 3:
        return mask
    selected = ((mask[:,:,2] > 0) & (mask[:,:,2] > mask[:,:,0])).astype(np.uint8)
    cleaned = selected.copy()
    for foreground in (True, False):
        binary = cleaned if foreground else 1-cleaned
        count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
        h,w = cleaned.shape
        small = stats[:,cv2.CC_STAT_AREA] <= 8
        small[0] = False
        if not foreground:
            # Never fill the exterior background, even for very small canvases.
            small &= ((stats[:,cv2.CC_STAT_LEFT] > 0) & (stats[:,cv2.CC_STAT_TOP] > 0) &
                      (stats[:,cv2.CC_STAT_LEFT]+stats[:,cv2.CC_STAT_WIDTH] < w) &
                      (stats[:,cv2.CC_STAT_TOP]+stats[:,cv2.CC_STAT_HEIGHT] < h))
        if count > 1:
            cleaned[small[labels]] = 0 if foreground else 1
    result = np.zeros_like(mask)
    result[cleaned != 0] = (0,0,255)
    return result if all(sam3_anchor_is_honored(result,p,to_canvas_point) for p in points) else mask


def sam3_reconcile_tracker_output_indices(predictor, session_id: str) -> None:
    """Remove SAM3.1's stale consolidated indices after interactive refinement.

    The installed wrapper can leave a frame in its non-conditioning index set
    after moving its output to conditioning storage. Its next propagation then
    indexes a missing entry and raises KeyError. Retain only real saved outputs;
    the tracker can recompute other frames during propagation.
    """
    get_session = getattr(predictor, "_get_session", None)
    if get_session is None:
        return
    session = get_session(session_id)
    state = session.get("state", {})
    for tracker_state in state.get("tracker_inference_states", []):
        sam3_reconcile_tracker_state(tracker_state)


def sam3_reconcile_tracker_state(tracker_state: dict[str, Any]) -> None:
    outputs = tracker_state.get("output_dict", {})
    indices = tracker_state.get("consolidated_frame_inds", {})
    for kind in ("cond_frame_outputs", "non_cond_frame_outputs"):
        if isinstance(indices.get(kind), set):
            indices[kind].intersection_update(outputs.get(kind, {}).keys())


def sam3_promote_refined_anchor_outputs(state: dict[str, Any]) -> None:
    """Ensure a new refinement replaces, rather than loses to, an older anchor."""
    outputs = state.get("output_dict", {})
    existing_cond = outputs.get("cond_frame_outputs", {})
    for temp in state.get("temp_output_dict_per_obj", {}).values():
        source = temp.get("non_cond_frame_outputs", {})
        target = temp.get("cond_frame_outputs", {})
        for frame in list(source):
            if frame in existing_cond:
                target[frame] = source.pop(frame)


def sam3_preview_collapse_issue(selected_mask: Any, threshold: float = 0.92) -> tuple[float,str | None]:
    """Fail closed when SAM3 returns a near-full-frame region instead of a person."""
    import numpy as np
    values=np.asarray(selected_mask,dtype=bool)
    coverage=float(values.mean()) if values.size else 0.0
    if coverage >= threshold:
        return coverage,(f"SAM3 selected {coverage:.0%} of the frame, so this is a collapsed whole-frame mask, not a usable person mask. "
            "Use Include points on the person to replace and Exclude points only on separate people or regions to keep; do not exclude parts of the selected person. "
            "Remove the conflicting correction points and preview again. Full tracking was not started.")
    return coverage,None


def validate_reference_scale_match_mask(scale_match: dict[str, Any], verified_mask_path: str, verified_mask_sha256: str) -> None:
    """Ensure reference-size matching used this job's exact reviewed driving mask."""
    if not scale_match.get("applied"):
        return
    expected=str(scale_match.get("sourceMaskSha256") or "")
    path=Path(verified_mask_path) if verified_mask_path else None
    if not path or not path.is_file() or not expected or not verified_mask_sha256:
        raise RuntimeError("The prepared reference was size-matched from a person mask that is no longer attached. Reopen Step 3, send the reviewed mask, then prepare and approve the reference again.")
    actual=file_hash(path)
    if not secrets.compare_digest(actual,expected) or not secrets.compare_digest(actual,verified_mask_sha256):
        raise RuntimeError("The person mask used to size-match the prepared reference differs from the mask submitted for this render. Rebuild the reference from the currently attached mask and approve it again.")


def sam3_bf16_prompt_payload(value: Any, torch_module):
    """Convert encoded Wan2GP prompt tensors to the predictor's native precision."""
    if torch_module.is_tensor(value):
        return value.to(dtype=torch_module.bfloat16) if value.is_floating_point() else value
    if isinstance(value, dict): return {key: sam3_bf16_prompt_payload(item, torch_module) for key, item in value.items()}
    if isinstance(value, list): return [sam3_bf16_prompt_payload(item, torch_module) for item in value]
    if isinstance(value, tuple): return tuple(sam3_bf16_prompt_payload(item, torch_module) for item in value)
    return value


def sam3_autocast_context(torch_module):
    return torch_module.autocast(device_type="cuda", dtype=torch_module.bfloat16) if torch_module.cuda.is_available() else nullcontext()


def sam3_nearest_anchor_direction(frame_index: int, anchor_frames: list[int]) -> str:
    """Choose the propagation seeded by the nearest correction; ties use the earlier anchor."""
    if not anchor_frames:
        raise ValueError("At least one correction anchor is required")
    earlier=[int(frame) for frame in anchor_frames if int(frame)<=frame_index]
    later=[int(frame) for frame in anchor_frames if int(frame)>=frame_index]
    if not earlier:
        return "backward"
    if not later:
        return "forward"
    previous=max(earlier); following=min(later)
    return "forward" if frame_index-previous <= following-frame_index else "backward"


def sam3_expected_propagation_frames(direction: str, start_index: int, frame_count: int,
                                     anchor_frames: list[int]) -> set[int]:
    """Frames a directional stream must yield; prompt anchors come from add_prompt outputs.

    SAM3's reverse iterator starts at ``start_index - 1`` (and has an empty
    range when the starting anchor is frame zero). Anchors are already captured
    directly from add_prompt and do not need a stream result.
    """
    if direction == "forward":
        candidates = set(range(start_index, frame_count))
    elif direction == "backward":
        candidates = set(range(0, start_index))
    else:
        raise ValueError(f"Unknown SAM3 propagation direction: {direction}")
    return candidates - {int(frame) for frame in anchor_frames}


def validate_exported_sam3_mask(path: Path, width: int, height: int, frame_count: int,
                                grouped_points: dict[int,list[dict[str,Any]]], to_canvas_point) -> None:
    """Verify the encoded lossless mask covers the clip and still honors every correction."""
    import numpy as np
    info=media_info(path)
    if (int(info["width"]),int(info["height"]))!=(width,height):
        raise RuntimeError(f"Exported SAM3 mask dimensions changed to {info['width']}×{info['height']}; rebuild the mask.")
    if int(info["frames"])!=frame_count:
        raise RuntimeError(f"Exported SAM3 mask has {info['frames']} frames; expected {frame_count}. Rebuild the mask.")
    frame_bytes=width*height*3
    for frame_index,points in sorted(grouped_points.items()):
        decoded=subprocess.run([str(FFMPEG),"-v","error","-i",str(path),"-vf",f"select=eq(n\\,{frame_index})",
            "-vsync","0","-frames:v","1","-f","rawvideo","-pix_fmt","rgb24","pipe:1"],capture_output=True,timeout=120)
        if decoded.returncode or len(decoded.stdout)!=frame_bytes:
            raise RuntimeError(f"Could not verify the exported mask at correction frame {frame_index+1}; rebuild the mask.")
        image=np.frombuffer(decoded.stdout,dtype=np.uint8).reshape(height,width,3)
        for point_number,point in enumerate(points,1):
            wanted=int(point.get("label",1))==1
            if not sam3_anchor_is_honored(image,point,to_canvas_point):
                raise RuntimeError("The saved mask does not honor a correction. " + sam3_anchor_failure(point,point_number,frame_index+1) + " Rebuild before sending it to Render.")


def make_sam3_colored_mask(project_id: str, control_path: Path, points: list[dict[str, Any]], target: Path, progress, *, publish_to_editor: bool = True,
                           source_start_frame: int = 0, source_end_frame: int | None = None,
                           source_frames: int | None = None, editor_points: list[dict[str, Any]] | None = None,
                           cancel_check=None) -> None:
    import numpy as np
    from PIL import Image
    import torch
    from preprocessing.sam3.preprocessor import _load_predictor, encode_sam3_keyword_prompts

    # Wan2GP's generic resampler can return 112 frames for a valid 113-frame
    # 23.976-fps clip. Decode the exact stream with ffmpeg so mask indices stay
    # aligned with the source/control and SCAIL frame count.
    info = media_info(control_path)
    w, h, n, fps = info["width"], info["height"], info["frames"], info["fps"]
    progress("preparing-video",0.08,f"Preparing {n} source frames at {w}×{h}")
    decoded = subprocess.run(
        [str(FFMPEG), "-v", "error", "-i", str(control_path), "-map", "0:v:0",
         "-vsync", "0", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        capture_output=True, timeout=3600)
    if decoded.returncode:
        raise RuntimeError(decoded.stderr.decode("utf-8", errors="replace")[-3000:])
    frame_bytes = w * h * 3
    decoded_count = len(decoded.stdout) // frame_bytes
    if len(decoded.stdout) % frame_bytes or decoded_count != n:
        raise RuntimeError(f"SAM3 input decode mismatch: ffprobe reports {n} frames, ffmpeg decoded {decoded_count}")
    if torch.cuda.is_available():
        free_gpu_bytes,total_gpu_bytes=torch.cuda.mem_get_info()
    else:
        free_gpu_bytes=total_gpu_bytes=0
    offload=sam3_tracker_offload_policy(n,free_gpu_bytes,total_gpu_bytes)
    compute_device=(f"CUDA · {torch.cuda.get_device_name(0)}" if torch.cuda.is_available() else "CPU · CUDA unavailable")
    storage_mode="video and tracker state stay on GPU" if not offload["offload_state_to_cpu"] else "video and tracker state offloaded to CPU to fit VRAM"
    progress("loading-model",0.11,f"Video frames ready · loading SAM3 compute on {compute_device}; {storage_mode} ({offload['mode']})")
    video = np.frombuffer(decoded.stdout, dtype=np.uint8).reshape(n, h, w, 3)
    with Image.open(frame_path(project_id,0)) as source_frame:
        source_w,source_h=source_frame.size
    def to_canvas_point(x: float,y: float) -> list[float]:
        return list(source_point_to_canvas(x,y,source_w,source_h,w,h))
    pil_frames = [Image.fromarray(video[i]) for i in range(n)]
    predictor = _load_predictor(include_text_encoder=False, postprocess_batch_size=1,
                                use_batched_grounding=True, trim_past_non_cond_mem_for_eval=True,
                                manual_model_loading=False)
    sam3_enable_native_refinement(predictor)
    # Wan2GP's SAM3 interactive wrapper defaults to use_prev_mem_frame=False.
    # That makes an Exclude-only prompt on a new correction frame behave like a
    # fresh target search: SAM3 may return the selected object ID with an empty
    # mask, even though the target was tracked on the preceding frames. Enable
    # the wrapper's native previous-memory refinement for this single-object
    # workflow so corrections refine the established target identity.
    if hasattr(predictor, "use_prev_mem_frame"):
        predictor.use_prev_mem_frame = True
    progress("starting-session",0.14,f"SAM3 loaded · opening a tracking session for {n} frames")
    palette = np.array([[0, 0, 255]], dtype=np.uint8)
    # The click workflow assigns the user's selected instance id explicitly.
    # The generic palette helper otherwise assigns blue to whichever returned
    # instance has the largest area, which can silently switch people.
    target_object_id = 1
    color_map: dict[int, Any] = {target_object_id: tuple(int(v) for v in palette[0])}

    def selected_mask(outputs):
        return sam3_selected_object_mask(outputs,target_object_id,h,w,palette,color_map)
    grouped: dict[int,list[dict[str, Any]]] = {}
    for item in points:
        i = int(item.get("frame",0))
        if i < 0 or i >= n:
            raise ValueError(f"Correction frame {i+1} is outside the selected clip (1–{n}). Reopen Clip and rebuild the mask.")
        grouped.setdefault(i, []).append(item)
    if not any(any(int(x.get("label",1)) == 1 for x in group) for group in grouped.values()):
        raise ValueError("Add at least one Include point on the person before tracking")
    anchor_frames=sorted(grouped)
    first_include=min(i for i,group in grouped.items() if any(int(p.get("label",1))==1 for p in group))
    if any(i < first_include for i in anchor_frames):
        raise ValueError(f"An Exclude correction appears before the first Include point (frame {first_include+1}). Add an Include point at or before every correction, then rebuild the mask.")
    anchor_masks: dict[int,Any]={}
    directional_masks: dict[str,dict[int,Any]]={"forward":{},"backward":{}}
    try:
        # Use the native interactive lifecycle: propagate the established
        # target up to each correction frame, then refine that same object with
        # the new points. Applying all anchors before propagation leaves no
        # previous-frame memory for Exclude-only anchors to refine.
        preencoded_prompt=sam3_bf16_prompt_payload(
            encode_sam3_keyword_prompts(["<text placeholder>"],keep_text_encoder_loaded=True)["<text placeholder>"],torch)
        sid=predictor.handle_request({"type":"start_session","resource_path":pil_frames,
            **offload,"cache_frame_outputs":False})["session_id"]
        try:
            def prompt_anchor(anchor: int) -> None:
                if cancel_check: cancel_check()
                group=grouped[anchor]
                coords=[to_canvas_point(float(p.get("x",.5)),float(p.get("y",.5))) for p in group]
                labels=[int(p.get("label",1)) for p in group]
                point_tensor,label_tensor=sam3_native_point_payload(coords,labels,torch)
                with sam3_autocast_context(torch):
                    request={"type":"add_prompt","session_id":sid,
                        "frame_index":anchor,"points":point_tensor,"point_labels":label_tensor,
                        "rel_coordinates":True,"clear_old_points":True,"obj_id":target_object_id,
                        "preencoded_text_outputs":preencoded_prompt}
                    anchor_mask=sam3_prompt_with_refinement(predictor,request,group,to_canvas_point,selected_mask,cancel_check=cancel_check)
                has_include=any(int(p.get("label",1))==1 for p in group)
                if not has_include:
                    base_mask=directional_masks["forward"].get(anchor)
                    def mask_satisfies_excludes(candidate) -> bool:
                        if candidate is None or not np.any(candidate[:,:,2] > candidate[:,:,0]): return False
                        for point in group:
                            if not sam3_anchor_is_honored(candidate,point,to_canvas_point): return False
                        return True
                    # A negative correction can make SAM3 report an empty
                    # target even when its already-tracked same-frame mask
                    # keeps the excluded point outside the target. Preserve
                    # that exact prediction only when it satisfies every
                    # Exclude click; never erase a dot or union other masks.
                    if not np.any(anchor_mask[:,:,2] > anchor_mask[:,:,0]) or not mask_satisfies_excludes(anchor_mask):
                        if mask_satisfies_excludes(base_mask): anchor_mask=base_mask
                        elif not np.any(anchor_mask[:,:,2] > anchor_mask[:,:,0]):
                            violated = next((p for p in group
                                             if int(p.get("label",1)) == 0 and (base_mask is None or not sam3_anchor_is_honored(base_mask,p,to_canvas_point))), None)
                            if violated is not None:
                                point_number = next(i for i,p in enumerate(group,1) if p is violated)
                                source_frame = source_start_frame + anchor + 1
                                raise RuntimeError("SAM3 did not honor a correction. " + sam3_anchor_failure(violated,point_number,source_frame))
                            raise RuntimeError(f"SAM3 returned no usable selected-person mask at source frame {source_start_frame+anchor+1}. Keep the Exclude corrections on the areas to leave unchanged, then retry the mask preview.")
                anchor_masks[anchor]=anchor_mask
                # Fail before clip traversal when SAM3's point result itself
                # contradicts a correction. Keep the error tied to its source frame.
                for point_number,point in enumerate(group,1):
                    if not sam3_anchor_is_honored(anchor_mask,point,to_canvas_point):
                        source_frame=source_start_frame+anchor+1
                        raise RuntimeError("SAM3 did not honor a correction. " + sam3_anchor_failure(point,point_number,source_frame))
            def propagate_segment(direction: str,start_index: int,end_index: int,progress_start: float) -> None:
                span=abs(end_index-start_index)
                if span==0: return
                if direction=="forward": expected=set(range(start_index+1,end_index+1))
                else: expected=set(range(end_index,start_index))
                seen:set[int]=set()
                if cancel_check: cancel_check()
                progress(f"tracking-{direction}",progress_start,
                    f"Tracking {direction} · frames {min(start_index,end_index)+1}–{max(start_index,end_index)+1}")
                stream={"type":"propagate_in_video","session_id":sid,
                    "propagation_direction":direction,"start_frame_index":start_index,
                    "max_frame_num_to_track":span}
                with sam3_autocast_context(torch):
                    for response in predictor.handle_stream_request(stream):
                        if cancel_check: cancel_check()
                        idx=int(response.get("frame_index",response.get("frame_idx",-1)))
                        if 0<=idx<n:
                            directional_masks[direction][idx]=selected_mask(response.get("outputs"))
                            if idx in expected: seen.add(idx)
                            if idx % 12==0 and idx in expected:
                                progress(f"tracking-{direction}",progress_start+.35*len(seen)/max(len(expected),1),
                                    f"Tracking {direction} · frame {idx+1} of {n}")
                missing=sorted(expected-seen)
                if missing:
                    raise RuntimeError(f"SAM3 {direction} propagation missed {len(missing)} frames (first: {missing[0]+1}). Retry mask tracking.")

            prompt_anchor(first_include)
            # Cover frames before the first Include point once in reverse.
            if first_include>0: propagate_segment("backward",first_include,0,.16)
            cursor=first_include
            for anchor in (i for i in anchor_frames if i>first_include):
                # Propagate through the correction frame first. SAM3 only uses
                # previous-frame memory when that frame is already marked as
                # tracked; stopping at anchor-1 makes the next prompt an
                # init-conditioning frame even if the wrapper flag is true.
                propagate_segment("forward",cursor,anchor,.18+.58*cursor/max(n,1))
                prompt_anchor(anchor)
                cursor=anchor
            propagate_segment("forward",cursor,n-1,.2+.58*cursor/max(n,1))
        finally:
            predictor.handle_request({"type":"close_session","session_id":sid,"run_gc_collect":True})
        masks=np.zeros((n,h,w,3),dtype=np.uint8)
        for idx in range(n):
            if idx in anchor_masks:
                masks[idx]=anchor_masks[idx]
            else:
                direction="forward" if idx>=first_include else "backward"
                chosen=directional_masks[direction].get(idx)
                if chosen is None:
                    raise RuntimeError(f"SAM3 produced no directional mask for frame {idx+1}; retry mask tracking.")
                masks[idx]=chosen
        for anchor in anchor_frames:
            for point_number,point in enumerate(grouped[anchor],1):
                should_select=int(point.get("label",1))==1
                if not sam3_anchor_is_honored(masks[anchor],point,to_canvas_point):
                    source_frame=source_start_frame+anchor+1
                    raise RuntimeError(sam3_anchor_export_failure(point,point_number,source_frame))
    finally:
        predictor.shutdown()
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(FFMPEG),"-y","-f","rawvideo","-pix_fmt","rgb24","-s",f"{w}x{h}","-r",str(fps),"-i","pipe:0","-an","-c:v","ffv1","-level","3",str(target)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for index, image in enumerate(masks):
            if cancel_check: cancel_check()
            proc.stdin.write(image.tobytes())
            if index % 16 == 0: progress("mask-export", 0.75+0.2*index/max(n,1), f"Saving person mask {index+1} of {n}")
        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8",errors="replace") if proc.stderr else ""
        if proc.wait() != 0: raise RuntimeError(stderr[-3000:])
        validate_exported_sam3_mask(target,w,h,n,grouped,to_canvas_point)
    except BaseException:
        if proc.poll() is None:
            try:
                if proc.stdin and not proc.stdin.closed: proc.stdin.close()
            except OSError: pass
            proc.terminate()
            try: proc.wait(timeout=10)
            except subprocess.TimeoutExpired: proc.kill();proc.wait()
        target.unlink(missing_ok=True)
        raise
    if publish_to_editor:
        project=get_project(project_id)
        track_end=source_start_frame+n-1 if source_end_frame is None else source_end_frame
        mask_meta={"mediaRevision":media_revision(project),"videoRevision":video_revision(project),"points":editor_points if editor_points is not None else points,
                   "frames":n,"sourceFrames":source_frames if source_frames is not None else int(project.get("frames") or n),
                   "startFrame":source_start_frame,"endFrame":track_end,
                   "width":w,"height":h,"maskBytes":target.stat().st_size,"maskSha256":file_hash(target)}
        target.with_suffix(".json").write_text(json.dumps(mask_meta,indent=2),encoding="utf-8")
        clear_mask_previews(project_id)
        with db() as conn: conn.execute("UPDATE projects SET mask_path=?,stage='mask_ready',progress=1,message='Tracked person mask is ready' WHERE id=?",(str(target),project_id))


def run_tracking(job_id: str,project_id: str,args: dict[str,Any] | None = None) -> None:
    args=args or {}
    p=get_project(project_id)
    video=Path(args.get("_videoPath") or p.get("video_path") or "")
    if not video.is_file(): raise RuntimeError("Upload a driving video first")
    if args.get("_videoSha256") and not secrets.compare_digest(file_hash(video),str(args["_videoSha256"])):
        raise RuntimeError("The video changed after mask tracking was queued. Recheck the clip and build its mask again.")
    if args.get("_videoRevision") and not secrets.compare_digest(str(args["_videoRevision"]),str(p.get("video_revision") or "")):
        raise RuntimeError("The video changed after mask tracking was queued. Recheck the clip and build its mask again.")
    source_info=media_info(video);total_frames=source_info["frames"]
    start=int(args.get("startFrame",0));end=int(args.get("endFrame",total_frames-1))
    if start<0 or end<start or end>=total_frames: raise RuntimeError("The selected mask range is outside the uploaded video. Reopen Clip and select a valid range.")
    source_points=args.get("_maskPointsSnapshot",p.get("mask_points") or [])
    if source_points!=p.get("mask_points"):
        raise RuntimeError("The person selection changed while mask tracking was queued. Save the current points and build the mask again.")
    try: local_points=tracking_points_for_range(source_points,total_frames,start,end)
    except ValueError as exc: raise RuntimeError(str(exc)) from exc
    if not any(int(point.get("label",1))==1 for point in local_points):
        raise RuntimeError("Add an Include point inside the selected clip before building its mask.")
    selected_frames=end-start+1
    selection_hash=hashlib.sha256(_canonical_settings(source_points).encode()).hexdigest()[:10]
    control=derived_dir(project_id)/"control"/f"track-control-832x480-f{start}-{end}.mp4"
    target=derived_dir(project_id)/"masks"/f"scail-person-f{start}-{end}-{selection_hash}.mkv"
    reporter=ProgressHeartbeat(job_id)
    reporter.update("preparing",.03,f"Preparing selected clip · {selected_frames} of {total_frames} source frames · {len(local_points)} correction points")
    reporter.start()
    try:
        control.parent.mkdir(parents=True,exist_ok=True)
        if not control.is_file() or media_info(control)["frames"]!=selected_frames:
            reporter.update("preparing-control",.05,f"Extracting only frames {start+1}–{end+1} for SAM3")
            prepare_control_video(video,control,832,480,start,end)
        args["_trackControlPath"]=str(control)
        args["_trackFrameCount"]=selected_frames
        reporter.update("loading-backend",.07,f"Preparing the installed SAM3 predictor for {selected_frames} selected frames")
        # SAM3 is loaded directly from Wan2GP's installed preprocessor below.
        # Booting WanGPSession here imports the full WebUI/runtime and adds a
        # cold-start delay without being needed to acquire Wan2GP's shared GPU
        # lock. The lock import itself establishes the shared runtime lock.
        reporter.update("waiting-for-gpu",.07,"Waiting for the shared Wan2GP GPU lock")
        with wan_generation_lock(args.get("_clientOrigin"),job_id,"SAM3 full-mask tracking"):
            reporter.update("loading-model",.08,f"GPU available · loading SAM3 for {selected_frames} selected frames")
            make_sam3_colored_mask(project_id,control,local_points,target,
                lambda stage,frac,msg:reporter.update(stage,min(.98,float(frac)),msg),
                publish_to_editor=False,source_start_frame=start,source_end_frame=end,
                source_frames=total_frames,editor_points=source_points,
                cancel_check=lambda:check_job_cancelled(job_id))
        latest=get_project(project_id)
        if latest.get("video_revision")!=p.get("video_revision") or latest.get("mask_points")!=source_points:
            target.unlink(missing_ok=True)
            raise RuntimeError("The video or person selection changed while SAM3 was tracking. Review the current clip and build its mask again.")
        anchor_labels:dict[int,list[int]]={}
        for point in source_points: anchor_labels.setdefault(int(point.get("frame",0)),[]).append(int(point.get("label",1)))
        point_revision=mask_points_revision(source_points)
        mask_meta={"mediaRevision":latest["media_revision"],"videoRevision":latest["video_revision"],"points":source_points,
                   "pointRevision":point_revision,"producerJobId":job_id,
                   "frames":selected_frames,"sourceFrames":total_frames,"startFrame":start,"endFrame":end,
                   "correctionAnchors":[{"sourceFrame":frame,"trimFrame":frame-start,"labels":labels}
                        for frame,labels in sorted(anchor_labels.items())],
                   "width":832,"height":480,"maskBytes":target.stat().st_size,"maskSha256":file_hash(target)}
        target.with_suffix(".json").write_text(json.dumps(mask_meta,indent=2),encoding="utf-8")
        with db() as conn:
            conn.execute("UPDATE projects SET mask_path=?,stage='mask_ready',progress=1,message=?,error='' WHERE id=?",
                         (str(target),f"Tracked selected frames {start+1}–{end+1} of {total_frames}",project_id))
        clear_mask_previews(project_id)
    finally:
        reporter.close()


def run_mask_preview(job_id: str, project_id: str, frame_index: int, args: dict[str,Any] | None = None) -> dict[str,Any]:
    """Create a single-frame SAM3 overlay so point prompts can be checked before propagation."""
    # The preview uses the same installed SAM3 predictor and shared GPU lock,
    # not Wan2GP's full generation WebUI runtime.
    if str(WANGP) not in sys.path:
        sys.path.insert(0,str(WANGP))
    import numpy as np
    from PIL import Image
    from preprocessing.sam3.preprocessor import _load_predictor, encode_sam3_keyword_prompts

    args=args or {}
    p = get_project(project_id)
    if not p.get("video_path"):
        raise RuntimeError("Upload a driving video first")
    snapshot=args.get("_maskPointsSnapshot",p.get("mask_points") or [])
    if args.get("_videoRevision") and not secrets.compare_digest(str(args["_videoRevision"]),str(p.get("video_revision") or "")):
        raise RuntimeError("The video changed while this frame preview was queued. Reopen the clip and preview it again.")
    if args.get("_pointRevision") and not secrets.compare_digest(str(args["_pointRevision"]),mask_points_revision(snapshot)):
        raise RuntimeError("The correction snapshot changed while this preview was queued. Save the current points and preview again.")
    if snapshot!=p.get("mask_points"):
        raise RuntimeError("The person selection changed while this preview was queued. Save the points and preview again.")
    points = [x for x in snapshot if int(x.get("frame", -1)) == frame_index]
    if not any(int(x.get("label", 1)) == 1 for x in points):
        raise RuntimeError("Add an Include point on this frame before previewing its mask")

    source_frames=int(p.get("frames") or 0)
    if frame_index < 0 or frame_index >= source_frames:
        raise RuntimeError(f"Frame {frame_index} is outside the source video")
    decode_started=time.monotonic()
    event(job_id,"mask_preview",.04,f"Decoding only source frame {frame_index+1} for mask preview")
    rgb,w,h=decode_mask_preview_frame(Path(p["video_path"]),frame_index,832,480)
    event(job_id,"mask_preview",.08,f"Frame decoded in {time.monotonic()-decode_started:.1f}s · loading SAM3")
    with Image.open(frame_path(project_id, frame_index)) as source:
        source_w, source_h = source.size
    def to_canvas_point(x: float, y: float) -> tuple[float,float]:
        return source_point_to_canvas(x,y,source_w,source_h,w,h)
    coords = [to_canvas_point(float(x.get("x", .5)), float(x.get("y", .5))) for x in points]
    labels = [int(x.get("label", 1)) for x in points]
    event(job_id, "mask_preview", .1, "Loading SAM3 for the selected frame")
    with wan_generation_lock((args or {}).get("_clientOrigin"),job_id,"SAM3 frame preview"):
        import torch
        free_gpu_bytes,total_gpu_bytes=torch.cuda.mem_get_info() if torch.cuda.is_available() else (0,0)
        offload=sam3_tracker_offload_policy(1,free_gpu_bytes,total_gpu_bytes)
        gpu_name=torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU · CUDA unavailable"
        compute_path="CUDA inference" if torch.cuda.is_available() else "CPU inference"
        storage_path="frame and state on GPU" if not offload["offload_state_to_cpu"] else "frame and state offloaded to CPU"
        event(job_id,"mask_preview",.12,
              f"Loading SAM3 · {compute_path} on {gpu_name}; {storage_path} · {free_gpu_bytes/1024**3:.1f}/{total_gpu_bytes/1024**3:.1f} GiB free")
        predictor = _load_predictor(include_text_encoder=False, postprocess_batch_size=1,
                                    use_batched_grounding=True, trim_past_non_cond_mem_for_eval=True,
                                    manual_model_loading=False)
        sam3_enable_native_refinement(predictor)
        preencoded_prompt=sam3_bf16_prompt_payload(
            encode_sam3_keyword_prompts(["<text placeholder>"],keep_text_encoder_loaded=True)["<text placeholder>"],torch)
        point_tensor,label_tensor=sam3_native_point_payload(coords,labels,torch)
        sid = predictor.handle_request({"type": "start_session", "resource_path": [Image.fromarray(rgb)],
                                        **offload,
                                        "cache_frame_outputs": False})["session_id"]
        try:
            with sam3_autocast_context(torch):
                request={"type": "add_prompt", "session_id": sid, "frame_index": 0,
                    "points": point_tensor, "point_labels": label_tensor, "rel_coordinates": True,
                    "clear_old_points": True, "obj_id": 1,"preencoded_text_outputs":preencoded_prompt}
                def extract_preview(outputs):
                    return sam3_selected_object_mask(outputs,1,h,w,np.array([[0,0,255]],dtype=np.uint8),{1:(0,0,255)})
                refinement_diagnostics=[]
                colored=sam3_prompt_with_refinement(predictor,request,points,to_canvas_point,extract_preview,diagnostics=refinement_diagnostics)
        finally:
            try:
                predictor.handle_request({"type": "close_session", "session_id": sid, "run_gc_collect": True})
            finally:
                predictor.shutdown()

    # A preview is a correction gate, not just a thumbnail. Validate these
    # exact saved clicks using the same polarity/raster test as full tracking.
    anchor_issues=[sam3_anchor_failure(point,index,frame_index+1)
                   for index,point in enumerate(points,1)
                   if not sam3_anchor_is_honored(colored,point,to_canvas_point)]
    canvas_ratio = w / max(h, 1)
    source_ratio = source_w / max(source_h, 1)
    if canvas_ratio > source_ratio:
        content_w = max(1, min(w, round(h * source_ratio)))
        left = (w - content_w) // 2
        colored = colored[:, left:left + content_w]
    elif canvas_ratio < source_ratio:
        content_h = max(1, min(h, round(w / source_ratio)))
        top = (h - content_h) // 2
        colored = colored[top:top + content_h, :]
    blue = (colored[:, :, 2] > 100) & (colored[:, :, 2] > colored[:, :, 0] * 1.25) & (colored[:, :, 2] > colored[:, :, 1] * 1.25)
    mask_coverage,collapse_issue=sam3_preview_collapse_issue(blue)
    overlay = np.zeros((blue.shape[0], blue.shape[1], 4), dtype=np.uint8)
    overlay[:, :, :3] = (24, 144, 255)
    overlay[:, :, 3] = blue.astype(np.uint8) * 175
    snapshot_media_revision=str(args.get("_sourceMediaRevision") or p["media_revision"])
    snapshot_video_revision=str(args.get("_videoRevision") or p["video_revision"])
    snapshot_point_revision=str(args.get("_pointRevision") or mask_points_revision(snapshot))
    target = mask_preview_cache_path(project_id,frame_index,job_id,snapshot_media_revision,
                                     snapshot_video_revision,snapshot_point_revision)
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(overlay, "RGBA").save(target)
    if collapse_issue:
        review_message="Preview needs correction. "+collapse_issue
        if anchor_issues: review_message+=" First failed point: "+anchor_issues[0]
    elif anchor_issues: review_message="Preview needs correction. " + anchor_issues[0] + " Full tracking was not started."
    else: review_message="Preview honors all Include/Exclude points on this frame. You can build the full mask."
    preview_meta={"artifactId":file_hash(target),"producerJobId":job_id,"mediaRevision":snapshot_media_revision,
                  "videoRevision":snapshot_video_revision,"pointRevision":snapshot_point_revision,"frame":frame_index,
                  "startFrame":frame_index,"endFrame":frame_index,"kind":"single_frame_preview",
                  "maskCoverage":mask_coverage,"refinementAttempts":refinement_diagnostics,
                  "reviewState":"needs_correction" if anchor_issues else "ready","anchorIssues":anchor_issues,
                  "reviewMessage":review_message}
    if collapse_issue: preview_meta["reviewState"]="needs_correction"
    target.with_suffix(".json").write_text(json.dumps(preview_meta,indent=2),encoding="utf-8")
    event(job_id, "mask_preview", 1.0, review_message)
    return {"reviewState":preview_meta["reviewState"],"message":review_message,"artifactPath":str(target)}


class ProjectCreate(BaseModel):
    name: str = "Untitled SCAIL project"


class ClipCatalogCreate(BaseModel):
    projectId: str
    name: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=20)
    mediaRevision: str
    videoRevision: str
    maskSha256: str
    attachmentSha256: str
    startFrame: int = Field(ge=0)
    endFrame: int = Field(ge=0)


class ClipCatalogUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    favorite: bool | None = None
    tags: list[str] | None = Field(default=None, max_length=20)


class ClipCatalogUse(BaseModel):
    referenceProjectId: str | None = None
    name: str | None = Field(default=None, max_length=120)


class MaskPoint(BaseModel):
    frame: int = Field(ge=0)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    label: int = Field(default=1, ge=0, le=1)  # 1 include, 0 exclude


class PrepareRequest(BaseModel):
    frame: int = 0
    rotationDegrees: Literal[0, 90, 180, 270] = 0
    # Let the installed Qwen bridge own the prompt default; a generic Pydantic
    # default here used to override its stronger, role-specific edit prompt.
    prompt: str | None = None
    resolution: int = 640
    seed: int = 42017


class ApproveGuideRequest(BaseModel):
    choice: Literal["guide","original"]
    mediaRevision: str
    referenceSha256: str
    guideSha256: str = ""
    guideJobId: str = ""


class PrepareReferenceRequest(BaseModel):
    route: Literal["original","guide"]
    mediaRevision: str
    sourceSha256: str
    fitMode: Literal["preserve","cover"] = "preserve"
    width: int = Field(default=832, ge=640, le=1280)
    height: int = Field(default=480, ge=384, le=768)
    seed: int | None = None
    corrections: list[MaskPoint] = Field(default_factory=list, max_length=64)


class ApprovePreparedReferenceRequest(BaseModel):
    artifactId: str
    imageSha256: str
    maskSha256: str
    sourceRevision: str


class CreationChecklist(BaseModel):
    mediaRevision: str
    maskSha256: str
    maskAttachmentSha256: str = ""
    referenceSha256: str
    clipChoice: Literal["full","trim"]
    partialTrimConfirmed: bool = False
    referenceChoice: Literal["original","guide"]
    faceChoice: Literal["none","later","auto"]
    finishChoice: Literal["none","upscale"]


def validate_creation_checklist(payload, project: dict[str,Any], start: int, end: int, source_frames: int) -> None:
    checklist=payload.creationChecklist
    if checklist is None:
        if payload.requireChecklist: raise HTTPException(409,"Complete each setup check, including None for optional steps, before rendering.")
        return
    if not project.get("mask_ready") or checklist.maskSha256!=file_hash(Path(project["mask_path"])):
        raise HTTPException(409,"The reviewed person mask changed. Review and confirm the current mask.")
    if not mask_range_matches_selection(int(project.get("mask_start_frame",0)),int(project.get("mask_end_frame",source_frames-1)),
                                       source_frames,start,end):
        raise HTTPException(409,"The reviewed mask covers a different clip range. Rebuild and send the mask for the selected trim.")
    attachment={"videoRevision":video_revision(project),"maskSha256":checklist.maskSha256,"startFrame":start,"endFrame":end}
    expected_attachment=hashlib.sha256(json.dumps(attachment,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    if not secrets.compare_digest(checklist.maskAttachmentSha256,expected_attachment):
        raise HTTPException(409,"Send the reviewed mask to this clip again before rendering.")
    if checklist.mediaRevision!=project["media_revision"]:
        raise HTTPException(409,"The media changed. Complete the setup checks for this video.")
    prepared=project.get("prepared_reference")
    if (not prepared or not prepared.get("approved") or prepared.get("route")!=payload.referenceChoice
            or checklist.referenceChoice!=payload.referenceChoice
            or checklist.referenceSha256!=prepared.get("image_sha256")):
        raise HTTPException(409,"Prepare and approve the exact appearance image and mask in Step 4 before rendering.")
    if checklist.clipChoice=="full" and (start!=0 or end!=source_frames-1):
        raise HTTPException(409,"The full-clip choice does not match the selected trim. Review the clip choice.")
    if checklist.clipChoice=="trim" and not checklist.partialTrimConfirmed:
        raise HTTPException(409,"Confirm that you want to render only the selected partial clip, or choose Full clip.")
    if payload.autoUpscale!=(checklist.finishChoice=="upscale"):
        raise HTTPException(409,"Confirm whether to use 2x upscaling or None.")
    if checklist.faceChoice=="auto" and not (payload.faceModel or payload.sourceFace):
        raise HTTPException(409,"Choose a saved FaceForge identity or the reference photo in Step 5.")
    if checklist.faceChoice!="auto" and (payload.faceModel or payload.sourceFace):
        raise HTTPException(409,"FaceForge selection does not match the Step 5 choice. Review finishing options.")


class RenderRequest(BaseModel):
    referenceChoice: str = Field(pattern="^(guide|original)$")
    exportMode: Literal["generated"] = "generated"
    preset: str = "fast_480p"
    steps: int | None = None
    seed: int = 42017
    prompt: str = "A person matching the visible appearance, hairstyle, and clothing in the approved reference is present at the selected subject's location in the original scene, performing the source video's actions and interacting with the same nearby objects. The original camera, lighting, background, and scene remain consistent. Natural anatomy and movement, realistic skin texture, realistic, photoreal."
    referenceFit: Literal["preserve","cover"] = "preserve"
    cache: str = "off"
    lora: str = "none"
    loraOverride: bool = False
    loraStrength: float = Field(default=1.0, ge=0, le=2)
    cfg: float | None = Field(default=None, ge=0, le=20)
    shift: float | None = Field(default=None, ge=0, le=20)
    resolution: str = Field(default="832x480", pattern="^(832x480|640x384)$")
    faceModel: str | None = None
    sourceFace: bool = False
    faceTargetMode: Literal["selected_actor", "all_female"] = "selected_actor"
    standbyOnly: bool = False
    orchestratedFinishing: bool = False
    requireTrackedMask: bool = False
    autoUpscale: bool = False
    requireChecklist: bool = False
    creationChecklist: CreationChecklist | None = None
    startFrame: int = Field(default=0, ge=0)
    endFrame: int | None = Field(default=None, ge=0)


class UploadInit(BaseModel):
    role: str = Field(pattern="^(reference|video)$")
    filename: str
    size: int = Field(gt=0, le=2*1024**3)
    sha256: str = Field(pattern="^[a-fA-F0-9]{64}$")


def put_job(project_id: str, kind: str, settings: dict[str, Any], idempotency_key: str | None = None) -> str:
    jid = uuid.uuid4().hex
    if _queue_loop is None or not _queue_loop.is_running():
        raise HTTPException(503,"The PC job queue is not ready. Wait a moment and retry; no job was submitted.")
    stored_settings=dict(settings)
    if stored_settings.get("_clientOrigin") not in {"android", "hermes"}:
        stored_settings["_clientOrigin"]=_request_client_origin.get()
    stored_settings["_pipelineRevision"]="20261027-media-revision-v3"
    stored_settings["_mediaRevision"]=derived_dir(project_id).name
    with db() as conn:
        # Serialize duplicate taps from concurrent phone requests before checking
        # the active queue. Exact active work is adopted instead of enqueued twice.
        conn.execute("BEGIN IMMEDIATE")
        if kind in {"track", "mask_preview"} and stored_settings.get("_videoRevision"):
            current = conn.execute("SELECT video_path,mask_points FROM projects WHERE id=?", (project_id,)).fetchone()
            if (not current or video_revision(dict(current)) != stored_settings["_videoRevision"] or
                    json.loads(current["mask_points"] or "[]") != stored_settings.get("_maskPointsSnapshot")):
                raise HTTPException(409,"The video or selection changed while submitting this mask job. Return to the current video and check its points again.")
        if stored_settings.get("_clientOrigin")=="unknown":
            parent_id=stored_settings.get("_renderJobId") or stored_settings.get("_parentJobId")
            if parent_id:
                parent=conn.execute("SELECT settings FROM jobs WHERE id=?",(str(parent_id),)).fetchone()
                if parent:
                    try: parent_settings=json.loads(parent["settings"] or "{}")
                    except (TypeError,ValueError,json.JSONDecodeError): parent_settings={}
                    inherited=parent_settings.get("_clientOrigin")
                    if inherited in {"android","hermes"}: stored_settings["_clientOrigin"]=inherited
        if idempotency_key:
            alias=conn.execute("SELECT job_id,project_id,kind,request_hash FROM job_request_keys WHERE key=?",(idempotency_key,)).fetchone()
            if alias:
                incoming=settings.get("_clientRequestHash")
                if alias["project_id"] != project_id or alias["kind"] != kind or (alias["request_hash"] or incoming) and alias["request_hash"] != incoming:
                    raise HTTPException(409,"This submission key was already used with different render settings or work. Start a new submission.")
                return str(alias["job_id"])
            row = conn.execute("SELECT id,settings FROM jobs WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if row:
                try: prior=json.loads(row["settings"] or "{}")
                except (TypeError,ValueError,json.JSONDecodeError): prior={}
                prior_hash=prior.get("_clientRequestHash")
                new_hash=settings.get("_clientRequestHash")
                if new_hash and not prior_hash:
                    raise HTTPException(409,"This submission key belongs to an older job without a saved request fingerprint. Review that job and submit again with a fresh intent.")
                if prior_hash and new_hash and not secrets.compare_digest(str(prior_hash),str(new_hash)):
                    raise HTTPException(409,"This submission key was already used with different render settings. Review the job and start a new submission.")
                return str(row["id"])
        if "_inputRevision" not in stored_settings:
            project=conn.execute("SELECT reference_path,video_path,control_path,guide_path,mask_path,mask_points FROM projects WHERE id=?",(project_id,)).fetchone()
            revision=[]
            for field in ("reference_path","video_path","control_path","guide_path"):
                value=project[field] if project else None
                if value:
                    path=Path(value)
                    try:
                        stat=path.stat(); revision.append((field,str(path.resolve()),stat.st_size,stat.st_mtime_ns))
                    except OSError:
                        revision.append((field,str(path),"missing"))
            stored_settings["_inputRevision"]=hashlib.sha256(json.dumps(revision,separators=(",",":"),ensure_ascii=False).encode("utf-8")).hexdigest()
        project=conn.execute("SELECT reference_path,video_path,control_path,guide_path,mask_path,mask_points FROM projects WHERE id=?",(project_id,)).fetchone()
        if project:
            project_snapshot=dict(project)
            stored_settings.setdefault("_sourceMediaRevision",media_revision(project_snapshot))
            stored_settings.setdefault("_referencePath",project_snapshot.get("reference_path"))
            stored_settings.setdefault("_videoPath",project_snapshot.get("video_path"))
            stored_settings.setdefault("_guidePath",project_snapshot.get("guide_path"))
            stored_settings.setdefault("_maskPath",project_snapshot.get("mask_path"))
            stored_settings.setdefault("_maskPointsSnapshot",json.loads(project_snapshot.get("mask_points") or "[]"))
            stored_settings.setdefault("_derivedDir",str(derived_dir(project_id)))
        canonical=_canonical_settings(stored_settings)
        active=conn.execute("SELECT id,settings FROM jobs WHERE project_id=? AND kind=? AND status IN ('queued','running') ORDER BY created DESC",(project_id,kind)).fetchall()
        for candidate in active:
            try: prior_settings=json.loads(candidate["settings"] or "{}")
            except (TypeError,ValueError,json.JSONDecodeError): prior_settings={}
            if kind=="face_scan":
                if (prior_settings.get("_sourceArtifactId")==stored_settings.get("_sourceArtifactId")
                        and prior_settings.get("_sourceSha256")==stored_settings.get("_sourceSha256")):
                    if idempotency_key: conn.execute("INSERT INTO job_request_keys VALUES(?,?,?,?,?)",(idempotency_key,candidate["id"],project_id,kind,settings.get("_clientRequestHash")))
                    return str(candidate["id"])
            if _canonical_settings(candidate["settings"])==canonical:
                if idempotency_key: conn.execute("INSERT INTO job_request_keys VALUES(?,?,?,?,?)",(idempotency_key,candidate["id"],project_id,kind,settings.get("_clientRequestHash")))
                return str(candidate["id"])
            if (kind=="finish" and (prior_settings.get("faceModel") or prior_settings.get("sourceFace"))
                    and (stored_settings.get("faceModel") or stored_settings.get("sourceFace"))
                    and prior_settings.get("_sourceArtifactId")==stored_settings.get("_sourceArtifactId")):
                raise HTTPException(409,"FaceForge is already queued or running for this video. Wait for it to finish before choosing another face or identity.")
        conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,idempotency_key,settings) VALUES(?,?,?,?,?,?,?,?,?)",
            (jid,project_id,kind,"queued",time.time(),"queued","Waiting for the single GPU worker",idempotency_key,canonical))
        if idempotency_key: conn.execute("INSERT INTO job_request_keys VALUES(?,?,?,?,?)",(idempotency_key,jid,project_id,kind,settings.get("_clientRequestHash")))
    # Sync FastAPI routes may call this in a threadpool; asyncio.Queue itself is
    # not thread-safe, so wake the worker on its owning event loop explicitly.
    _queue_loop.call_soon_threadsafe(_queue.put_nowait, jid)
    return jid


def run_qwen(job_id: str, project_id: str, args: dict[str, Any]) -> None:
    p = get_project(project_id)
    if args.get("_sourceMediaRevision") and args["_sourceMediaRevision"]!=p["media_revision"]:
        raise RuntimeError("The project media changed after this guide was queued. Start a new guide from the current reference and video.")
    p["reference_path"]=args.get("_referencePath") or p["reference_path"]
    p["video_path"]=args.get("_videoPath") or p["video_path"]
    if not p.get("reference_path") or not p.get("video_path"): raise RuntimeError("Upload the reference and driving video first")
    control = derived_dir(project_id) / "control" / "control-832x480.mp4"
    if not control.exists():
        event(job_id,"preparing",0.05,"Preparing an aspect-preserving 832×480 control canvas")
        prepare_control_video(Path(p["video_path"]),control,832,480)
        info=media_info(control)
        with db() as conn: conn.execute("UPDATE projects SET control_path=?,width=?,height=?,fps=?,frames=? WHERE id=?",(str(control),832,480,info["fps"],info["frames"],project_id))
    source_video=Path(p["video_path"])
    qwen_dir=Path(args.get("_derivedDir") or derived_dir(project_id))/"qwen"
    qwen_dir.mkdir(parents=True,exist_ok=True)
    frame_index=int(args.get("frame",0))
    source_info=media_info(source_video)
    if frame_index<0 or frame_index>=source_info["frames"]: raise RuntimeError("The selected guide frame is outside the queued source video.")
    frame = qwen_dir/"drive-frame.png"
    frame.parent.mkdir(parents=True,exist_ok=True)
    # Use the same letterbox canvas as the video generation input.
    _run([str(FFMPEG),"-y","-i",str(source_video),"-vf",f"select='eq(n\\,{frame_index})'","-vsync","0","-frames:v","1","-update","1",str(frame)])
    letterboxed=frame.with_name("drive-frame-832x480.png")
    _run([str(FFMPEG),"-y","-i",str(frame),"-vf","scale=832:480:force_original_aspect_ratio=decrease,pad=832:480:(ow-iw)/2:(oh-ih)/2:black","-frames:v","1","-update","1",str(letterboxed)])
    frame=letterboxed
    rotation=int(args.get("rotationDegrees",0))
    if rotation not in (0,90,180,270): raise RuntimeError("Choose a rotation in 90-degree increments.")
    if rotation:
        rotated_frame=qwen_dir/f"drive-frame-{job_id}-rotated.png"
        rotate_qwen_image(frame,rotated_frame,rotation)
        frame=rotated_frame
    event(job_id,"qwen",0.1,"Preparing the ordered scene, identity and pose inputs for Qwen Image 2.1")
    bridge_file = WANGP/"reference_studio"/"bridge.py"
    import importlib.util
    spec=importlib.util.spec_from_file_location("scailstudio_qwen_bridge",bridge_file)
    if spec is None or spec.loader is None: raise RuntimeError("Existing Qwen bridge could not be loaded")
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    guide_dir=qwen_dir; pose_dir=guide_dir
    identity_reference=prepare_qwen_identity_reference(Path(p["reference_path"]),guide_dir/"identity-reference-prepared.png")
    event(job_id,"qwen",0.12,"Using the cleaned identity image and the driving frame as separate references")
    def report(frac,message): event(job_id,"qwen",min(.95,.1+.8*float(frac)),str(message))
    prompt=module.scail_reference_prompt(args.get("prompt"))
    guide=module.generate(str(identity_reference),str(frame),prompt=prompt,resolution=int(args.get("resolution",640)),seed=int(args.get("seed",42017)),pose=True,session=job_id,progress=report,quality=False,artifact_dir=guide_dir)
    if rotation:
        source_guide=Path(guide)
        restored_guide=source_guide.with_name(source_guide.stem+"-video-orientation.png")
        rotate_qwen_image(source_guide,restored_guide,(-rotation)%360)
        original_metadata=source_guide.with_suffix(".json")
        restored_guide.with_suffix(".json").write_text(original_metadata.read_text(encoding="utf-8"),encoding="utf-8")
        guide=str(restored_guide)
    # Keep the source photo and the exact sanitized Qwen input distinguishable.
    # This matters for transparent cutouts: Qwen's VAE can otherwise receive
    # hidden RGB garbage from transparent pixels as part of its reference latent.
    guide_metadata=Path(guide).with_suffix(".json")
    metadata=json.loads(guide_metadata.read_text(encoding="utf-8"))
    metadata.update({"job_id":job_id,"driving_rotation_degrees_clockwise":rotation,"output_restored_to_video_orientation":True,"media_revision":args.get("_sourceMediaRevision") or media_revision(p),"source_character_reference":p["reference_path"],
        "source_character_reference_sha256":file_hash(Path(p["reference_path"])),
        "qwen_character_reference":str(identity_reference),
        "qwen_character_reference_sha256":file_hash(identity_reference),
        "identity_reference_preprocessing":"alpha-crop-composite-white" if identity_reference!=Path(p["reference_path"]) else "none"})
    guide_metadata.write_text(json.dumps(metadata,indent=2),encoding="utf-8")
    # Reference approval is a human gate; preserve both guide and source.
    pose_candidates=sorted(guide_dir.glob("qwen-pose-map-*.png"),key=lambda x:x.stat().st_mtime,reverse=True)
    if args.get("_sourceMediaRevision") and get_project(project_id)["media_revision"]!=args["_sourceMediaRevision"]:
        raise RuntimeError("The reference or video changed while Qwen was running. The old guide was kept as an attempt but was not attached to the new project inputs.")
    with db() as conn:
        row=conn.execute("SELECT settings FROM projects WHERE id=?",(project_id,)).fetchone()
        project_settings=json.loads(row["settings"] or "{}") if row else {}
        if str(args.get("prompt") or "").strip(): project_settings["qwenPrompt"]=prompt
        else: project_settings.pop("qwenPrompt",None)
        conn.execute("UPDATE projects SET guide_path=?,pose_path=?,settings=?,stage='awaiting_approval',progress=1,message='Review the Qwen guide; choose guide or original photo',error='' WHERE id=?",
            (guide,str(pose_candidates[0]) if pose_candidates else None,json.dumps(project_settings),project_id))


def rotate_qwen_image(source: Path, output: Path, clockwise_degrees: int) -> None:
    """Losslessly rotate Qwen conditioning or its output by exact quarter turns."""
    from PIL import Image
    transforms={0:None,90:Image.Transpose.ROTATE_270,180:Image.Transpose.ROTATE_180,270:Image.Transpose.ROTATE_90}
    if clockwise_degrees not in transforms: raise ValueError("Invalid Qwen rotation")
    with Image.open(source) as opened:
        transformed=opened.transpose(transforms[clockwise_degrees]) if clockwise_degrees else opened.copy()
        transformed.save(output,format="PNG")


def prepare_qwen_identity_reference(source: Path, output: Path) -> Path:
    """Remove invisible RGB noise from transparent character cutouts for Qwen."""
    from PIL import Image
    source=Path(source)
    with Image.open(source) as opened:
        if "A" not in opened.getbands():
            return source
        rgba=opened.convert("RGBA")
        alpha=rgba.getchannel("A")
        alpha_min,alpha_max=alpha.getextrema()
        if alpha_min==255 or sum(1 for value in alpha.getdata() if value<250)/(rgba.width*rgba.height)<0.01:
            return source
        bbox=alpha.getbbox()
        if not bbox:
            raise RuntimeError("The selected reference is fully transparent; choose an image with a visible person")
        subject=rgba.crop(bbox)
        margin=max(8,round(max(subject.size)*0.12))
        canvas=Image.new("RGBA",(subject.width+margin*2,subject.height+margin*2),(245,245,245,255))
        canvas.alpha_composite(subject,(margin,margin))
        output=Path(output)
        output.parent.mkdir(parents=True,exist_ok=True)
        canvas.convert("RGB").save(output,format="PNG")
    return output


def effective_qwen_settings(payload: "PrepareRequest", project: dict[str,Any]) -> dict[str,Any]:
    # Only a prompt submitted with this guide attempt may override the bridge's
    # role-aware default. Old drafts may contain a generic prompt saved by 1.8.
    return payload.model_dump()


def reuse_tracked_mask(source_mask: Path, output: Path, source_info: dict[str,Any], start: int, end: int, model_frames: int, width: int, height: int) -> None:
    info=media_info(source_mask)
    ratio=source_info["width"]/source_info["height"]
    cw=min(info["width"],int(info["height"]*ratio)//2*2)
    ch=min(info["height"],int(info["width"]/ratio)//2*2)
    x=(info["width"]-cw)//2;y=(info["height"]-ch)//2
    vf=(f"trim=start_frame={start}:end_frame={end+1},setpts=PTS-STARTPTS,crop={cw}:{ch}:{x}:{y},"
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=neighbor,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1")
    tail=model_frames-(end-start+1)
    if tail: vf+=f",tpad=stop_mode=clone:stop={tail}"
    control_fps=max(1,int(round(source_info.get("fps") or source_info.get("nominal_fps") or 25)))
    vf+=f",setpts=N/({control_fps}*TB)"
    output.parent.mkdir(parents=True,exist_ok=True)
    _run([str(FFMPEG),"-y","-v","error","-i",str(source_mask),"-vf",vf,"-an","-c:v","ffv1","-r",str(control_fps),"-fps_mode","cfr",str(output)])
    actual=media_info(output)
    if (actual["frames"],actual["width"],actual["height"])!=(model_frames,width,height) or abs(actual["fps"]-control_fps)>0.001:
        output.unlink(missing_ok=True)
        raise RuntimeError(f"Tracked person mask could not be aligned to the {control_fps} fps render canvas")


def run_scail_isolated(job_id: str, settings: dict[str, Any]) -> list[str]:
    """Run the established CLI contract with durable settings and complete logs."""
    from local_setup import environment
    attempt = LOGS / job_id
    attempt.mkdir(parents=True, exist_ok=True)
    config = json.loads((WANGP / "wgp_config.json").read_text(encoding="utf-8-sig"))
    config.update(profile=5, video_profile=5, last_model_type="scail2_14B",
                  transformer_types=["scail2_14B"], enabled_plugins=[], transformer_dtype_policy="")
    (attempt / "wgp_config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    effective = wan_cli_payload(settings)
    effective.update(output_filename="scail-studio-" + job_id)
    settings_path = attempt / "settings.json"
    settings_path.write_text(json.dumps(effective, indent=2), encoding="utf-8")
    output = attempt / "output"
    output.mkdir(exist_ok=True)
    command = [str(WANGP / "venv/Scripts/python.exe"), "-u", str(WANGP / "wgp.py"),
               "--config", str(attempt), "--process", str(settings_path), "--profile", "5",
               "--preload", "0", "--perc-reserved-mem-max", "0.25",
               "--vram-allocator", "vmm_spill", "--vram-safety-coefficient", "0.9",
               "--output-dir", str(output)]
    env = environment()
    reference_path=Path(settings.get("_referencePath") or settings.get("image_refs", [""])[0])
    reference_mask_path=Path(settings.get("_referenceMaskPath") or "")
    driving_mask_path=Path(settings.get("video_mask") or "")
    editor_mask_value=str(settings.get("_verifiedMaskPath") or "")
    editor_mask_path=Path(editor_mask_value) if editor_mask_value else None
    studio_custom=settings.get("custom_settings")
    reference_transform=settings.get("_referenceTransform")
    if not isinstance(reference_transform,dict) or not reference_transform:
        reference_transform=studio_custom.get("scail2_studio_reference_transform",{}) if isinstance(studio_custom,dict) else {}
    if settings.get("requireTrackedMask") and (editor_mask_path is None or not editor_mask_path.is_file()):
        raise RuntimeError("The verified editor mask is missing from the render snapshot. Return to Step 3 and send the mask again.")
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
               SCAIL_STUDIO_DIAGNOSTIC_DIR=str(attempt/"conditioning"),
               SCAIL_STUDIO_APPROVED_REFERENCE=str(reference_path),
               SCAIL_STUDIO_REFERENCE_SHA256=file_hash(reference_path) if reference_path.is_file() else "",
               SCAIL_STUDIO_REFERENCE_MASK=str(reference_mask_path),
               SCAIL_STUDIO_REFERENCE_MASK_SHA256=file_hash(reference_mask_path) if reference_mask_path.is_file() else "",
               SCAIL_STUDIO_REFERENCE_ARTIFACT_ID=str(settings.get("_preparedReferenceId", "")),
               SCAIL_STUDIO_PREPARED_REFERENCE_PAIR="1" if isinstance(settings.get("custom_settings"),dict) and settings["custom_settings"].get("scail2_studio_prepared_reference_pair") else "",
               SCAIL_STUDIO_REFERENCE_TRANSFORM=json.dumps(reference_transform,separators=(",",":")),
               SCAIL_STUDIO_REFERENCE_ROUTE=str(settings.get("_referenceChoice",settings.get("referenceChoice", ""))),
               SCAIL_STUDIO_MEDIA_REVISION=str(settings.get("_sourceMediaRevision", "")),
               SCAIL_STUDIO_DRIVING_MASK=str(driving_mask_path),
               SCAIL_STUDIO_DRIVING_MASK_SHA256=file_hash(driving_mask_path) if driving_mask_path.is_file() else "",
               SCAIL_STUDIO_EDITOR_MASK=str(editor_mask_path) if editor_mask_path else "",
               SCAIL_STUDIO_EDITOR_MASK_SHA256=file_hash(editor_mask_path) if editor_mask_path and editor_mask_path.is_file() else "",
               SCAIL_STUDIO_CONTROL_VIDEO=str(settings.get("video_guide", "")),
               SCAIL_STUDIO_CONTROL_VIDEO_SHA256=file_hash(Path(settings["video_guide"])) if settings.get("video_guide") and Path(settings["video_guide"]).is_file() else "",
               SCAIL_STUDIO_EFFECTIVE_PROMPT=str(settings.get("prompt", "")),
               SCAIL_STUDIO_REFERENCE_FIT=str(settings.get("referenceFit", "preserve")),
               SCAIL_STUDIO_EFFECTIVE_SETTINGS=json.dumps({"referenceChoice":settings.get("_referenceChoice",settings.get("referenceChoice")),**{key: settings.get(key) for key in ("model_type","resolution","num_inference_steps","guidance_scale","flow_shift","sample_solver","seed","activated_loras","loras_multipliers","skip_steps_cache_type","skip_steps_multiplier","video_prompt_type","image_prompt_type","referenceFit")}}, separators=(",",":")))
    log_path = attempt / "generation.log"
    tracker = SamplingStepTracker()
    last_line = ""
    last_job_progress = 0.02
    latest_sampling_fraction = 0.0
    total_steps = max(1, int(settings.get("num_inference_steps", 1) or 1))
    check_job_cancelled(job_id)
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, cwd=WANGP, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        register_worker_process(job_id,process)
        (attempt / "process.json").write_text(json.dumps({"pid":process.pid,"command":command,"started":time.time()},indent=2),encoding="utf-8")
        pending = ""
        try:
          with log_path.open("r", encoding="utf-8", errors="replace") as reader:
            while True:
                if cancel_requested(job_id):
                    stop_worker_process(process)
                    raise JobCancelled("Cancelled by you")
                chunk = reader.read()
                pending += chunk
                lines = re.split(r"[\r\n]+", pending)
                pending = lines.pop()
                for line in lines:
                    line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
                    if not line or line == last_line:
                        continue
                    last_line = line
                    phase = wan_generation_stage("", line, {})
                    count = re.search(r"\[(\d+)/(\d+)\].*Denoising", line, re.I)
                    if count:
                        window = re.search(r"Sliding Window (\d+)/(\d+)", line)
                        window_no = int(window[1]) if window else 1
                        total_windows = int(window[2]) if window else 1
                        gen = {"progress_args":[list(map(int,count.groups()))],
                               "window_no":window_no,
                               "total_windows":total_windows}
                        message = tracker.update(gen,line)
                        steps_in_window=max(1,int(count[2]))
                        fraction=((window_no-1)*steps_in_window+int(count[1]))/(total_windows*steps_in_window)
                        latest_sampling_fraction=max(latest_sampling_fraction,min(1.0,fraction))
                        progress=max(last_job_progress,.84+.14*latest_sampling_fraction)
                        last_job_progress=progress
                        event(job_id,"sampling",progress,message)
                    elif any(word in line.lower() for word in ("loading", "encoding", "decoding", "saving file", "task ", "skipped steps")):
                        window = re.search(r"Sliding Window (\d+)/(\d+)", line)
                        window_floor=((int(window[1])-1)/max(1,int(window[2]))) if window else 0.0
                        progress=max(last_job_progress,.84+.14*max(latest_sampling_fraction,window_floor))
                        last_job_progress=progress
                        event(job_id,phase,progress,line[-500:])
                if process.poll() is not None:
                    break
                time.sleep(1)
        finally:
            unregister_worker_process(job_id,process)
    if process.returncode:
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-5000:]
        raise RuntimeError(f"Isolated SCAIL worker exited {process.returncode}: {tail}")
    files = sorted(output.glob("*.mp4"), key=lambda path:path.stat().st_mtime)
    if not files:
        raise RuntimeError(f"Isolated SCAIL worker produced no video; see {log_path}")
    return [str(path) for path in files]


def wan_cli_payload(settings: dict[str, Any]) -> dict[str, Any]:
    """Keep SCAIL Studio's immutable orchestration metadata out of Wan2GP's strict UI schema."""
    return {key:value for key,value in settings.items() if not key.startswith("_") and key!="referenceFit"}


def match_prepared_reference_to_source_scale(prepared: Any, reference_mask: Any, driving_mask_path: Path) -> tuple[Any, Any, dict[str, Any]]:
    """Scale a prepared reference cutout to the tracked actor's median on-canvas height.

    The user-approved source image is never changed. This runs after Studio has
    segmented the approved reference and before the prepared pair is shown for
    approval, so the exact size-matched pair is also the pair sent to SCAIL-2.
    """
    import cv2
    import numpy as np
    from PIL import Image

    reference_fg=(reference_mask[:,:,2]>127)&(reference_mask[:,:,0]<127)&(reference_mask[:,:,1]<127)
    ry,rx=np.where(reference_fg)
    if len(rx)<64:
        return prepared,reference_mask,{"applied":False,"reason":"prepared reference foreground was too small"}
    reference_box=[int(rx.min()),int(ry.min()),int(rx.max())+1,int(ry.max())+1]
    ref_x0,ref_y0,ref_x1,ref_y1=reference_box
    ref_w,ref_h=ref_x1-ref_x0,ref_y1-ref_y0
    if ref_w<2 or ref_h<2:
        return prepared,reference_mask,{"applied":False,"reason":"prepared reference bounds were invalid"}

    source_mask_sha256=file_hash(driving_mask_path)
    capture=cv2.VideoCapture(str(driving_mask_path))
    if not capture.isOpened():
        return prepared,reference_mask,{"applied":False,"reason":"current tracked source mask could not be decoded"}
    try:
        frame_count=max(0,int(capture.get(cv2.CAP_PROP_FRAME_COUNT)))
        if frame_count<1:
            return prepared,reference_mask,{"applied":False,"reason":"current tracked source mask contains no frames"}
        sample_count=min(5,frame_count)
        sample_indices=sorted({int(round(i*(frame_count-1)/max(1,sample_count-1))) for i in range(sample_count)})
        boxes=[]
        for index in sample_indices:
            capture.set(cv2.CAP_PROP_POS_FRAMES,index)
            ok,frame=capture.read()
            if not ok or frame is None:
                continue
            if frame.shape[1]!=prepared.shape[1] or frame.shape[0]!=prepared.shape[0]:
                continue
            fg=np.any(frame>32,axis=2)
            ys,xs=np.where(fg)
            if len(xs)<64:
                continue
            boxes.append([int(xs.min()),int(ys.min()),int(xs.max())+1,int(ys.max())+1])
    finally:
        capture.release()
    if not secrets.compare_digest(source_mask_sha256,file_hash(driving_mask_path)):
        return prepared,reference_mask,{"applied":False,"reason":"tracked source mask changed during reference preparation"}
    if not boxes:
        return prepared,reference_mask,{"applied":False,"reason":"tracked source mask had no visible actor in sampled frames",
                                      "sourceMaskFrames":frame_count,"sampledFrames":sample_indices}

    target_box=[int(round(float(np.median([box[i] for box in boxes])))) for i in range(4)]
    target_w=max(1,target_box[2]-target_box[0]);target_h=max(1,target_box[3]-target_box[1])
    target_cx=(target_box[0]+target_box[2])/2;target_cy=(target_box[1]+target_box[3])/2
    scale=target_h/ref_h
    out_w=max(1,int(round(ref_w*scale)));out_h=max(1,int(round(ref_h*scale)))
    dst_left=int(round(target_cx-out_w/2));dst_top=int(round(target_cy-out_h/2))
    canvas_w,canvas_h=prepared.shape[1],prepared.shape[0]

    ref_image=Image.fromarray(prepared,"RGB").crop((ref_x0,ref_y0,ref_x1,ref_y1))
    ref_mask_image=Image.fromarray(reference_mask,"RGB").crop((ref_x0,ref_y0,ref_x1,ref_y1))
    scaled_image=ref_image.resize((out_w,out_h),Image.Resampling.LANCZOS)
    scaled_mask=ref_mask_image.resize((out_w,out_h),Image.Resampling.NEAREST)
    image_canvas=Image.new("RGB",(canvas_w,canvas_h),(0,0,0))
    mask_canvas=Image.new("RGB",(canvas_w,canvas_h),(0,0,0))
    image_canvas.paste(scaled_image,(dst_left,dst_top))
    mask_canvas.paste(scaled_mask,(dst_left,dst_top))
    matched_mask=np.asarray(mask_canvas,dtype=np.uint8).copy()
    matched_fg=np.any(matched_mask>0,axis=2)
    matched_mask[:]=0
    matched_mask[matched_fg]=np.array([0,0,255],dtype=np.uint8)
    matched_image=np.asarray(image_canvas,dtype=np.uint8).copy()
    matched_image[~matched_fg]=0
    if not .002<=float(matched_fg.mean())<=.92:
        return prepared,reference_mask,{"applied":False,"reason":"size-matched foreground fell outside the valid coverage range",
                                      "referenceBox":reference_box,"sourceBox":target_box,"uniformScale":scale}
    return matched_image,matched_mask,{
        "applied":True,"method":"uniform foreground scale and translation; no aspect distortion",
        "sourceMaskPath":str(driving_mask_path),"sourceMaskSha256":source_mask_sha256,
        "sourceMaskFrames":frame_count,"sampledFrames":sample_indices,"usableSampleCount":len(boxes),
        "referenceBoxBefore":reference_box,"sourceActorMedianBox":target_box,
        "referenceBoxAfter":[dst_left,dst_top,dst_left+out_w,dst_top+out_h],
        "uniformScale":round(scale,6),"targetHeightFraction":round(target_h/canvas_h,6),
        "canvasWidth":canvas_w,"canvasHeight":canvas_h,
    }


def run_reference_prepare(job_id: str,project_id: str,args: dict[str,Any]) -> None:
    import numpy as np
    from PIL import Image
    artifact_id=str(args["_artifactId"])
    artifact=get_prepared_reference(artifact_id,project_id)
    source=Path(args["_sourcePath"])
    project=get_project(project_id)
    if not source.is_file() or not secrets.compare_digest(file_hash(source),str(args["_sourceSha256"])):
        raise RuntimeError("The selected appearance image changed before preparation. Reload it and try again.")
    if reference_revision(project,str(args["route"]))!=args["_sourceRevision"]:
        raise RuntimeError("The selected appearance reference changed while preparation was queued. Prepare the current image again.")
    width,height=int(args["width"]),int(args["height"])
    fit=str(args["fitMode"]); corrections=args.get("corrections") or []
    directory=project_dir(project_id)/"references"/artifact_id
    directory.mkdir(parents=True,exist_ok=True)
    image_out=directory/"prepared-reference.png"; mask_out=directory/"semantic-mask.png"
    source_preview_out=directory/"source-preview.png.scailenc"; editable_mask_out=directory/"editable-mask.png.scailenc"
    reporter=ProgressHeartbeat(job_id); reporter.update("loading-image",.04,"Loading the selected appearance image");reporter.start()
    try:
        with Image.open(source) as opened:
            source_image=opened.convert("RGB")
        sw,sh=source_image.size
        scale=max(height/sh,width/sw) if fit=="cover" else min(height/sh,width/sw)
        if fit=="cover": rw,rh=max(width,int(round(sw*scale))),max(height,int(round(sh*scale)))
        else: rw,rh=max(1,int(sw*scale)),max(1,int(sh*scale))
        resized=source_image.resize((rw,rh),Image.Resampling.LANCZOS)
        if fit=="cover":
            left,top=(rw-width)//2,(rh-height)//2
            canvas=resized.crop((left,top,left+width,top+height))
            pad_left=pad_top=0
        else:
            left=top=0;pad_left,pad_top=(width-rw)//2,(height-rh)//2
            canvas=Image.new("RGB",(width,height),(255,255,255));canvas.paste(resized,(pad_left,pad_top))
        transform={"mode":fit,"sourceWidth":sw,"sourceHeight":sh,"targetWidth":width,"targetHeight":height,
                   "scale":scale,"cropLeft":left,"cropTop":top,"padLeft":pad_left,"padTop":pad_top,"resizedWidth":rw,"resizedHeight":rh}
        # Keep a full-color, exact SAM3 input canvas for mask corrections. The
        # normal prepared image remains a separate model-conditioning artifact.
        def save_encrypted_png(image_array: Any,path: Path) -> str:
            buffer=io.BytesIO()
            Image.fromarray(np.asarray(image_array,dtype=np.uint8)).save(buffer,format="PNG")
            plain=buffer.getvalue();path.write_bytes(encrypt_bytes(plain))
            return hashlib.sha256(plain).hexdigest()
        source_preview_sha=save_encrypted_png(canvas,source_preview_out)
        reporter.update("segmenting-reference",.08,f"Preparing {width}×{height} reference · segmenting the visible person")
        if str(WANGP) not in sys.path: sys.path.insert(0,str(WANGP))
        with wan_generation_lock(args.get("_clientOrigin"),job_id,"Reference preparation"):
            correction_object_id=None
            if corrections:
                from preprocessing.sam3.preprocessor import _load_predictor
                import torch
                import numpy as np
                predictor=_load_predictor(include_text_encoder=True,postprocess_batch_size=1,use_batched_grounding=False,
                                          trim_past_non_cond_mem_for_eval=True,manual_model_loading=False)
                sam3_enable_native_refinement(predictor)
                frame=np.asarray(canvas,dtype=np.uint8)
                sid=predictor.handle_request({"type":"start_session","resource_path":[Image.fromarray(frame)],
                    "offload_video_to_cpu":True,"offload_state_to_cpu":True,"cache_frame_outputs":False})["session_id"]
                try:
                    # Seed the interactive mask with the same detected-person task
                    # used by automatic preparation. Starting with points alone
                    # discards the good automatic silhouette and makes additions
                    # fragmented or incomplete.
                    reporter.update("segmenting-reference",.28,"Detecting the person before applying your mask corrections")
                    seed_response=predictor.handle_request({"type":"add_prompt","session_id":sid,"frame_index":0,"text":"person"})
                    correction_object_id=sam3_reference_target_object_id(seed_response.get("outputs"),corrections,height,width)
                    seed_mask=sam3_selected_object_mask(seed_response.get("outputs"),correction_object_id,height,width,
                        np.array([[0,0,255]],dtype=np.uint8),{correction_object_id:(0,0,255)})
                    if not np.any(seed_mask[:,:,2]>seed_mask[:,:,0]):
                        raise RuntimeError("SAM3 could not initialize the selected person mask for correction. Reposition an Include point on the intended person and retry.")
                    reporter.update("segmenting-reference",.62,"Refining the detected person with your Include and Exclude marks")
                    # Apply clicks in order so SAM3 can refine the prior mask
                    # logits at each interaction. Replacing all clicks in one
                    # request loses the incremental interaction history.
                    for index,point in enumerate(corrections):
                        point_tensor,label_tensor=sam3_reference_point_payload([point],torch)
                        response=predictor.handle_request({"type":"add_prompt","session_id":sid,"frame_index":0,"points":point_tensor,
                            "point_labels":label_tensor,"rel_coordinates":True,"clear_old_points":index==0,"obj_id":correction_object_id})
                        mask_rgb=sam3_selected_object_mask(response.get("outputs"),correction_object_id,height,width,
                            np.array([[0,0,255]],dtype=np.uint8),{correction_object_id:(0,0,255)})
                    mask_rgb=sam3_clean_reference_correction_mask(mask_rgb,corrections)
                    reporter.update("segmenting-reference",.84,"Applying your Include and Exclude corrections")
                finally:
                    try: predictor.handle_request({"type":"close_session","session_id":sid,"run_gc_collect":True})
                    finally: predictor.shutdown()
            else:
                from shared import magic_mask
                frame=np.asarray(canvas,dtype=np.uint8)[None]
                def report_mask(done,total):
                    fraction=float(done)/max(1,float(total))
                    reporter.update("segmenting-reference",.08+.78*fraction,f"Finding the person in the prepared reference · {int(fraction*100)}%")
                masks=magic_mask.generate_keyword_masks(frame,"person",batch_size=1,no_hole=True,progress_callback=report_mask,
                    colorize_objects=True,color_palette=[(0,0,255)],max_colored_objects=1)
                mask_rgb=np.asarray(masks[0],dtype=np.uint8)
                if mask_rgb.ndim==2: mask_rgb=np.repeat(mask_rgb[:,:,None],3,axis=2)
                mask_rgb=np.where(np.any(mask_rgb>0,axis=2)[:,:,None],np.array([0,0,255],dtype=np.uint8),0).astype(np.uint8)
        foreground=np.all(mask_rgb==np.array([0,0,255],dtype=np.uint8),axis=2)
        fraction=float(foreground.mean())
        if mask_rgb.shape!=(height,width,3) or fraction<.002 or fraction>.92:
            raise RuntimeError(f"The person mask is empty or implausible ({fraction:.1%} foreground). Add Include/Exclude corrections and rebuild the reference.")
        # Save the editable pre-scale mask beside the corresponding full-color
        # source canvas so clicks always refer to the pixels SAM3 actually saw.
        editable_mask_sha=save_encrypted_png(mask_rgb,editable_mask_out)
        prepared=np.asarray(canvas,dtype=np.uint8).copy();prepared[~foreground]=0
        scale_match={"applied":False,"reason":"A current tracked actor mask was not available during reference preparation"}
        driver_mask=Path(project.get("mask_path") or "")
        if project.get("mask_ready") and driver_mask.is_file():
            try:
                prepared,mask_rgb,scale_match=match_prepared_reference_to_source_scale(prepared,mask_rgb,driver_mask)
                fraction=float(np.any(mask_rgb>0,axis=2).mean())
            except Exception as exc:
                logger.warning("Reference scale matching skipped for project %s: %s",project_id,exc)
                scale_match={"applied":False,"reason":f"scale matching could not be completed: {type(exc).__name__}"}
        Image.fromarray(prepared,"RGB").save(image_out)
        Image.fromarray(mask_rgb,"RGB").save(mask_out)
        transform.update({"foregroundFraction":fraction,"foregroundColor":[0,0,255],"backgroundColor":[0,0,0],
                          "correctionPoints":corrections,"sourcePreviewSha256":source_preview_sha,
                          "correctionTargetObjectId":correction_object_id,
                          "sourcePreviewCipherSha256":file_hash(source_preview_out),"editableMaskSha256":editable_mask_sha,
                          "editableMaskCipherSha256":file_hash(editable_mask_out),"sourceScaleMatch":scale_match})
        reporter.update("saving-reference",.95,"Saving the exact image and semantic mask for approval")
        if reference_revision(get_project(project_id),str(args["route"]))!=args["_sourceRevision"]:
            raise RuntimeError("The selected appearance reference changed while it was being prepared. The result was not approved.")
        with db() as conn:
            conn.execute("UPDATE prepared_references SET status='ready',image_path=?,image_sha256=?,mask_path=?,mask_sha256=?,transform_json=?,error='' WHERE id=?",
                (str(image_out),file_hash(image_out),str(mask_out),file_hash(mask_out),json.dumps(transform),artifact_id))
        reporter.update("reference-ready",1,"Prepared appearance image and mask are ready for inspection")
    except Exception as exc:
        with db() as conn: conn.execute("UPDATE prepared_references SET status='failed',error=? WHERE id=?",(str(exc)[:500],artifact_id))
        raise
    finally: reporter.close()


def run_wan(job_id: str, project_id: str, args: dict[str, Any]) -> None:
    # Count the whole render stage, including mask/control preparation and
    # model loading. The app's elapsed timer starts at the same stage boundary.
    render_started=time.monotonic()
    p=get_project(project_id)
    if not (args.get("_referencePath") or p.get("reference_path")) or not (args.get("_videoPath") or p.get("video_path")): raise RuntimeError("Required reference or source video is missing")
    queued_video=Path(args.get("_videoPath") or p["video_path"])
    if not queued_video.is_file() or (args.get("_videoSha256") and not secrets.compare_digest(file_hash(queued_video),str(args["_videoSha256"]))):
        raise RuntimeError("The queued source video changed or is missing. Return to Step 1 and reload the current clip.")
    p["video_path"]=str(queued_video)
    source_info=media_info(queued_video)
    start_frame=int(args.get("startFrame",0)); end_frame=int(args.get("endFrame",source_info["frames"]-1))
    source_clip_frames=end_frame-start_frame+1
    if start_frame<0 or source_clip_frames<1 or end_frame>=source_info["frames"]: raise RuntimeError("Invalid source trim range")
    required_model_frames=scail2_legal_model_frames(source_clip_frames)
    control_path=Path(args.get("_controlPath") or args.get("_controlSnapshotPath") or p.get("control_path") or (derived_dir(project_id)/"control"/"control-832x480.mp4"))
    if not control_path.is_file():
        width,height=(640,384) if args.get("resolution")=="640x384" else (832,480)
        control_path.parent.mkdir(parents=True,exist_ok=True)
        event(job_id,"preparing_control",.02,f"Preparing the selected {width}×{height} clip and legal model-frame padding")
        prepare_control_video(queued_video,control_path,width,height,start_frame,end_frame,required_model_frames-source_clip_frames)
        control_check=media_info(control_path)
        if control_check["frames"]!=required_model_frames or (control_check["width"],control_check["height"])!=(width,height):
            raise RuntimeError(f"Prepared SCAIL control is incompatible: expected {required_model_frames} frames at {width}×{height}, got {control_check['frames']} at {control_check['width']}×{control_check['height']}")
    # Keep newly prepared controls private to this render snapshot. Do not
    # overwrite a newer project's mutable control selection from an old job.
    existing_control_info=media_info(control_path)
    expected_width,expected_height=(640,384) if args.get("resolution")=="640x384" else (832,480)
    if (existing_control_info["width"],existing_control_info["height"])!=(expected_width,expected_height):
        raise RuntimeError(f"Prepared control canvas is {existing_control_info['width']}×{existing_control_info['height']}; this render requires {expected_width}×{expected_height}. Rebuild the clip from Step 2.")
    control_fps=max(1,int(round(source_info.get("fps") or source_info.get("nominal_fps") or 25)))
    control_timing_valid=(abs(existing_control_info["fps"]-control_fps)<=0.001
                          and abs(existing_control_info["nominal_fps"]-control_fps)<=0.001)
    if existing_control_info["frames"]!=required_model_frames or not control_timing_valid:
        pad_frames=required_model_frames-source_clip_frames
        repaired_control=control_path.parent/f"{control_path.stem}-model{required_model_frames}-pad{pad_frames}-cfr{control_fps}.mp4"
        repaired_valid=False
        if repaired_control.is_file():
            try:
                repaired_info=media_info(repaired_control)
                repaired_valid=(repaired_info["frames"]==required_model_frames
                    and (repaired_info["width"],repaired_info["height"])==(expected_width,expected_height)
                    and abs(repaired_info["fps"]-control_fps)<=0.001
                    and abs(repaired_info["nominal_fps"]-control_fps)<=0.001)
            except Exception:
                repaired_valid=False
        if not repaired_valid:
            prepare_control_video(queued_video,repaired_control,existing_control_info["width"],existing_control_info["height"],start_frame,end_frame,pad_frames)
        repaired_info=media_info(repaired_control)
        if repaired_info["frames"]!=required_model_frames or abs(repaired_info["fps"]-control_fps)>0.001:
            raise RuntimeError(f"SCAIL temporal input repair failed: expected {required_model_frames} model frames at {control_fps} CFR, got {repaired_info['frames']} at {repaired_info['fps']:.6f} fps")
        control_path=repaired_control
    points=args.get("_maskPointsSnapshot",args.get("_maskPoints",p.get("mask_points") or []))
    tracked_mask_path=str(args.get("_verifiedMaskPath") or p.get("mask_path") or "")
    tracked_mask_hash=str(args.get("_verifiedMaskSha256") or "")
    if not points and not tracked_mask_path: raise RuntimeError("Select the person with at least one Include point before rendering")
    if args.get("requireTrackedMask") and not tracked_mask_path:
        raise RuntimeError("The person selection changed after submission. Rebuild its mask before rendering.")
    if args.get("requireTrackedMask") and (not Path(tracked_mask_path).is_file() or not tracked_mask_hash or not secrets.compare_digest(file_hash(Path(tracked_mask_path)),tracked_mask_hash)):
        raise RuntimeError("The tracked person mask changed after submission. Review and send the mask again before rendering.")
    if str(args.get("exportMode","generated"))!="generated":
        raise RuntimeError("This legacy selected-mask composite request is no longer supported. Submit a new standard generated render.")
    export_mode="generated"
    approved_mask_hash=file_hash(Path(tracked_mask_path)) if tracked_mask_path and Path(tracked_mask_path).is_file() else None
    approval=args.get("creationChecklist")
    if approval and (approval.get("maskSha256")!=approved_mask_hash or approval.get("mediaRevision")!=args.get("_sourceMediaRevision") or approval.get("referenceSha256")!=args.get("_approvedReferenceSha256")):
        raise RuntimeError("An approved input changed while queued. Review the current media, mask and reference before rendering.")
    mask_key=hashlib.sha256(json.dumps({"control":str(control_path),"points":points,"approvedMask":approved_mask_hash},sort_keys=True).encode()).hexdigest()[:16]
    mask=derived_dir(project_id)/"masks"/f"scail-render-{mask_key}.mkv"
    def mask_progress(stage,progress,message): event(job_id,stage,min(.8,float(progress)),message)
    session=wan_session()
    control_info=media_info(control_path)
    mask_aligned=False
    if mask.is_file():
        try:
            mask_info=media_info(mask)
            mask_aligned=(mask_info["frames"]==control_info["frames"] and (mask_info["width"],mask_info["height"])==(control_info["width"],control_info["height"]))
            mask_aligned=mask_aligned and abs(mask_info["fps"]-control_info["fps"])<=0.001
            mask_aligned=mask_aligned and abs(mask_info["nominal_fps"]-control_info["nominal_fps"])<=0.001
        except Exception:
            mask_aligned=False
    mask_source="cached_render_mask" if mask_aligned else "tracked_for_render"
    # A verified editor mask already contains the propagated full-source
    # selection. Reuse it for any requested trim. Comparing points_for_trim()
    # with the original points here was incorrect: points_for_trim rebases
    # frame indices to the trim, so any non-zero start frame failed equality
    # and was falsely reported as a changed person selection.
    may_reuse_verified_mask=should_reuse_tracked_mask(points,start_frame,end_frame,bool(args.get("requireTrackedMask")))
    if not mask_aligned and tracked_mask_path and Path(tracked_mask_path).is_file() and may_reuse_verified_mask:
        source_mask=Path(tracked_mask_path)
        mask_source="verified_editor_track"
        mask_start=int(args.get("_verifiedMaskStartFrame",0));mask_end=int(args.get("_verifiedMaskEndFrame",source_info["frames"]-1))
        mask_slice=tracked_mask_slice(mask_start,mask_end,source_info["frames"],start_frame,end_frame)
        if mask_slice is None and args.get("requireTrackedMask"):
            raise RuntimeError(f"The attached person mask covers source frames {mask_start+1}–{mask_end+1}; the render selects frames {start_frame+1}–{end_frame+1}. Rebuild the mask for this trim.")
        if mask_slice is None:
            mask_slice=(start_frame,end_frame)
        event(job_id,"preparing_mask",.15,"Using your tracked person mask; aligning it to the selected clip")
        try:
            reuse_tracked_mask(source_mask,mask,source_info,mask_slice[0],mask_slice[1],required_model_frames,control_info["width"],control_info["height"])
        except RuntimeError as exc:
            if args.get("requireTrackedMask"):
                tracked_info=media_info(source_mask)
                raise RuntimeError(
                    f"The attached person mask cannot cover this clip: mask has {tracked_info['frames']} frames at "
                    f"{tracked_info['width']}x{tracked_info['height']}; the selected source range is frames "
                    f"{start_frame+1}-{end_frame+1} of {source_info['frames']}. Return to Step 3, rebuild and send the mask for this video."
                ) from exc
            raise
        mask_aligned=True
    if args.get("requireTrackedMask") and not mask_aligned:
        raise RuntimeError("The person selection changed after submission. Rebuild the mask, then render again.")
    if not mask_aligned:
        event(job_id,"tracking",.02,"Tracking the selected person and building the SCAIL color mask")
        # Share Wan2GP's process-wide generation lock while SAM3 uses the same GPU.
        with wan_generation_lock(args.get("_clientOrigin"),job_id,"SCAIL video render"):
            make_sam3_colored_mask(project_id,control_path,points,mask,mask_progress,publish_to_editor=False)
    reference=Path(args.get("_referencePath") or "")
    reference_mask=Path(args.get("_referenceMaskPath") or "")
    expected_reference_hash=str(args.get("_preparedReferenceSha256") or "")
    expected_reference_mask_hash=str(args.get("_preparedReferenceMaskSha256") or "")
    if not reference.is_file() or not reference_mask.is_file(): raise RuntimeError("The approved prepared reference image/mask pair is missing. Return to Step 4 and prepare it again.")
    if not expected_reference_hash or not secrets.compare_digest(file_hash(reference),expected_reference_hash) or not expected_reference_mask_hash or not secrets.compare_digest(file_hash(reference_mask),expected_reference_mask_hash):
        raise RuntimeError("The approved prepared reference image/mask changed after submission. Return to Step 4 and approve it again.")
    artifact_id=str(args.get("_preparedReferenceId") or "")
    prepared=get_prepared_reference(artifact_id,project_id)
    if prepared.get("status")!="ready" or prepared.get("image_sha256")!=expected_reference_hash or prepared.get("mask_sha256")!=expected_reference_mask_hash:
        raise RuntimeError("The queued prepared reference snapshot failed integrity validation. Rebuild it in Step 4.")
    scale_match=(prepared.get("transform") or {}).get("sourceScaleMatch") or {}
    validate_reference_scale_match_mask(scale_match,tracked_mask_path,tracked_mask_hash)
    approval_snapshot=args.get("_referenceApprovalSnapshot",{})
    if approval_snapshot.get("artifactId")!=artifact_id or approval_snapshot.get("imageSha256")!=expected_reference_hash or approval_snapshot.get("maskSha256")!=expected_reference_mask_hash:
        raise RuntimeError("The queued approval does not match the prepared SCAIL reference pair.")
    event(job_id,"loading",.82,"Preparing the SCAIL-2 checkpoint, reference and sampling settings")
    settings=session.get_default_settings("scail2_14B")
    # Wan2GP maps SCAIL-2 to the shared wan_i2v adapter directory.  In some
    # deployed API sessions list_loras() can be empty even though that exact
    # adapter is installed, so inventory the mapped directory and merge it
    # with the loader's own list before resolving the requested choice.
    scail_lora_dir=WANGP/"loras"/"wan_i2v"
    api_loras=session.list_loras("scail2_14B").get("loras",[])
    disk_loras=[path.name for path in scail_lora_dir.glob("*lightx2v*rank*.safetensors") if path.is_file()]
    installed_loras=sorted(set(map(str,api_loras))|set(disk_loras))
    resolved=resolve_scail_sampling(args,installed_loras)
    steps,cfg,shift=resolved["steps"],resolved["cfg"],resolved["shift"]
    lora_name,cache=resolved["lora_name"],resolved["cache"]
    if lora_name and not (scail_lora_dir/lora_name).is_file():
        raise RuntimeError(f"Selected LightX2V adapter is missing from Wan2GP's SCAIL-mapped directory: {scail_lora_dir/lora_name}")
    info=media_info(control_path)
    clip_frames=source_clip_frames
    clip_start_seconds=start_frame/source_info["fps"]
    clip_duration_seconds=clip_frames/source_info["fps"]
    width,height=info["width"],info["height"]
    reference_hash=file_hash(reference)
    if approval_snapshot.get("artifactId")!=artifact_id or approval_snapshot.get("imageSha256")!=reference_hash or approval_snapshot.get("maskSha256")!=expected_reference_mask_hash:
        raise RuntimeError("The approved appearance reference is stale or changed. Return to Step 4 and approve the exact image again.")
    effective_prompt=str(args.get("prompt") or "A person matching the visible appearance, hairstyle, and clothing in the approved reference is present at the selected subject's location in the original scene, performing the source video's actions and interacting with the same nearby objects. The original camera, lighting, background, and scene remain consistent. Natural anatomy and movement, realistic skin texture, realistic, photoreal.")
    if scale_match.get("applied") and not re.search(r"\b(scale|size|larger|bigger|smaller|taller|shorter|giant|tiny|closer|farther)\b",effective_prompt,re.IGNORECASE):
        height_pct=round(100*float(scale_match.get("targetHeightFraction",0)))
        effective_prompt+=f" Preserve the selected source person's camera distance and apparent scale; the replacement's full-body height should remain close to {height_pct}% of the model frame, matching the tracked actor."
    settings.update({
        "model_type":"scail2_14B","video_guide":str(control_path),"video_mask":str(mask),
        "image_refs":[str(reference),str(reference_mask)],"image_prompt_type":"T","video_prompt_type":"V01AI",
        "video_length":int(info["frames"]),"force_fps":"control","resolution":f"{width}x{height}",
        "num_inference_steps":steps,"guidance_scale":cfg,"flow_shift":shift,"sample_solver":"unipc",
        "seed":int(args.get("seed",42017)),"override_profile":5,"mask_expand":5,
        "sliding_window_size":81,"sliding_window_overlap":9,
        "activated_loras":[lora_name] if lora_name else [],"loras_multipliers":str(float(args.get("loraStrength",1.0))) if lora_name else "",
        "skip_steps_cache_type":cache,"skip_steps_multiplier":resolved["cache_multiplier"],
        "skip_steps_start_step_perc":20 if cache else 0,
        # Wan2GP's SCAIL reference segmenter requires a short visible class label.
        # "human character" and prompts such as "adult person" have returned empty masks.
        "custom_settings":{"scail2_animate_preprocessing":"raw","image_ref_keyword_content":"person","scail2_inject_ref_frames_in_video":"No","scail2_reference_fit":str(args.get("referenceFit","preserve")),"scail2_studio_prepared_reference_pair":True,"scail2_studio_reference_artifact_id":artifact_id,"scail2_studio_reference_transform":args.get("_referenceTransform",{}),"scail2_diagnostic_dir":str(LOGS/job_id/"conditioning")},
        "prompt":effective_prompt,
        "_referenceChoice":str(args.get("referenceChoice","")),
        "_referencePath":str(reference),"_referenceMaskPath":str(reference_mask),
        "_preparedReferenceId":artifact_id,
        "_preparedReferenceMaskSha256":expected_reference_mask_hash,
        "_verifiedMaskPath":str(args.get("_verifiedMaskPath") or ""),
        "_sourceMediaRevision":str(args.get("_sourceMediaRevision") or p.get("media_revision") or ""),
        "referenceFit":str(args.get("referenceFit","preserve")),
        "_api":{"return_media":False},
    })
    # Do not use a cache/adapter combination that the user did not select.
    out=DATA/"renders"/project_id; out.mkdir(parents=True,exist_ok=True)
    session._output_dir=out
    inference_started=time.monotonic()
    # A fresh CLI process reproduces the working comparison runner and prevents
    # SAM3/Qwen model state or API-session configuration from leaking into SCAIL.
    generated_files = run_scail_isolated(job_id, settings)
    inference_seconds=time.monotonic()-inference_started
    generated_candidates=[]
    for candidate_value in generated_files:
        candidate=Path(candidate_value)
        if not candidate.is_file(): continue
        try:
            candidate_info=media_info(candidate)
            black_fraction=black_video_fraction(candidate)
            generated_candidates.append({"path":str(candidate),"frames":candidate_info["frames"],
                "width":candidate_info["width"],"height":candidate_info["height"],
                "fps":candidate_info["fps"],"blackFrameFraction":black_fraction,
                "contentValid":black_fraction<0.90,"modified":candidate.stat().st_mtime})
        except Exception as exc:
            generated_candidates.append({"path":str(candidate),"frames":0,"width":0,"height":0,
                "fps":0,"modified":candidate.stat().st_mtime,"probeError":str(exc)})
    selected_candidate=select_complete_video_candidate(generated_candidates,int(info["frames"]),width,height)
    generated=Path(selected_candidate["path"])
    ratio=float(source_info["width"])/max(1,float(source_info["height"]))
    crop_w=min(width,int(height*ratio)//2*2); crop_h=min(height,int(width/ratio)//2*2)
    crop_x=(width-crop_w)//2; crop_y=(height-crop_h)//2
    display_name=safe_delivery_name(p.get("name") or "SCAIL video")
    delivery_dir=new_delivery_folder(display_name)
    raw=delivery_dir/f"{display_name} - {time.strftime('%Y-%m-%d %H-%M-%S')} - {job_id[:8]} - Raw - {crop_w}x{crop_h} - {steps} steps - {clip_frames} frames.mp4"
    remux=raw.with_suffix(".audio.mp4")
    event(job_id,"exporting",.98,"Restoring the original source audio and timestamps")
    crop_filter=f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y}"
    source_rate=Fraction(source_info["fps"]).limit_denominator(1_000_000)
    timing_filter=f"{crop_filter},settb=1/{source_rate.numerator},setpts=N*{source_rate.denominator}"
    _run([str(FFMPEG),"-y","-i",str(generated),"-ss",f"{clip_start_seconds:.9f}","-t",f"{clip_duration_seconds:.9f}","-i",str(queued_video),"-filter:v",timing_filter,"-fps_mode","passthrough","-enc_time_base",f"1:{source_rate.numerator}","-map","0:v:0","-map","1:a?","-t",f"{clip_duration_seconds:.9f}","-c:v","libx264","-preset","veryfast","-crf","16","-c:a","aac","-movflags","+faststart",str(remux)],timeout=7200)
    remux_info=media_info(remux)
    if remux_info["frames"]!=clip_frames or (remux_info["width"],remux_info["height"])!=(crop_w,crop_h):
        remux.unlink(missing_ok=True)
        raise RuntimeError(f"Audio mux output violates the clip contract: expected {clip_frames} frames at {crop_w}x{crop_h}, got {remux_info['frames']} at {remux_info['width']}x{remux_info['height']}")
    # avg_frame_rate divides the stream duration by frame count and includes
    # the final packet's duration. With short clips muxed with source audio,
    # that last duration can differ slightly even though every frame PTS is on
    # the requested cadence. Validate cadence, not this duration-sensitive average.
    if abs((remux_info.get("nominal_fps") or remux_info["fps"])-source_info["fps"])>0.01:
        remux.unlink(missing_ok=True)
        raise RuntimeError(f"Audio mux changed source frame cadence: expected {source_info['fps']:.6f}, got {remux_info.get('nominal_fps') or remux_info['fps']:.6f} (average {remux_info['fps']:.6f})")
    os.replace(remux,raw)
    generation_seconds=time.monotonic()-render_started
    qwen_seconds=0.0
    if args.get("referenceChoice")=="guide" and args.get("_referenceSourcePath"):
        qwen_meta=Path(args["_referenceSourcePath"]).with_suffix(".json")
        if qwen_meta.is_file():
            try: qwen_seconds=float(json.loads(qwen_meta.read_text(encoding="utf-8")).get("elapsed_seconds",0))
            except (OSError,ValueError,json.JSONDecodeError): pass
    conditioning_dir=LOGS/job_id/"conditioning"
    conditioning={name:{"path":str(conditioning_dir/name),"sha256":file_hash(conditioning_dir/name)} for name in ("reference-conditioned.png","reference-mask-conditioned.png") if (conditioning_dir/name).is_file()}
    worker_hashes={str(path):file_hash(path) for path in (WANGP/"wgp.py",WANGP/"models/wan/scail2/__init__.py") if path.is_file()}
    manifest_path=conditioning_dir/"conditioning-manifest.json"
    try: conditioning_manifest=json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    except (OSError,ValueError,json.JSONDecodeError): conditioning_manifest={}
    conditioning_manifest.update({"approvedReference":str(reference),"approvedReferenceSha256":file_hash(reference),"referenceRoute":args["referenceChoice"],"sourceMaskSha256":file_hash(mask),"sourceMaskPath":str(mask),"sourceMediaRevision":args.get("_sourceMediaRevision"),"conditioningArtifacts":conditioning,"wan2gpWorkerSha256":worker_hashes,"maskInterpretation":"Wan2GP src_ref_masks is a canvas/outpainting mask, not a person mask; SCAIL-2 consumes a semantic colored mask generated from the exact approved reference image."})
    manifest_path.parent.mkdir(parents=True,exist_ok=True)
    temporary_manifest=manifest_path.with_suffix(".json.tmp")
    temporary_manifest.write_text(json.dumps(conditioning_manifest,indent=2),encoding="utf-8")
    os.replace(temporary_manifest,manifest_path)
    meta={"projectId":project_id,"projectName":p.get("name"),"friendlyDeliveryFolder":str(delivery_dir),"inputReferenceSha256":args.get("_originalReferenceSha256"),"inputVideoSha256":file_hash(queued_video),"approvedReference":str(reference),"guideChoice":args["referenceChoice"],"conditioning":conditioning_manifest,"maskPoints":points,"maskPath":str(mask),"maskSha256":file_hash(mask),"maskSource":mask_source,"creationChecklist":args.get("creationChecklist"),"verifiedEditorMask":args.get("_verifiedMaskPath"),"preset":args.get("preset"),"model":"SCAIL-2 14B INT8","generationCanvas":f"{width}x{height}","deliveredDimensions":f"{crop_w}x{crop_h}","steps":steps,"cfg":cfg,"shift":shift,"solver":"UniPC","lora":lora_name,"loraStrength":float(args.get("loraStrength",1.0)) if lora_name else 0.0,"loraSha256":file_hash(scail_lora_dir/lora_name) if lora_name else None,"activatedLoras":[lora_name] if lora_name else [],"cache":cache,"cacheMultiplier":resolved["cache_multiplier"],"cacheStartStepPercent":20 if cache else 0,"seed":int(args.get("seed",42017)),"sourceTrimStartFrame":start_frame,"sourceTrimEndFrame":end_frame,"sourceTrimStartSeconds":clip_start_seconds,"sourceTrimDurationSeconds":clip_duration_seconds,"sourceFrames":clip_frames,"modelInputFrames":info["frames"],"tailPadFrames":info["frames"]-clip_frames,"qwenPreparationSeconds":qwen_seconds,"generationTimeSeconds":generation_seconds,"inferenceTimeSeconds":inference_seconds,"inferenceBackend":"isolated-wan2gp-cli","diagnostics":str(LOGS/job_id),"selectedGeneratedCandidate":selected_candidate,"generatedCandidates":generated_candidates,"output":str(raw),"outputSha256":file_hash(raw),"fps":source_info["fps"],"frames":clip_frames,"contentBlackFrameFraction":selected_candidate.get("blackFrameFraction",0)}
    meta.update({"exportMode":export_mode,"exportMaskSha256":approved_mask_hash,
        "compositeGeometry":{"generatedCrop":{"x":crop_x,"y":crop_y,"width":crop_w,"height":crop_h},
            "deliveredWidth":crop_w,"deliveredHeight":crop_h,"featherPixels":2,"outwardExpansionPixels":0}})
    metadata_path_for(raw).write_text(json.dumps(meta,indent=2),encoding="utf-8")
    spec=spec_path_for(raw)
    spec.write_text(f"SCAIL Studio\nModel: SCAIL-2 14B INT8\nPreset: {args.get('preset')}\nGeneration canvas: {width}x{height}\nDelivered dimensions: {crop_w}x{crop_h}\nSteps: {steps}; CFG {cfg:g}; shift {shift:g}; UniPC\nLoRA: {lora_name or 'None'}\nCache: {cache or 'Off'} ({resolved['cache_multiplier']:g}×; start {20 if cache else 0}%)\nSeed: {args.get('seed',42017)}\nSource/output frames: {clip_frames} at {source_info['fps']:.3f} fps\nModel temporal input: {info['frames']} frames ({info['frames']-clip_frames} tail frames padded, removed during export)\nQwen preparation: {format_duration(qwen_seconds)}\nGeneration time: {format_duration(generation_seconds)}\nGeneration output: {raw}\nUpscaling: {'None - not requested' if (args.get('creationChecklist') or {}).get('finishChoice')=='none' else 'Queued automatically' if args.get('autoUpscale') else 'Optional - not requested'}\n",encoding="utf-8")
    render_message="Render complete - raw video saved; optional finishing skipped" if (args.get("creationChecklist") or {}).get("finishChoice")=="none" else "SCAIL render saved; finishing continues" if args.get("autoUpscale") else "SCAIL render saved; optional finishing is available in Results"
    if not args.get("_standbySnapshot") and args.get("_sourceMediaRevision") and get_project(project_id)["media_revision"]!=args["_sourceMediaRevision"]:
        raise RuntimeError("The reference or video changed while SCAIL was rendering. The output was preserved as an attempt but was not attached to the new project inputs.")
    raw_artifact=register_output_artifact(project_id,job_id,"raw",raw)
    try:
        # Snapshot the selected source frame while the upload is still present;
        # source uploads expire independently from the durable rendered output.
        ensure_artifact_source_preview(raw_artifact)
    except Exception as exc:
        logger.warning("Could not cache source preview for render %s: %s",job_id,exc)
    current_project=get_project(project_id)
    if not args.get("_sourceMediaRevision") or current_project.get("media_revision")==args.get("_sourceMediaRevision"):
        with db() as conn: conn.execute("UPDATE projects SET raw_path=?,face_path=NULL,upscale_path=NULL,stage='rendered',progress=1,message=?,error='' WHERE id=?",(str(raw),render_message,project_id))


def run_face_and_upscale(job_id: str, project_id: str, face_model: str | None, source_face: bool, target_slot: int | None,args:dict[str,Any]|None=None) -> None:
    args=args or {};p=get_project(project_id);current=Path(args.get("_sourcePath") or p.get("raw_path") or "")
    face_target_mode=str(args.get("faceTargetMode") or "selected_actor")
    all_female=face_target_mode=="all_female"
    if face_target_mode not in {"selected_actor","all_female"}:
        raise RuntimeError("The requested FaceForge target mode is unsupported.")
    if all_female and (not face_model or source_face):
        raise RuntimeError("All-female FaceForge mode requires a saved FaceForge identity model.")
    if not current.is_file() or (args.get("_sourceSha256") and not secrets.compare_digest(file_hash(current),str(args["_sourceSha256"]))):
        raise RuntimeError("The selected raw output changed before finishing. Refresh Results and choose the current output again.")
    raw_origin=Path(args.get("_rawPath") or current)
    p["raw_path"]=str(raw_origin)
    if black_video_fraction(current)>=0.90:
        raise RuntimeError("Post-processing refused: the saved raw render is almost entirely black and cannot be repaired by FaceForge or upscaling.")
    face_started=None
    face_model_sha256=None
    if face_model or source_face:
        face_started=time.monotonic()
        if face_model and target_slot is None and not all_female: raise RuntimeError("Choose the generated person track before applying a saved FaceForge model")
        descriptor_value=str(args.get("_scanDescriptorPath") or "")
        descriptor=Path(descriptor_value) if descriptor_value else None
        if not all_female and (descriptor is None or not descriptor.is_file() or not args.get("_candidateId")
                or not secrets.compare_digest(file_hash(descriptor),str(args.get("_scanDescriptorSha256") or ""))):
            raise RuntimeError("The selected face scan is missing or changed. Detect faces again and choose the person before applying FaceForge.")
        if face_model:
            model_path=FACEFORGE_MODELS/face_model
            if not model_path.is_file(): raise RuntimeError("The selected FaceForge identity disappeared from its saved-face library; refresh the list and choose again")
            face_model_sha256=file_hash(model_path)
        event(job_id,"faceforge",.05,"Submitting all detected female faces to FaceForge PerformanceLab" if all_female else "Submitting selected target track to FaceForge PerformanceLab")
        import urllib.request
        assignments=[] if (source_face or all_female) else [{"slotId":int(target_slot),"modelName":face_model or ""}]
        reference_path=Path(args.get("_faceReferencePath") or p["reference_path"])
        if source_face and not reference_path.is_file(): raise RuntimeError("The reference photo saved with this render is unavailable for FaceForge")
        payload={"videoBase64":base64.b64encode(current.read_bytes()).decode("ascii"),"videoExtension":".mp4","originalFileName":current.name,"sourceName":"reference","sourceImageBase64":base64.b64encode(reference_path.read_bytes()).decode("ascii") if source_face else "","settings":{"sourceMode":"model" if face_model else "photo","faceModelName":face_model or "","personAssignments":assignments,"targetByReference":bool(source_face),"videoSwapAll":all_female,"genderFilter":"Female" if all_female else "Any gender","failIfNoSwaps":all_female,"videoTargetIndexes":str(target_slot if target_slot is not None else 0),"enableRestore":False,"videoBackend":"PNG Compatibility","outputName":f"{project_id}_faceforge_{job_id[:8]}"}}
        if not all_female:
            payload["settings"].update(studioScanPath=str(descriptor),studioScanSha256=args["_scanDescriptorSha256"],
                                       studioCandidateId=args["_candidateId"],studioCandidateIds=args.get("_candidateIds",[args["_candidateId"]]))
        req=urllib.request.Request(FACEFORGE+"/video-swap-async",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},method="POST")
        with urllib.request.urlopen(req,timeout=180) as r: response=json.loads(r.read())
        jid=response.get("jobId")
        if not jid: raise RuntimeError("FaceForge did not return a job ID: "+str(response))
        with db() as conn: conn.execute("INSERT INTO worker_handles(job_id,bridge_job_id) VALUES(?,?) ON CONFLICT(job_id) DO UPDATE SET bridge_job_id=excluded.bridge_job_id",(job_id,jid))
        if cancel_requested(job_id):
            try: request_faceforge_cancel(str(jid))
            finally: raise JobCancelled("Cancelled by you")
        while True:
            with urllib.request.urlopen(FACEFORGE+"/jobs/"+jid,timeout=60) as r: state=json.loads(r.read())
            progress=float(state.get("progressPercent",0) or 0)/100
            event(job_id,"faceforge",.05+.45*progress,str(state.get("progress") or state.get("state") or "FaceForge"))
            if state.get("state")=="done":
                result=Path(state.get("resultPath") or "")
                validate_faceforge_video(current,result)
                swapped=current.parent/f"{safe_delivery_name(p.get('name'))} - Face replacement - {job_id[:8]}.mp4"
                if swapped.exists() and not secrets.compare_digest(file_hash(swapped),file_hash(result)):
                    swapped=swapped.with_name(f"{swapped.stem} - {uuid.uuid4().hex[:8]}{swapped.suffix}")
                if not swapped.exists(): shutil.copy2(result,swapped)
                current=swapped
                with db() as conn: conn.execute("UPDATE projects SET face_path=? WHERE id=? AND raw_path=?",(str(swapped),project_id,str(raw_origin)))
                register_output_artifact(project_id,job_id,"face",swapped,str(args.get("_sourceArtifactId") or "") or None)
                break
            if state.get("state") in ("failed","canceled"): raise RuntimeError(state.get("error") or "FaceForge failed")
            time.sleep(4)
    face_seconds=time.monotonic()-face_started if face_started is not None else 0.0
    if not args.get("_upscale",True):
        if not (face_model or source_face): raise RuntimeError("Choose FaceForge or 2× upscaling before starting finishing.")
        meta_path=metadata_path_for(raw_origin)
        meta=json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        meta.update({"faceForgeModel":face_model,"faceForgeModelSha256":face_model_sha256,"faceForgeSourceReference":bool(source_face),"faceForgeTargetSlot":target_slot,"faceForgeTargetMode":face_target_mode,"faceForgeSeconds":face_seconds,"faceForgeOutput":str(current),"faceForgeOutputSha256":file_hash(current)})
        meta_path.write_text(json.dumps(meta,indent=2),encoding="utf-8")
        with db() as conn: conn.execute("UPDATE projects SET stage='complete',progress=1,message='FaceForge video saved',error='' WHERE id=? AND raw_path=?",(project_id,str(raw_origin)))
        return
    source_video=Path(args.get("_videoPath") or p["video_path"])
    if args.get("_videoSha256") and (not source_video.is_file() or not secrets.compare_digest(file_hash(source_video),str(args["_videoSha256"]))):
        raise RuntimeError("The source video saved with this render changed. Its audio cannot be verified for this finishing job.")
    upscale_started=time.monotonic()
    event(job_id,"upscaling",.52,"Starting AI Upscaler Next full-frame 2× processing")
    raw_dimensions=media_info(current)
    display_name=safe_delivery_name(p.get("name"))
    output=current.parent/f"{display_name} - Upscaled 2x - {raw_dimensions['width']*2}x{raw_dimensions['height']*2} - {job_id[:8]}.mp4"
    command=[str(UPSCALE_PY),str(UPSCALE_WORKER),"--input",str(current),"--output",str(output),"--scale","2","--face-strength","0.25","--temporal-smooth","0.1","--preset","Best Quality","--require-cuda"]
    check_job_cancelled(job_id)
    proc=subprocess.Popen(command,cwd=str(UPSCALE_ROOT),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace",creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    register_worker_process(job_id,proc)
    attempt=LOGS/job_id;attempt.mkdir(parents=True,exist_ok=True)
    (attempt/"process.json").write_text(json.dumps({"pid":proc.pid,"command":command,"started":time.time()},indent=2),encoding="utf-8")
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            if cancel_requested(job_id):
                stop_worker_process(proc)
                raise JobCancelled("Cancelled by you")
            if line.strip(): event(job_id,"upscaling",.53,line.strip()[-500:])
        code=proc.wait()
    finally:
        unregister_worker_process(job_id,proc)
    if cancel_requested(job_id): raise JobCancelled("Cancelled by you")
    if code or not output.is_file(): raise RuntimeError(f"AI Upscaler Next failed (exit {code})")
    upscale_seconds=time.monotonic()-upscale_started
    meta_path=metadata_path_for(p["raw_path"])
    meta=json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    if face_model or source_face:
        meta.update({"faceForgeModel":face_model,"faceForgeModelSha256":face_model_sha256,"faceForgeSourceReference":bool(source_face),"faceForgeTargetSlot":target_slot,"faceForgeSeconds":face_seconds})
    elif args.get("_inputArtifactId") and args.get("_inputArtifactId")!=args.get("_sourceArtifactId"):
        face_seconds=float(meta.get("faceForgeSeconds",0) or 0)
    meta.update({"upscaleSeconds":upscale_seconds,"upscaleOutput":str(output),"upscaleOutputSha256":file_hash(output),"upscaleInputArtifactId":args.get("_inputArtifactId") or args.get("_sourceArtifactId")})
    generation_seconds=float(meta.get("generationTimeSeconds",0)); qwen_seconds=float(meta.get("qwenPreparationSeconds",0)); total_seconds=qwen_seconds+generation_seconds+face_seconds+upscale_seconds
    meta["totalProcessingSeconds"]=total_seconds
    meta_path.write_text(json.dumps(meta,indent=2),encoding="utf-8")
    raw_info=media_info(current); up_info=media_info(output); source_info=media_info(source_video)
    if (up_info["width"],up_info["height"]) != (raw_info["width"]*2,raw_info["height"]*2):
        raise RuntimeError(f"Upscaler dimensions mismatch: expected {raw_info['width']*2}x{raw_info['height']*2}, got {up_info['width']}x{up_info['height']}")
    if up_info["frames"] != raw_info["frames"] or abs((up_info.get("nominal_fps") or up_info["fps"])-(raw_info.get("nominal_fps") or raw_info["fps"]))>0.01:
        raise RuntimeError(f"Upscaler timing mismatch: input {raw_info['frames']} frames at {raw_info['fps']:.3f} fps; output {up_info['frames']} at {up_info['fps']:.3f}")
    if source_info["has_audio"] and not up_info["has_audio"]:
        raise RuntimeError("Upscaled output is missing the source audio track")
    def fmt_duration(value: float) -> str:
        total=max(0,int(round(value))); hours,rem=divmod(total,3600); minutes,seconds=divmod(rem,60)
        return (f"{hours}h " if hours else "")+(f"{minutes}m " if hours or minutes else "")+f"{seconds}s"
    spec=spec_path_for(p["raw_path"])
    reference_note="original photo used" if meta.get("guideChoice")=="original" else "Qwen guide used"
    cache_name=str(meta.get("cache") or "Off")
    if cache_name=="tea": cache_name=f"TeaCache {float(meta.get('cacheMultiplier') or 1.5):g}x (start {meta.get('cacheStartStepPercent',20)}%)"
    elif cache_name=="mag": cache_name=f"MagCache {float(meta.get('cacheMultiplier') or 1.5):g}x (start {meta.get('cacheStartStepPercent',20)}%)"
    inference_seconds=float(meta.get("inferenceTimeSeconds",0) or 0)
    spec.write_text(f"SCAIL Studio\nModel: SCAIL-2 14B INT8\nPreset: {meta.get('preset','unknown')}\nReference route: {reference_note}\nGeneration canvas: {meta.get('generationCanvas','unknown')}\nDelivered raw dimensions: {raw_info['width']}x{raw_info['height']}\nUpscaled dimensions: {up_info['width']}x{up_info['height']}\nSteps: {meta.get('steps','unknown')}; CFG {meta.get('cfg','?')}; shift {meta.get('shift','?')}; UniPC\nLoRA: {meta.get('lora') or 'None'}\nCache: {cache_name}\nSeed: {meta.get('seed','unknown')}\nFrames: {up_info['frames']} at {up_info['fps']:.3f} fps\nAudio retained: {up_info['has_audio']}\nQwen prep: {fmt_duration(qwen_seconds)}\nGeneration (full render stage): {fmt_duration(generation_seconds)}\nModel inference: {fmt_duration(inference_seconds)}\nFaceForge: {fmt_duration(face_seconds)} ({face_model or ('reference photo' if source_face else 'off')})\nUpscaling: {fmt_duration(upscale_seconds)}\nTotal processing: {fmt_duration(total_seconds)}\nRaw output: {p['raw_path']}\nUpscaled output: {output}\n",encoding="utf-8")
    with db() as conn: conn.execute("UPDATE projects SET upscale_path=?,stage='complete',progress=1,message='Render and upscale complete' WHERE id=? AND raw_path=?",(str(output),project_id,str(raw_origin)))
    register_output_artifact(project_id,job_id,"upscaled",output,str(args.get("_sourceArtifactId") or "") or None)


async def execute_job(job_id: str) -> None:
    with db() as conn:
        row=conn.execute("SELECT project_id,kind,settings FROM jobs WHERE id=?",(job_id,)).fetchone()
        project=conn.execute("SELECT reference_path,video_path FROM projects WHERE id=?",(row["project_id"],)).fetchone() if row else None
    if row is None: return
    try:
        saved=json.loads(row["settings"] or "{}")
        kind=str(row["kind"])
        fields={"qwen":("reference_path","video_path"),"render":("reference_path","video_path"),
                "track":("video_path",),"mask_preview":("video_path",),"finish":("video_path",)}.get(kind,())
        media_paths=[project[field] for field in fields if project and project[field]]
        def collect(value: Any) -> None:
            if isinstance(value,dict):
                for item in value.values(): collect(item)
            elif isinstance(value,(list,tuple)):
                for item in value: collect(item)
            elif isinstance(value,str) and value.lower().endswith(".scailenc") and is_encrypted(value):
                media_paths.append(value)
        collect(saved)
        with materialize_media_paths(media_paths):
            await _execute_job_impl(job_id)
    except Exception as exc:
        detail=f"Private media could not be opened for this task: {exc}\n{traceback.format_exc()[-4000:]}"
        (LOGS/f"{job_id}.log").write_text(detail,encoding="utf-8")
        concise=f"Private media could not be opened. Keep this Windows account signed in and verify the encrypted input is intact. Details: {exc}"
        with db() as conn:
            conn.execute("UPDATE jobs SET status='failed',ended=?,stage='failed',message=?,error=? WHERE id=? AND status IN ('queued','running')",(time.time(),concise,concise,job_id))


async def _execute_job_impl(job_id: str) -> None:
    with db() as conn: row=conn.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
    if row is None: return
    if row["status"] != "queued": return
    project_id=row["project_id"]; kind=row["kind"]; args=resolve_media_settings(json.loads(row["settings"] or "{}"))
    with db() as conn:
        claimed=conn.execute("UPDATE jobs SET status='running',started=?,error='' WHERE id=? AND status='queued'",(time.time(),job_id))
        if claimed.rowcount!=1: return
    try:
        check_job_cancelled(job_id)
        event(job_id,"starting",0.02,f"Starting {kind} stage")
        worker_result=None
        if kind=="qwen": await asyncio.to_thread(run_qwen,job_id,project_id,args)
        elif kind=="reference_prepare": await asyncio.to_thread(run_reference_prepare,job_id,project_id,args)
        elif kind=="track": await asyncio.to_thread(run_tracking,job_id,project_id,args)
        elif kind=="mask_preview": worker_result=await asyncio.to_thread(run_mask_preview,job_id,project_id,int(args["frame"]),args)
        elif kind=="render": await asyncio.to_thread(run_wan,job_id,project_id,args)
        elif kind=="finish": await asyncio.to_thread(run_face_and_upscale,job_id,project_id,args.get("faceModel"),bool(args.get("sourceFace")),args.get("targetSlot"),args)
        elif kind=="face_scan":
            event(job_id,"detecting",.05,"Detecting faces in the selected render")
            result=await asyncio.to_thread(_perform_face_targets,project_id,args.get("_sourceArtifactId"),args.get("_sourceSha256"),TOKEN,job_id)
            args["_faceScanId"]=result["scanId"]
            with db() as conn: conn.execute("UPDATE jobs SET settings=? WHERE id=?",(_canonical_settings(args),job_id))
            event(job_id,"review",.95,f"Found {len(result.get('people',[]))} face candidates. Review them in Results.")
        else: raise RuntimeError("Unknown job kind: "+kind)
        check_job_cancelled(job_id)
        # Do not mark a stage complete just because its worker returned. Require
        # the durable artifact and its basic media contract before handoff.
        completed_project=get_project(project_id)
        if kind=="qwen":
            artifact=Path(completed_project.get("guide_path") or "")
            if not artifact.is_file(): raise RuntimeError("Qwen worker returned without saving an approved-guide candidate")
            from PIL import Image
            with Image.open(artifact) as image:
                control=media_info(Path(completed_project["control_path"]))
                if image.size!=(control["width"],control["height"]):
                    raise RuntimeError(f"Qwen guide dimensions {image.size} do not match canvas {control['width']}x{control['height']}")
        elif kind=="reference_prepare":
            artifact=get_prepared_reference(str(args.get("_artifactId","")),project_id)
            for field,digest_field in (("image_path","image_sha256"),("mask_path","mask_sha256")):
                path=Path(artifact.get(field) or "")
                if artifact.get("status")!="ready" or not path.is_file() or not secrets.compare_digest(file_hash(path),str(artifact.get(digest_field) or "")):
                    raise RuntimeError("Prepared reference did not pass its image/mask integrity check. Rebuild it before approval.")
        elif kind=="track":
            artifact=Path(completed_project.get("mask_path") or "")
            if not artifact.is_file(): raise RuntimeError("Tracking worker returned without saving a mask")
            mask_info=media_info(artifact)
            # Older queued tracking jobs did not persist their selected-control
            # path/count. Their control video was the full-source project input.
            track_control=Path(args.get("_trackControlPath") or args.get("_videoPath") or completed_project.get("video_path") or completed_project.get("control_path") or "")
            control_info=media_info(track_control) if track_control.is_file() else None
            expected_count=int(args.get("_trackFrameCount",0) or (control_info["frames"] if control_info else 0))
            if (control_info is None or mask_info["frames"]!=expected_count or control_info["frames"]!=expected_count
                    or (mask_info["width"],mask_info["height"])!=(control_info["width"],control_info["height"])):
                got_control=control_info["frames"] if control_info else 0
                raise RuntimeError(f"SAM3 mask did not match the selected {expected_count}-frame clip: mask {mask_info['frames']} frames; input {got_control} frames")
        elif kind=="mask_preview":
            artifact=mask_preview_artifact_for_job(project_id,int(args["frame"]),job_id,
                args.get("_videoRevision"),args.get("_pointRevision"),args.get("_sourceMediaRevision"))
            latest=get_project(project_id)
            if (latest.get("video_revision")!=args.get("_videoRevision")
                    or latest.get("media_revision")!=args.get("_sourceMediaRevision")
                    or latest.get("mask_points")!=args.get("_maskPointsSnapshot")):
                raise RuntimeError("This preview finished for an earlier video or point selection. The saved current selection is unchanged; preview this frame again.")
        elif kind=="render":
            artifact=Path(resolve_latest_output_artifact(project_id,"raw",job_id)["path"])
            if not artifact.is_file(): raise RuntimeError("SCAIL worker returned without saving a raw render for this job")
        elif kind=="finish":
            output_kind="upscaled" if args.get("_upscale",True) else "face"
            artifact=Path(resolve_latest_output_artifact(project_id,output_kind,job_id)["path"])
            if not artifact.is_file(): raise RuntimeError(f"Postprocessing worker returned without saving its {output_kind} output for this job")
        completion_message="Complete"
        if kind=="mask_preview": completion_message=str((worker_result or {}).get("message") or "Mask preview ready. Review it before building the full mask.")
        with db() as conn: conn.execute("UPDATE jobs SET status='complete',ended=?,progress=1,stage='complete',message=? WHERE id=?",(time.time(),completion_message,job_id))
        if kind=="render" and args.get("autoUpscale") and not (args.get("faceModel") or args.get("sourceFace")):
            try:
                raw_artifact=resolve_latest_output_artifact(project_id,"raw",job_id)
                put_job(project_id,"finish",{"sourceFace":False,"faceModel":None,"_sourceArtifactId":raw_artifact["id"],"_sourcePath":raw_artifact["path"],"_sourceSha256":raw_artifact["sha256"],"_renderJobId":job_id},"auto-upscale-"+job_id)
            except Exception as finish_error:
                event(job_id,"complete",1,f"Render saved. Automatic upscaling could not be queued: {finish_error}. Use Upscale in Results.")
        elif kind=="render" and args.get("orchestratedFinishing") and (args.get("faceModel") or args.get("sourceFace")):
            try:
                if args.get("faceTargetMode") == "all_female":
                    finish_id=queue_all_female_face_finish(job_id)
                    event(job_id,"complete",1,f"Render saved. All-female FaceForge finish queued ({finish_id}).")
                else:
                    raw_artifact=resolve_latest_output_artifact(project_id,"raw",job_id)
                    put_job(project_id,"face_scan",{"_sourceArtifactId":raw_artifact["id"],"_sourceSha256":raw_artifact["sha256"],"_renderJobId":job_id},"auto-face-scan-"+job_id)
            except Exception as scan_error:
                event(job_id,"complete",1,f"Render saved. FaceForge finishing could not be queued: {scan_error}.")
        elif kind=="face_scan" and args.get("_renderJobId"):
            try:
                auto_finish=await asyncio.to_thread(queue_unambiguous_face_finish,job_id)
                event(job_id,"complete",1,"One consistent face was found; FaceForge is queued." if auto_finish else "Face detection is ready. Choose the person in Results.")
            except Exception as finish_error:
                event(job_id,"complete",1,f"Face detection is ready. Choose the person in Results; automatic finishing could not be queued: {finish_error}")
    except JobCancelled:
        with db() as conn:
            conn.execute("UPDATE jobs SET status='canceled',ended=?,stage='canceled',message='Cancelled by you',error='' WHERE id=?",(time.time(),job_id))
            conn.execute("UPDATE projects SET stage='canceled',message='Job cancelled by you',error='' WHERE id=? AND NOT EXISTS(SELECT 1 FROM jobs WHERE project_id=? AND status IN ('queued','running') AND id<>?)",(project_id,project_id,job_id))
    except Exception as exc:
        detail=f"{exc}\n{traceback.format_exc()[-4000:]}"
        diagnostic = LOGS / f"{job_id}.log"
        diagnostic.write_text(detail, encoding="utf-8")
        concise = friendly_job_error(str(exc))
        with db() as conn:
            conn.execute("UPDATE jobs SET status='failed',ended=?,stage='failed',message=?,error=? WHERE id=?",(time.time(),concise,concise,job_id))
            if kind=="reference_prepare":
                conn.execute("UPDATE prepared_references SET status='failed',error=? WHERE id=?",(concise,str(args.get("_artifactId") or "")))
            if kind!="track":
                conn.execute("UPDATE projects SET stage='failed',message=?,error=? WHERE id=? AND NOT EXISTS(SELECT 1 FROM jobs WHERE project_id=? AND status IN ('queued','running') AND id<>?)",(concise,concise,project_id,project_id,job_id))
        if kind=="track": clear_mask_after_tracking_failure(project_id,concise)


def interrupted_process_present(job_id: str) -> bool | None:
    try:
        import psutil
        for process in psutil.process_iter(["cmdline"]):
            command=" ".join(process.info.get("cmdline") or [])
            if job_id[:8] in command and ("wgp.py" in command or "worker_upscale_video.py" in command or "worker_video_faceforge.py" in command): return True
        return False
    except Exception:
        return None


def interrupted_qwen_worker(job_id: str) -> str:
    """Check the tagged, isolated Qwen server; clean it up only after its queue is idle."""
    metadata=WANGP/"reference_studio"/"worker"/"owned-server.json"
    if not metadata.is_file():
        try:
            import psutil
            base=(WANGP/"reference_studio"/"worker").as_posix().lower()
            for candidate in psutil.process_iter(["cmdline"]):
                argv=[str(value).replace("\\","/").lower() for value in (candidate.info.get("cmdline") or [])]
                if base in argv and any(value.endswith("/comfyui/main.py") for value in argv): return "unknown"
            return "stopped"
        except Exception: return "unknown"
    try:
        import psutil, urllib.request, urllib.parse
        saved=json.loads(metadata.read_text(encoding="utf-8"))
        if saved.get("session")!=job_id: return "unknown"
        try: process=psutil.Process(int(saved["pid"]))
        except psutil.NoSuchProcess:
            metadata.unlink(missing_ok=True)
            return "stopped"
        argv=[str(value).replace("\\","/").lower() for value in process.cmdline()]
        base=(WANGP/"reference_studio"/"worker").as_posix().lower()
        if abs(process.create_time()-float(saved["created"]))>=1 or base not in argv or not any(value.endswith("/comfyui/main.py") for value in argv): return "unknown"
        parsed=urllib.parse.urlparse(str(saved.get("url") or ""))
        if parsed.scheme!="http" or parsed.hostname!="127.0.0.1" or not parsed.port: return "unknown"
        owned=[process,*process.children(recursive=True)]
        listening=any(connection.status==psutil.CONN_LISTEN and connection.laddr.port==parsed.port for item in owned for connection in item.net_connections(kind="tcp"))
        if not listening: return "running"
        with urllib.request.urlopen(saved["url"]+"/queue",timeout=5) as response: queue_state=json.loads(response.read())
        if "queue_running" not in queue_state or "queue_pending" not in queue_state: return "unknown"
        if queue_state["queue_running"] or queue_state["queue_pending"]: return "running"
        # Recheck process identity after the queue query before touching it.
        if abs(process.create_time()-float(saved["created"]))>=1: return "unknown"
        for item in reversed(owned):
            try: item.terminate()
            except psutil.NoSuchProcess: pass
        _,alive=psutil.wait_procs(owned,timeout=10)
        if alive: return "unknown"
        metadata.unlink(missing_ok=True)
        return "stopped"
    except Exception:
        logger.exception("Cannot verify interrupted Qwen worker for job %s",job_id)
        return "unknown"


def _reconcile_interrupted_job(job_id: str) -> str:
    """Inspect durable output and tracked worker identity; never rerun a job here."""
    with db() as conn: row=conn.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
    if row is None: raise HTTPException(404,"Job not found")
    if row["status"]!="interrupted": return str(row["status"])
    try: args=json.loads(row["settings"] or "{}")
    except (TypeError,ValueError,json.JSONDecodeError): args={}
    kind=str(row["kind"])
    if kind=="qwen":
        worker_state=interrupted_qwen_worker(job_id)
        if worker_state!="stopped": return worker_state
        project=get_project(str(row["project_id"]))
        guide_value=str(project.get("guide_path") or "")
        guide=Path(guide_value) if guide_value else None
        try:
            guide_meta=json.loads(guide.with_suffix(".json").read_text(encoding="utf-8")) if guide and guide.is_file() else {}
            if guide and guide_meta.get("job_id")==job_id and secrets.compare_digest(file_hash(guide),str(guide_meta.get("output_sha256") or "")):
                with db() as conn: conn.execute("UPDATE jobs SET status='complete',ended=?,progress=1,stage='complete',message='Saved Qwen guide recovered after companion restart',error='' WHERE id=? AND status='interrupted'",(time.time(),job_id))
                return "complete"
        except (OSError,ValueError,json.JSONDecodeError): pass
        message="The isolated Qwen worker stopped after the PC restarted. Its secure session ended; generate the reference again."
        with db() as conn: conn.execute("UPDATE jobs SET status='failed',ended=?,stage='interrupted',message=?,error=? WHERE id=? AND status='interrupted'",(time.time(),message,message,job_id))
        return "failed"
    if kind in ("track","mask_preview","reference_prepare"):
        # These SAM3 operations execute in the companion process itself, so
        # their Python worker ended with the old process. Do not restart them.
        message="The PC restarted while preparing this mask or reference. The previous attempt stopped; start this step again."
        with db() as conn:
            conn.execute("UPDATE jobs SET status='failed',ended=?,stage='interrupted',message=?,error=? WHERE id=? AND status='interrupted'",(time.time(),message,message,job_id))
            if kind=="reference_prepare": conn.execute("UPDATE prepared_references SET status='failed',error=? WHERE id=? AND status IN ('queued','running')",(message,str(args.get("_artifactId") or "")))
        return "failed"
    if kind=="face_scan":
        with db() as conn: scan=conn.execute("SELECT * FROM face_scans WHERE job_id=? AND project_id=? ORDER BY created DESC LIMIT 1",(job_id,row["project_id"])).fetchone()
        if not scan:
            try:
                bridge=lookup_bridge_face_scan(job_id)
                if not bridge: return "unknown"
                if bridge.get("state") in ("queued","running"): return "running"
                if bridge.get("state") in ("failed","canceled"):
                    message="The previous face-detection worker stopped. Open Results to detect faces again."
                    with db() as conn: conn.execute("UPDATE jobs SET status='failed',ended=?,stage='interrupted',message=?,error=? WHERE id=? AND status='interrupted'",(time.time(),message,message,job_id))
                    return "failed"
                if bridge.get("state")!="done": return "unknown"
                _perform_face_targets(str(row["project_id"]),args.get("_sourceArtifactId"),args.get("_sourceSha256"),TOKEN,job_id)
                with db() as conn: scan=conn.execute("SELECT * FROM face_scans WHERE job_id=? AND project_id=? ORDER BY created DESC LIMIT 1",(job_id,row["project_id"])).fetchone()
                if not scan: return "unknown"
            except Exception:
                logger.exception("Cannot recover face detection for job %s",job_id)
                return "unknown"
        descriptor=project_dir(str(row["project_id"]))/"face-scans"/f"{scan['id']}.json"
        if (scan["raw_artifact_id"]!=args.get("_sourceArtifactId") or scan["raw_sha256"]!=args.get("_sourceSha256")
                or not descriptor.is_file() or not scan["descriptor_sha256"] or not secrets.compare_digest(file_hash(descriptor),str(scan["descriptor_sha256"]))): return "unknown"
        args["_faceScanId"]=str(scan["id"])
        with db() as conn: conn.execute("UPDATE jobs SET status='complete',ended=?,progress=1,stage='complete',message='Saved face detection recovered after companion restart',error='',settings=? WHERE id=? AND status='interrupted'",(time.time(),_canonical_settings(args),job_id))
        if args.get("_renderJobId"):
            try: queue_unambiguous_face_finish(job_id)
            except Exception: logger.exception("Could not queue finishing after recovered scan %s",job_id)
        return "complete"
    artifact_kind="raw" if kind=="render" else ("upscaled" if args.get("_upscale",True) else "face") if kind=="finish" else ""
    if artifact_kind:
        try:
            resolve_latest_output_artifact(str(row["project_id"]),artifact_kind,job_id)
            with db() as conn: conn.execute("UPDATE jobs SET status='complete',ended=?,progress=1,stage='complete',message='Saved output recovered after companion restart',error='' WHERE id=? AND status='interrupted'",(time.time(),job_id))
            return "complete"
        except HTTPException: pass
    if kind=="finish" and (args.get("faceModel") or args.get("sourceFace")):
        try:
            with db() as conn: handle=conn.execute("SELECT bridge_job_id FROM worker_handles WHERE job_id=?",(job_id,)).fetchone()
            if not handle or not handle["bridge_job_id"]: return "unknown"
            import urllib.request
            with urllib.request.urlopen(FACEFORGE+"/jobs/"+str(handle["bridge_job_id"]),timeout=5) as response: bridge=json.loads(response.read())
            if bridge.get("state") in ("queued","running"): return "running"
            if bridge.get("state") not in ("done","failed","canceled"): return "unknown"
            if bridge.get("state")=="done":
                try: face=resolve_latest_output_artifact(str(row["project_id"]),"face",job_id)
                except HTTPException:
                    bridge_path=Path(str(bridge.get("resultPath") or ""))
                    raw_path=Path(str(args.get("_rawPath") or args.get("_sourcePath") or ""))
                    if not bridge_path.is_file() or not raw_path.is_file(): return "unknown"
                    if args.get("_sourceSha256") and not secrets.compare_digest(file_hash(raw_path),str(args["_sourceSha256"])): return "unknown"
                    try: validate_faceforge_video(raw_path,bridge_path)
                    except RuntimeError as exc:
                        message=f"Recovered FaceForge output failed validation: {exc}"
                        with db() as conn: conn.execute("UPDATE jobs SET status='failed',ended=?,stage='interrupted',message=?,error=? WHERE id=? AND status='interrupted'",(time.time(),message,message,job_id))
                        return "failed"
                    project=get_project(str(row["project_id"]))
                    destination=raw_path.parent/f"{safe_delivery_name(project.get('name'))} - Face replacement - {job_id[:8]}.mp4"
                    if destination.exists() and not secrets.compare_digest(file_hash(destination),file_hash(bridge_path)):
                        destination=destination.with_name(destination.stem+" - recovered "+uuid.uuid4().hex[:8]+destination.suffix)
                    if not destination.exists(): shutil.copy2(bridge_path,destination)
                    face=register_output_artifact(str(row["project_id"]),job_id,"face",destination,str(args.get("_sourceArtifactId") or "") or None)
                    with db() as conn: conn.execute("UPDATE projects SET face_path=? WHERE id=? AND raw_path=?",(str(destination),row["project_id"],str(raw_path)))
                if not args.get("_upscale",True):
                    with db() as conn: conn.execute("UPDATE jobs SET status='complete',ended=?,progress=1,stage='complete',message='FaceForge video recovered after companion restart',error='' WHERE id=? AND status='interrupted'",(time.time(),job_id))
                    return "complete"
                if not (LOGS/job_id/"process.json").is_file():
                    worker_active=interrupted_process_present(job_id)
                    if worker_active is None: return "unknown"
                    if worker_active: return "running"
                    message="FaceForge video was recovered. The 2× upscale did not start; retry the upscale from Results."
                    with db() as conn: conn.execute("UPDATE jobs SET status='failed',ended=?,stage='interrupted',message=?,error=? WHERE id=? AND status='interrupted'",(time.time(),message,message,job_id))
                    return "failed"
            elif not (LOGS/job_id/"process.json").is_file():
                message="The FaceForge worker stopped after the companion restarted. Review the job and retry if needed."
                with db() as conn: conn.execute("UPDATE jobs SET status='failed',ended=?,stage='interrupted',message=?,error=? WHERE id=? AND status='interrupted'",(time.time(),message,message,job_id))
                return "failed"
        except Exception:
            logger.exception("Cannot verify interrupted FaceForge worker for job %s",job_id)
            return "unknown"
    marker=LOGS/job_id/"process.json"
    if kind not in ("render","finish") or not marker.is_file():
        return "unknown"
    try:
        import psutil
        process_info=json.loads(marker.read_text(encoding="utf-8"))
        pid=int(process_info["pid"]);started=float(process_info["started"])
        if psutil.pid_exists(pid):
            process=psutil.Process(pid)
            if abs(process.create_time()-started)<10 and process.is_running(): return "running"
        worker_marker=job_id if kind=="render" else job_id[:8]
        for process in psutil.process_iter(["cmdline"]):
            command=" ".join(process.info.get("cmdline") or [])
            if worker_marker in command and ("wgp.py" in command or "worker_upscale_video.py" in command or "worker_video_faceforge.py" in command): return "running"
    except Exception:
        logger.exception("Cannot verify interrupted worker for job %s",job_id)
        return "unknown"
    message="The worker stopped after the companion restarted. The attempt is preserved; review the output and retry the missing stage from Jobs or Results."
    with db() as conn: conn.execute("UPDATE jobs SET status='failed',ended=?,stage='interrupted',message=?,error=? WHERE id=? AND status='interrupted'",(time.time(),message,message,job_id))
    return "failed"


def reconcile_interrupted_job(job_id: str) -> str:
    with _recovery_lock:
        return _reconcile_interrupted_job(job_id)


async def interrupted_job_monitor() -> None:
    while True:
        with db() as conn: rows=conn.execute("SELECT id FROM jobs WHERE status='interrupted'").fetchall()
        for row in rows:
            try: await asyncio.to_thread(reconcile_interrupted_job,str(row["id"]))
            except Exception: logger.exception("Could not reconcile interrupted job %s",row["id"])
        await asyncio.sleep(5)


async def queue_worker() -> None:
    while True:
        jid=await _queue.get()
        try:
            while True:
                with db() as conn: recovery=conn.execute("SELECT 1 FROM jobs WHERE status='interrupted' LIMIT 1").fetchone()
                if not recovery: break
                await asyncio.sleep(2)
            async with _worker_lock:
                with prevent_system_sleep():
                    await execute_job(jid)
        finally: _queue.task_done()


def migrate_legacy_project_uploads() -> None:
    """Encrypt legacy clear-text phone uploads without disturbing active work."""
    with db() as conn:
        if conn.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
            return
        rows=conn.execute("SELECT id,reference_path,video_path FROM projects").fetchall()
    for row in rows:
        pid=str(row["id"])
        for role,field in (("reference","reference_path"),("video","video_path")):
            value=row[field]
            if not value:
                continue
            source=Path(value)
            if is_encrypted(source) or not source.is_file():
                continue
            try:
                source.resolve().relative_to(project_dir(pid).resolve())
            except ValueError:
                logger.warning("Skipping legacy media outside project storage for %s",pid)
                continue
            old_project=get_project(pid)
            digest=file_hash(source)
            encrypted=project_dir(pid)/"inputs"/f"{role}-{digest}{source.suffix.lower()}.scailenc"
            try:
                if not encrypted.is_file():
                    encrypt_file(source,encrypted)
                with materialize_media_paths([encrypted]) as mapping:
                    if file_hash(Path(mapping[_path_key(encrypted)]))!=digest:
                        raise RuntimeError("encrypted copy did not match the original SHA-256")
                with db() as conn:
                    current=conn.execute("SELECT settings FROM projects WHERE id=?",(pid,)).fetchone()
                    settings=json.loads(current["settings"] or "{}") if current else {}
                    settings.setdefault("_mediaRevisionOverride",old_project["media_revision"])
                    settings.setdefault("_videoRevisionOverride",old_project["video_revision"])
                    changed=conn.execute(f"UPDATE projects SET {field}=?,settings=? WHERE id=? AND {field}=? AND NOT EXISTS (SELECT 1 FROM jobs WHERE project_id=? AND status IN ('queued','running'))",
                        (str(encrypted),json.dumps(settings),pid,value,pid)).rowcount
                if changed:
                    source.unlink(missing_ok=True)
            except Exception:
                logger.exception("Could not migrate legacy %s upload for project %s",role,pid)


@app.on_event("startup")
async def startup():
    global _worker_started, _queue_loop
    init_db()
    migrate_legacy_project_uploads()
    _queue_loop=asyncio.get_running_loop()
    if not _worker_started:
        asyncio.create_task(interrupted_job_monitor());asyncio.create_task(queue_worker()); _worker_started=True
        with db() as conn: pending=conn.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY created").fetchall()
        for row in pending: _queue.put_nowait(row["id"])
        # A crash can occur after the render is committed but before its scan is
        # queued. Recover only explicitly orchestrated renders from new clients.
        with db() as conn: completed=conn.execute("SELECT id,project_id,settings FROM jobs WHERE kind='render' AND status='complete'").fetchall()
        for row in completed:
            try:
                settings=json.loads(row["settings"] or "{}")
                if not settings.get("orchestratedFinishing") or not (settings.get("faceModel") or settings.get("sourceFace")): continue
                raw=resolve_latest_output_artifact(str(row["project_id"]),"raw",str(row["id"]))
                if settings.get("faceTargetMode") == "all_female":
                    with db() as conn:
                        finished=conn.execute("SELECT 1 FROM output_artifacts WHERE project_id=? AND source_artifact_id=? AND kind='face' LIMIT 1",(row["project_id"],raw["id"])).fetchone()
                    if not finished: queue_all_female_face_finish(str(row["id"]))
                    continue
                with db() as conn:
                    already=conn.execute("SELECT 1 FROM face_scans WHERE project_id=? AND raw_artifact_id=? LIMIT 1",(row["project_id"],raw["id"])).fetchone()
                    finished=conn.execute("SELECT 1 FROM output_artifacts WHERE project_id=? AND source_artifact_id=? AND kind='face' LIMIT 1",(row["project_id"],raw["id"])).fetchone()
                if not already and not finished:
                    put_job(str(row["project_id"]),"face_scan",{"_sourceArtifactId":raw["id"],"_sourceSha256":raw["sha256"],"_renderJobId":row["id"]},"auto-face-scan-"+str(row["id"]))
            except Exception:
                logger.exception("Could not restore face detection for render %s",row["id"])
        with db() as conn: scans=conn.execute("SELECT id FROM jobs WHERE kind='face_scan' AND status='complete'").fetchall()
        for row in scans:
            try: await asyncio.to_thread(queue_unambiguous_face_finish,str(row["id"]))
            except Exception: logger.exception("Could not restore automatic finishing after face scan %s",row["id"])


@app.post("/api/v1/jobs/{job_id}/cancel")
def cancel_job(job_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        row=conn.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
        if row is None: raise HTTPException(404,"Job not found")
        if row["status"] in ("complete","failed","canceled","interrupted"):
            raise HTTPException(409,f"This job is already {row['status']} and cannot be cancelled")
        if row["status"]=="queued":
            conn.execute("UPDATE jobs SET status='canceled',ended=?,stage='canceled',message='Cancelled before dispatch',error='' WHERE id=?",(time.time(),job_id))
            conn.execute("UPDATE projects SET stage='canceled',message='Job cancelled before it started',error='' WHERE id=? AND NOT EXISTS(SELECT 1 FROM jobs WHERE project_id=? AND status IN ('queued','running') AND id<>?)",(row["project_id"],row["project_id"],job_id))
            return {"ok":True,"jobId":job_id,"status":"canceled","message":"Cancelled before it started."}
        changed=conn.execute("UPDATE jobs SET cancel_requested=1,stage='cancelling',message='Cancellation requested · stopping this job' WHERE id=? AND status='running'",(job_id,))
        if changed.rowcount!=1: raise HTTPException(409,"This job already finished before cancellation could be applied")
        handle=conn.execute("SELECT bridge_job_id FROM worker_handles WHERE job_id=?",(job_id,)).fetchone()
    with _worker_process_lock: process=_worker_processes.get(job_id)
    if process is not None: stop_worker_process(process)
    if handle and handle["bridge_job_id"]:
        try:
            request_faceforge_cancel(str(handle["bridge_job_id"]))
        except Exception: logger.exception("Could not forward cancel to FaceForge for job %s",job_id)
    return {"ok":True,"jobId":job_id,"status":"cancelling","message":"Cancellation requested. The current worker is stopping; this card will change to Cancelled when it exits."}


@app.post("/api/v1/jobs/{job_id}/reconcile")
def check_interrupted_job(job_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    outcome=reconcile_interrupted_job(job_id)
    messages={"running":"The previous worker is still running. The queue will continue when it stops.",
              "unknown":"The PC cannot yet confirm that the previous worker has stopped. The queue remains paused; check the PC diagnostic log and worker before retrying.",
              "complete":"The saved output was recovered.","failed":"The previous worker stopped. The attempt is preserved; retry the missing stage if needed."}
    return {"ok":True,"jobId":job_id,"status":outcome,"message":messages.get(outcome,"Job status is current.")}


@app.post("/api/v1/jobs/{job_id}/retry")
def retry_job(job_id: str,request: Request,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        row=conn.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
        if row is None: raise HTTPException(404,"Job not found")
        if row["status"] not in ("failed","canceled"): raise HTTPException(409,"Only failed or cancelled jobs can be retried")
        settings=json.loads(row["settings"] or "{}")
        if row["kind"]!="finish" and job_media_changed(row,settings):
            raise HTTPException(409,"The project media changed. Start a new render for the current video/reference instead of retrying this old job.")
        if row["kind"]=="track":
            current=get_project(str(row["project_id"]))
            if track_selection_changed(settings,current):
                raise HTTPException(409,stale_track_retry_message())
        if row["kind"]=="finish":
            source_value=str(settings.get("_sourcePath") or "")
            source=Path(source_value) if source_value else None
            if source is None or not source.is_file() or not settings.get("_sourceSha256") or not secrets.compare_digest(file_hash(source),str(settings["_sourceSha256"])):
                raise HTTPException(409,"The saved input for this finishing job is missing or changed. Open Results and choose the correct video again.")
            if settings.get("_upscale",True) and (settings.get("faceModel") or settings.get("sourceFace")):
                try: completed_face=resolve_latest_output_artifact(str(row["project_id"]),"face",job_id)
                except HTTPException: completed_face=None
                if completed_face:
                    settings.update({"sourceFace":False,"faceModel":None,"targetSlot":None,"_scanId":None,
                                     "_candidateId":"","_scanDescriptorPath":"","_scanDescriptorSha256":"",
                                     "_inputArtifactId":completed_face["id"],"_sourcePath":completed_face["path"],"_sourceSha256":completed_face["sha256"]})
                    settings.pop("_clientRequestHash",None)
                    settings["_clientRequestHash"]=hashlib.sha256(_canonical_settings(settings).encode("utf-8")).hexdigest()
    new_id=put_job(row["project_id"],row["kind"],settings,request.headers.get("idempotency-key"))
    return {"ok":True,"jobId":new_id,"retryOf":job_id}


@app.post("/api/v1/control/stop")
def stop_companion(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        active=int(conn.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('running','queued','interrupted')").fetchone()[0])
    if active: raise HTTPException(409,f"Companion has {active} active or queued job(s); let them finish before stopping")
    server=getattr(app.state,"uvicorn_server",None)
    if server is None: raise HTTPException(503,"Graceful stop is unavailable for this server launch")
    threading.Timer(.35,setattr,args=(server,"should_exit",True)).start()
    return {"ok":True,"message":"Companion shutdown requested; no jobs were active"}


@app.post("/api/v1/control/restart")
def restart_companion(x_scail_token: str | None=Header(default=None)):
    """Gracefully stop this idle server, then let a detached supervisor relaunch run.bat."""
    authenticate(x_scail_token)
    with db() as conn:
        active=int(conn.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('running','queued','interrupted')").fetchone()[0])
    if active:
        raise HTTPException(409,f"Companion has {active} active or queued job(s); let them finish before restarting")
    server=getattr(app.state,"uvicorn_server",None)
    if server is None: raise HTTPException(503,"Graceful restart is unavailable for this server launch")
    supervisor=Path(__file__).with_name("restart_supervisor.py")
    if not supervisor.is_file(): raise HTTPException(503,"Restart supervisor is missing; start the companion with run.bat")
    flags=getattr(subprocess,"DETACHED_PROCESS",0x00000008)|getattr(subprocess,"CREATE_NEW_PROCESS_GROUP",0x00000200)
    try:
        subprocess.Popen([sys.executable,str(supervisor)],cwd=str(ROOT),stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=flags,close_fds=True)
    except OSError as exc:
        raise HTTPException(503,f"Could not start the restart supervisor: {exc}")
    threading.Timer(.5,setattr,args=(server,"should_exit",True)).start()
    return {"ok":True,"restarting":True,"message":"SCAIL is restarting; reconnect in a few seconds."}


@app.get("/health")
def health(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        active=conn.execute("SELECT id,kind,stage,status FROM jobs WHERE status IN ('running','interrupted') ORDER BY started DESC LIMIT 1").fetchone()
        queued=int(conn.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()[0])
    return {"ok":True,"service":"SCAIL Studio Companion","version":"1.0.0","processId":os.getpid(),"tailnet":RUNTIME_CONFIG["tailnetUrl"],"wan2gp":(WANGP/"shared/api.py").is_file(),"qwen":(WANGP/"reference_studio/bridge.py").is_file(),"comfyUiLinked":bool(RUNTIME_CONFIG["comfyUiRoot"] and ((RUNTIME_CONFIG["comfyUiRoot"]/"main.py").is_file() or (RUNTIME_CONFIG["comfyUiExecutable"] and RUNTIME_CONFIG["comfyUiExecutable"].is_file()))),"faceForge":(FACEFORGE_BRIDGE_ROOT/"server.py").is_file(),"upscaler":UPSCALE_WORKER.is_file(),"gpuBusy":active is not None,"activeJob":dict(active) if active else None,"queuedJobs":queued}


@app.get("/test-download/{download_id}.apk")
def test_apk_download(download_id: str):
    """Serve the versioned test candidate via its private, unguessable Tailscale link."""
    try: expected=TEST_APK_DOWNLOAD_TOKEN.read_text(encoding="ascii").strip()
    except OSError: expected=""
    if not expected or not secrets.compare_digest(download_id,expected):
        raise HTTPException(404,"Download not found")
    if not TEST_APK.is_file(): raise HTTPException(404,"Test APK is not available")
    digest=file_hash(TEST_APK)
    return FileResponse(TEST_APK,media_type="application/vnd.android.package-archive",filename=TEST_APK.name,
        headers={"Cache-Control":"private, no-store","X-Artifact-SHA256":digest})


@app.get("/api/v1/capabilities")
def capabilities(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    face_models=saved_face_model_names()
    face_forge_ready=False
    bridge_supports_scans=False
    bridge_state="offline";bridge_message="FaceForge Bridge is offline. Start it from Step 5."
    try:
        import urllib.request
        with urllib.request.urlopen(FACEFORGE+"/status",timeout=2) as r:
            face_status=json.loads(r.read())
            bridge_supports_scans=bool(face_status.get("scailFaceScanJobs"))
            face_forge_ready=bool(face_status.get("faceForgeReady")) and bridge_supports_scans
            bridge_state="ready" if face_forge_ready else "attention"
            bridge_message="" if face_forge_ready else "Bridge is running but FaceForge or face scan support is not ready."
            face_models=sorted(set(face_models)|set(map(str,face_status.get("faceModels",[]))))
    except Exception as exc:
        with _faceforge_start_lock:
            if _faceforge_start_state.get("state")=="starting" and _faceforge_start_process is not None and _faceforge_start_process.poll() is not None:
                _faceforge_start_state.update(state="failed",message=f"FaceForge Bridge stopped during startup (exit {_faceforge_start_process.returncode}). Check {LOGS / 'faceforge-bridge.stderr.log'}.")
                bridge_state="attention";bridge_message=str(_faceforge_start_state["message"])
            elif _faceforge_start_state.get("state")=="starting": bridge_state="starting";bridge_message="FaceForge Bridge is starting. This screen will update automatically."
            elif _faceforge_start_state.get("state")=="failed": bridge_state="attention";bridge_message=str(_faceforge_start_state.get("message") or exc)
    # Capability discovery must stay responsive even if Wan2GP is loading a
    # model or holding its inference lock. These are the installed, compatible
    # SCAIL LightX2V adapters verified in the shared Wan LoRA directory.
    lora_root=WANGP/"loras"/"wan_i2v"
    installed_loras=sorted(p.name for p in lora_root.glob("*lightx2v*rank*.safetensors") if p.is_file())
    ranks={"none"}
    if any("rank128" in x.lower() and "lightx2v" in x.lower() for x in installed_loras): ranks.add("rank128")
    if any("rank64" in x.lower() and "lightx2v" in x.lower() for x in installed_loras): ranks.add("rank64")
    presets=[{"id":"fast_480p","name":"Fast 480p · 8 steps (experimental; no adapter/cache)","steps":8,"cfg":1,"shift":1,"cache":"off","lora":"none"}]
    if "rank128" in ranks:
        presets.append({"id":"medium_480p","name":"Medium · 12 steps · LightX2V rank-128 + TeaCache 1.5× (experimental)","steps":12,"cfg":1,"shift":1,"cache":"tea_15","lora":"rank128"})
    presets.extend([{"id":"experimental_lora","name":"LightX2V rank-128 · experimental","steps":8,"cfg":1,"shift":1,"cache":"off","lora":"rank128"},{"id":"original_quality","name":"Original Quality · known-good fallback","steps":40,"cfg":5,"shift":3,"cache":"off","lora":"none"}])
    return {"presets":presets,"qwenFrameRotation":True,"caches":["off","tea_15","tea_175","mag_15"],"loras":sorted(ranks),"installedLoraNames":installed_loras,"trimSupported":True,"resumableUploads":True,"encryptedPhoneUploads":"dpapi-aesgcm-v1","outputOrganization":"flat","resumableDownloads":True,"durableFacePipeline":True,"renderStandbyQueue":True,"clipCatalog":True,"exportModes":["generated"],"faceForgeReady":face_forge_ready,"faceForgeState":bridge_state,"faceForgeMessage":bridge_message,"faceForgeStartupAvailable":(FACEFORGE_BRIDGE_ROOT/"venv/Scripts/python.exe").is_file() and (FACEFORGE_BRIDGE_ROOT/"server.py").is_file(),"faceForgeStartupState":_faceforge_start_state.get("state"),"faceModels":[{"name":x} for x in face_models],"canvas":"832x480 letterbox; 832x468 content; crop only generation padding on output","upscale":"AI Upscaler Next Real-ESRGAN x2, GFPGAN strength 0.25"}


@app.post("/api/v1/services/faceforge/start")
def start_faceforge_bridge(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    global _faceforge_start_process
    with _faceforge_start_lock:
        if (_faceforge_start_state.get("state")=="starting" and _faceforge_start_process is not None
                and _faceforge_start_process.poll() is None):
            return {"ok":True,**_faceforge_start_state,"pid":_faceforge_start_process.pid,"alreadyStarting":True}
        try:
            import urllib.request
            with urllib.request.urlopen(FACEFORGE+"/status",timeout=2) as response: payload=json.loads(response.read())
            if payload.get("faceForgeReady") and payload.get("scailFaceScanJobs"):
                _faceforge_start_state.update(state="ready",message="FaceForge Bridge is ready.")
                return {"ok":True,**_faceforge_start_state,"alreadyRunning":True}
        except Exception: pass
        python=FACEFORGE_BRIDGE_ROOT/"venv/Scripts/python.exe";script=FACEFORGE_BRIDGE_ROOT/"server.py"
        if not python.is_file() or not script.is_file():
            _faceforge_start_state.update(state="failed",message=f"FaceForge Bridge runtime is missing. Re-link its existing folder in pc/runtime-config.json (currently: {FACEFORGE_BRIDGE_ROOT}).")
            raise HTTPException(503,_faceforge_start_state["message"])
        try:
            with socket.create_connection(("127.0.0.1",8777),timeout=.4):
                _faceforge_start_state.update(state="failed",message="Port 8777 is occupied by a service that did not identify as the SCAIL FaceForge Bridge. Close it yourself, then retry.")
                raise HTTPException(409,_faceforge_start_state["message"])
        except OSError: pass
        try:
            LOGS.mkdir(parents=True,exist_ok=True)
            out=(LOGS/"faceforge-bridge.stdout.log").open("a",encoding="utf-8")
            err=(LOGS/"faceforge-bridge.stderr.log").open("a",encoding="utf-8")
            env=os.environ.copy();env.update(FACEFORGE_BRIDGE_PORT="8777",TEMP=str(FACEFORGE_BRIDGE_ROOT/"tmp"),TMP=str(FACEFORGE_BRIDGE_ROOT/"tmp"),PYTHONNOUSERSITE="1")
            _faceforge_start_process=subprocess.Popen([str(python),str(script)],cwd=FACEFORGE_BRIDGE_ROOT,env=env,stdin=subprocess.DEVNULL,stdout=out,stderr=err,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            _faceforge_start_state.update(state="starting",message="FaceForge Bridge is starting. Readiness checks will continue in the app.")
            return {"ok":True,**_faceforge_start_state,"pid":_faceforge_start_process.pid}
        except HTTPException: raise
        except Exception as exc:
            _faceforge_start_state.update(state="failed",message=f"Could not start FaceForge Bridge: {exc}")
            raise HTTPException(500,_faceforge_start_state["message"])


@app.get("/api/v1/projects")
def projects(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    # Results should follow the latest actual activity, not project creation.
    # A long-lived draft can receive a new render days later, while a newer test
    # project may otherwise hide its finished output at the top of the phone.
    with db() as conn: rows=conn.execute("""
        SELECT p.* FROM projects AS p
        ORDER BY COALESCE(
            (SELECT MAX(COALESCE(j.ended,j.created)) FROM jobs AS j WHERE j.project_id=p.id),
            p.created
        ) DESC
        LIMIT 100
    """).fetchall()
    with db() as conn: artifacts=conn.execute("SELECT id,project_id FROM output_artifacts ORDER BY created DESC").fetchall()
    grouped:dict[str,list[dict[str,Any]]]={}
    for artifact in artifacts:
        pid=str(artifact["project_id"])
        if pid not in grouped: grouped[pid]=project_output_artifacts(pid)
    return [{**{k:(json.loads(v) if k in ("mask_points","settings") else v) for k,v in dict(row).items()},"output_artifacts":grouped.get(str(row["id"]),[])} for row in rows]


@app.post("/api/v1/projects")
def create_project(payload: ProjectCreate,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); pid=uuid.uuid4().hex[:16]
    (DATA/"projects"/pid).mkdir(parents=True,exist_ok=True)
    with db() as conn: conn.execute("INSERT INTO projects(id,name,created) VALUES(?,?,?)",(pid,payload.name[:120],time.time()))
    return get_project(pid)


def install_uploaded_media(project_id: str,role: str,target: Path,original_filename:str="",original_bytes:int|None=None) -> dict[str,Any]:
    project=get_project(project_id)
    original_source=Path(target)
    digest=file_hash(target)
    suffix=target.with_suffix("").suffix.lower() if target.suffix==".scailenc" else target.suffix.lower()
    immutable=project_dir(project_id)/"inputs"/(role+"-"+digest+suffix+".scailenc")
    if not immutable.is_file():
        if is_encrypted(target):
            shutil.copy2(target,immutable)
        else:
            encrypt_file(target,immutable)
    field="reference_path" if role=="reference" else "video_path"
    name_field="reference_filename" if role=="reference" else "video_filename"
    bytes_field="reference_bytes" if role=="reference" else "video_bytes"
    target=immutable
    display_name=Path(original_filename).name[:255] if original_filename else Path(str(project.get(name_field) or "")).name
    byte_count=int(original_bytes) if original_bytes is not None else (int(project.get(bytes_field) or 0) or None)
    updates={field:str(target),name_field:display_name or None,bytes_field:byte_count}
    if role=="video":
        source=Path(resolve_media_path(target) or target)
        if is_encrypted(target):
            with materialize_media_paths([target]) as mapping: info=media_info(Path(mapping[_path_key(target)]))
        else:
            info=media_info(source)
        updates.update({"width":info["width"],"height":info["height"],"fps":info["fps"],"frames":info["frames"]})
        updates.update({"control_path":None,"mask_path":None,"mask_points":"[]"})
    updates.update({"guide_path":None,"pose_path":None,"guide_choice":None,"raw_path":None,"face_path":None,"upscale_path":None,"stage":"draft","progress":0,"message":"Media updated; derived guides and outputs were reset","error":""})
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current=conn.execute("SELECT * FROM projects WHERE id=?",(project_id,)).fetchone()
        if not current: raise HTTPException(404,"Project not found")
        if current[field]!=str(target):
            active=conn.execute("SELECT COUNT(*) FROM jobs WHERE project_id=? AND status IN ('queued','running')",(project_id,)).fetchone()[0]
            if active:
                raise HTTPException(409,"This project has active work. Let it finish or use a new project before replacing its media.")
            project_settings=json.loads(current["settings"] or "{}")
            project_settings.pop("qwenPrompt",None)
            project_settings.pop("_mediaRevisionOverride",None)
            project_settings.pop("_videoRevisionOverride",None)
            updates["settings"]=json.dumps(project_settings)
            conn.execute("UPDATE projects SET "+",".join(f"{k}=?" for k in updates)+" WHERE id=?",(*updates.values(),project_id))
        elif original_filename or original_bytes is not None:
            # A byte-identical re-upload may have a different display name. Keep
            # the immutable media and derived approvals, but refresh card metadata.
            conn.execute(f"UPDATE projects SET {name_field}=?,{bytes_field}=? WHERE id=?",
                         (display_name or None,byte_count,project_id))
    if original_source!=immutable and original_source.is_file():
        try: original_source.resolve().relative_to(project_dir(project_id).resolve())
        except ValueError: pass
        else: original_source.unlink(missing_ok=True)
    return get_project(project_id)


@app.post("/api/v1/projects/{project_id}/uploads")
def begin_resumable_upload(project_id: str,payload: UploadInit,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); get_project(project_id)
    filename=Path(payload.filename).name
    suffix=Path(filename).suffix.lower()
    allowed={"reference":{".png",".jpg",".jpeg",".webp"},"video":{".mp4",".mov",".mkv",".webm",".avi"}}
    if suffix not in allowed[payload.role]: raise HTTPException(400,"Unsupported media type")
    digest=payload.sha256.lower()
    with db() as conn:
        row=conn.execute("SELECT * FROM upload_sessions WHERE project_id=? AND role=? AND sha256=?",(project_id,payload.role,digest)).fetchone()
        if row is None:
            upload_id=uuid.uuid4().hex
            chunk_size=8*1024*1024
            conn.execute("INSERT INTO upload_sessions(id,project_id,role,filename,size,sha256,chunk_size,status,created) VALUES(?,?,?,?,?,?,?,?,?)",(upload_id,project_id,payload.role,filename,payload.size,digest,chunk_size,"uploading",time.time()))
            row=conn.execute("SELECT * FROM upload_sessions WHERE id=?",(upload_id,)).fetchone()
    if row["size"]!=payload.size or row["filename"]!=filename: raise HTTPException(409,"An upload session with this media hash has conflicting metadata")
    session_dir=project_dir(project_id)/"uploads"/row["id"]; session_dir.mkdir(parents=True,exist_ok=True)
    chunks=(payload.size+row["chunk_size"]-1)//row["chunk_size"]
    received=[i for i in range(chunks) if (session_dir/f"{i:08d}.chunk").is_file()]
    if row["status"]=="complete":
        inputs=project_dir(project_id)/"inputs"
        candidates=[inputs/(payload.role+"-"+digest+suffix+".scailenc"),inputs/(payload.role+"-"+digest+suffix),inputs/(payload.role+suffix)]
        reusable=next((path for path in candidates if path.is_file() and file_hash(path)==digest),None)
        if reusable is not None:
            project=install_uploaded_media(project_id,payload.role,reusable,row["filename"],row["size"])
            return {"uploadId":row["id"],"chunkSize":row["chunk_size"],"chunks":chunks,"received":received,"complete":True,"project":project}
        # Old completed sessions may refer to an overwritten legacy filename.
        # Request the actual selected bytes again rather than claiming success.
        with db() as conn: conn.execute("UPDATE upload_sessions SET status='uploading' WHERE id=?",(row["id"],))
    return {"uploadId":row["id"],"chunkSize":row["chunk_size"],"chunks":chunks,"received":received,"complete":False}


@app.put("/api/v1/projects/{project_id}/uploads/{upload_id}/chunks/{index}")
async def put_upload_chunk(project_id: str,upload_id: str,index: int,request: Request,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn: session=conn.execute("SELECT * FROM upload_sessions WHERE id=? AND project_id=?",(upload_id,project_id)).fetchone()
    if session is None: raise HTTPException(404,"Upload session not found")
    total_chunks=(session["size"]+session["chunk_size"]-1)//session["chunk_size"]
    if index<0 or index>=total_chunks: raise HTTPException(416,"Chunk index is outside this upload")
    expected=min(session["chunk_size"],session["size"]-index*session["chunk_size"])
    chunk=await request.body()
    if len(chunk)!=expected: raise HTTPException(400,f"Chunk {index} has {len(chunk)} bytes; expected {expected}")
    directory=project_dir(project_id)/"uploads"/upload_id;directory.mkdir(parents=True,exist_ok=True)
    target=directory/f"{index:08d}.chunk";temp=target.with_suffix(".part")
    target.write_bytes(encrypt_bytes(chunk))
    return {"ok":True,"index":index,"bytes":len(chunk)}


@app.post("/api/v1/projects/{project_id}/uploads/{upload_id}/complete")
def complete_resumable_upload(project_id: str,upload_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn: session=conn.execute("SELECT * FROM upload_sessions WHERE id=? AND project_id=?",(upload_id,project_id)).fetchone()
    if session is None: raise HTTPException(404,"Upload session not found")
    directory=project_dir(project_id)/"uploads"/upload_id
    chunks=(session["size"]+session["chunk_size"]-1)//session["chunk_size"]
    missing=[i for i in range(chunks) if not (directory/f"{i:08d}.chunk").is_file()]
    if missing: raise HTTPException(409,{"message":"Upload is incomplete","missingChunks":missing[:100]})
    inputs=project_dir(project_id)/"inputs";inputs.mkdir(parents=True,exist_ok=True)
    suffix=Path(session["filename"]).suffix.lower();target=inputs/(session["role"]+"-"+session["sha256"]+suffix+".scailenc")
    PRIVATE_MEDIA_WORK.mkdir(parents=True,exist_ok=True)
    temp=PRIVATE_MEDIA_WORK/("upload-"+uuid.uuid4().hex+suffix)
    digest=hashlib.sha256();written=0
    try:
        with temp.open("wb") as output:
            for index in range(chunks):
                encrypted_part=(directory/f"{index:08d}.chunk").read_bytes()
                part=decrypt_bytes(encrypted_part) if encrypted_part.startswith(b"SCAILENC") else encrypted_part
                written+=len(part);digest.update(part);output.write(part)
        if written!=session["size"] or digest.hexdigest()!=session["sha256"]:
            raise HTTPException(422,"Assembled upload does not match the declared size and SHA-256")
        if not target.is_file(): encrypt_file(temp,target)
        project=install_uploaded_media(project_id,session["role"],target,session["filename"],session["size"])
    finally:
        temp.unlink(missing_ok=True)
    with db() as conn:conn.execute("UPDATE upload_sessions SET status='complete' WHERE id=?",(upload_id,))
    shutil.rmtree(directory,ignore_errors=True)
    return {"ok":True,"role":session["role"],"bytes":written,"sha256":digest.hexdigest(),"project":project}


@app.put("/api/v1/projects/{project_id}/media/{role}")
async def upload(project_id: str,role: str,request: Request,filename: str="upload.bin",x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    if role not in ("reference","video"): raise HTTPException(400,"role must be reference or video")
    p=get_project(project_id)
    with db() as conn:
        active=conn.execute("SELECT COUNT(*) FROM jobs WHERE project_id=? AND status IN ('queued','running')",(project_id,)).fetchone()[0]
    if active: raise HTTPException(409,"This project has active work. Let it finish or use a new project before replacing its media.")
    directory=project_dir(project_id)/"inputs"; directory.mkdir(parents=True,exist_ok=True)
    suffix=Path(filename).suffix.lower()
    allowed={"reference":{".png",".jpg",".jpeg",".webp"},"video":{".mp4",".mov",".mkv",".webm",".avi"}}
    if suffix not in allowed[role]: raise HTTPException(400,"Unsupported media type")
    PRIVATE_MEDIA_WORK.mkdir(parents=True,exist_ok=True)
    staging=PRIVATE_MEDIA_WORK/("direct-upload-"+uuid.uuid4().hex);staging.mkdir(parents=True,exist_ok=False)
    target=staging/((role+suffix))
    written=0;pending=bytearray();index=0
    try:
        async for chunk in request.stream():
            written+=len(chunk)
            if written>2*1024**3: raise HTTPException(413,"Uploads are limited to 2 GiB")
            pending.extend(chunk)
            while len(pending)>=1024*1024:
                plain=bytes(pending[:1024*1024]);del pending[:1024*1024]
                (staging/f"{index:08d}.chunk").write_bytes(encrypt_bytes(plain));index+=1
        if written==0: raise HTTPException(400,"Empty upload")
        if pending:
            (staging/f"{index:08d}.chunk").write_bytes(encrypt_bytes(bytes(pending)))
        with target.open("xb") as assembled:
            for chunk_path in sorted(staging.glob("*.chunk")):
                assembled.write(decrypt_bytes(chunk_path.read_bytes()))
        digest=file_hash(target);result=install_uploaded_media(project_id,role,target,filename,written)
        return {"ok":True,"role":role,"bytes":written,"sha256":digest,"project":result}
    finally:
        shutil.rmtree(staging,ignore_errors=True)


@app.get("/api/v1/projects/{project_id}/frame/{frame_index}")
def get_frame(project_id: str,frame_index: int,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); project=get_project(project_id)
    with materialize_media_paths([project.get("video_path") or ""]):
        content=frame_path(project_id,frame_index).read_bytes()
    return Response(content=content,media_type="image/jpeg",headers={"Cache-Control":"no-store"})


class MaskAttachmentRequest(BaseModel):
    mediaRevision: str
    maskSha256: str
    startFrame: int = Field(ge=0)
    endFrame: int = Field(ge=0)


@app.post("/api/v1/projects/{project_id}/mask/attach")
def attach_mask(project_id: str, payload: MaskAttachmentRequest, x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); p=get_project(project_id)
    if not p.get("mask_ready") or not p.get("mask_path"):
        raise HTTPException(409,"Build and review the tracked person mask first.")
    if payload.mediaRevision!=p["media_revision"] or payload.maskSha256!=file_hash(Path(p["mask_path"])):
        raise HTTPException(409,"The video or mask changed. Rebuild and review the mask.")
    if payload.endFrame>=int(p.get("frames") or 0) or payload.startFrame>payload.endFrame:
        raise HTTPException(422,"The selected clip range is outside the uploaded video.")
    source_frames=int(p.get("frames") or 0)
    if not mask_range_matches_selection(int(p.get("mask_start_frame",0)),int(p.get("mask_end_frame",source_frames-1)),
                                        source_frames,payload.startFrame,payload.endFrame):
        raise HTTPException(409,"This person mask was tracked for a different clip range. Build a mask for the selected trim, then send it again.")
    identity={"videoRevision":p["video_revision"],"maskSha256":payload.maskSha256,"startFrame":payload.startFrame,"endFrame":payload.endFrame}
    digest=hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return {"attached":True,"attachmentSha256":digest,"mediaRevision":payload.mediaRevision,"videoRevision":p["video_revision"],"maskSha256":payload.maskSha256,"startFrame":payload.startFrame,"endFrame":payload.endFrame,"frameCount":payload.endFrame-payload.startFrame+1}


def catalog_item_directory(item_id: str) -> Path:
    root=(DATA/"clip-catalog").resolve();target=(root/item_id).resolve()
    if root not in target.parents: raise HTTPException(400,"Invalid catalog clip ID")
    return target


def public_clip_catalog(row: Any) -> dict[str,Any]:
    item=dict(row)
    video=Path(str(item["video_path"]));mask=Path(str(item["mask_path"]))
    valid=(video.is_file() and mask.is_file()
           and secrets.compare_digest(file_hash(video),str(item["video_sha256"]))
           and secrets.compare_digest(file_hash(mask),str(item["mask_sha256"])))
    try: meta=json.loads(item.get("mask_metadata") or "{}")
    except (TypeError,ValueError): meta={}
    frame_count=int(item.get("end_frame",0))-int(item.get("start_frame",0))+1
    return {"id":str(item["id"]),"name":str(item["display_name"]),"favorite":bool(item["favorite"]),
        "tags":json.loads(item.get("tags") or "[]"),"created":float(item["created"]),"updated":float(item["updated"]),
        "frames":int(item["frames"]),"fps":float(item["fps"]),"width":int(item["width"]),"height":int(item["height"]),
        "startFrame":int(item["start_frame"]),"endFrame":int(item["end_frame"]),"selectedFrames":frame_count,
        "durationSeconds":round(frame_count/max(float(item["fps"]),0.001),3),"videoFilename":str(item["video_filename"]),
        "videoBytes":int(item["video_bytes"]),"maskSha256":str(item["mask_sha256"]),"maskReviewState":str(meta.get("reviewState") or "reviewed"),
        "correctionCount":len(meta.get("correctionAnchors") or meta.get("points") or []),"ready":bool(valid),
        "status":"Ready for a reference" if valid else "Source or mask needs repair"}


@app.post("/api/v1/clip-catalog")
def save_clip_to_catalog(payload: ClipCatalogCreate,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token);p=get_project(payload.projectId)
    if not p.get("video_path") or not p.get("mask_ready") or not p.get("mask_path"):
        raise HTTPException(409,"Build and review a complete person mask before saving this clip to the catalog.")
    video=Path(p["video_path"]);mask=Path(p["mask_path"])
    if (payload.mediaRevision!=p["media_revision"] or payload.videoRevision!=p["video_revision"]
            or not secrets.compare_digest(file_hash(mask),payload.maskSha256)):
        raise HTTPException(409,"The source video or reviewed mask changed. Refresh and attach the current mask before saving.")
    start,end=int(payload.startFrame),int(payload.endFrame);frames=int(p.get("frames") or 0)
    if start<0 or end<start or end>=frames or not mask_range_matches_selection(int(p.get("mask_start_frame",0)),int(p.get("mask_end_frame",frames-1)),frames,start,end):
        raise HTTPException(409,"The reviewed mask does not cover the selected clip range. Review and attach the mask again.")
    attachment_identity={"videoRevision":p["video_revision"],"maskSha256":payload.maskSha256,"startFrame":start,"endFrame":end}
    expected_attachment=hashlib.sha256(json.dumps(attachment_identity,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    if not secrets.compare_digest(expected_attachment,payload.attachmentSha256):
        raise HTTPException(409,"The selected mask attachment is out of date. Attach the reviewed mask again before saving.")
    try: mask_meta=json.loads(mask.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError,ValueError) as exc: raise HTTPException(409,"The tracked mask review metadata is missing. Rebuild and review the mask before saving it.") from exc
    if mask_meta.get("videoRevision")!=p["video_revision"] or mask_meta.get("points")!=p.get("mask_points"):
        raise HTTPException(409,"The tracked mask no longer matches this video's saved corrections. Rebuild and review it.")
    video_digest=file_hash(video);mask_digest=file_hash(mask)
    with db() as conn:
        existing=conn.execute("SELECT * FROM clip_catalog WHERE video_sha256=? AND mask_sha256=? AND start_frame=? AND end_frame=?",
                              (video_digest,mask_digest,start,end)).fetchone()
    if existing is not None and public_clip_catalog(existing)["ready"]:
        return public_clip_catalog(existing)
    item_id=str(existing["id"]) if existing is not None else uuid.uuid4().hex
    if existing is not None:
        shutil.rmtree(catalog_item_directory(item_id),ignore_errors=True)
        with db() as conn: conn.execute("DELETE FROM clip_catalog WHERE id=?",(item_id,))
    directory=catalog_item_directory(item_id);directory.mkdir(parents=True,exist_ok=False)
    # Preserve the immutable upload's hash-bearing filename so file_hash keeps
    # returning the original media digest instead of an encrypted-container hash.
    catalog_video=directory/video.name
    catalog_mask=directory/("person-mask"+mask.suffix)
    try:
        shutil.copy2(video,catalog_video);shutil.copy2(mask,catalog_mask)
        shutil.copy2(mask.with_suffix(".json"),catalog_mask.with_suffix(".json"))
        tags=list(dict.fromkeys(str(tag).strip()[:40] for tag in payload.tags if str(tag).strip()))[:20]
        display_name=(payload.name or p.get("name") or "Saved clip").strip()[:120] or "Saved clip"
        now=time.time()
        with db() as conn:
            conn.execute("INSERT INTO clip_catalog(id,created,updated,display_name,favorite,tags,source_project_id,video_path,video_sha256,mask_path,mask_sha256,mask_metadata,mask_points,frames,fps,width,height,start_frame,end_frame,video_filename,video_bytes) VALUES(?,?,?,?,0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item_id,now,now,display_name,json.dumps(tags),payload.projectId,str(catalog_video),video_digest,str(catalog_mask),mask_digest,json.dumps(mask_meta,separators=(",",":")),json.dumps(p.get("mask_points") or [],separators=(",",":")),frames,float(p.get("fps") or 23.976),int(p.get("width") or 0),int(p.get("height") or 0),start,end,str(p.get("video_filename") or video.name),int(p.get("video_bytes") or video.stat().st_size)))
        with db() as conn: row=conn.execute("SELECT * FROM clip_catalog WHERE id=?",(item_id,)).fetchone()
        return public_clip_catalog(row)
    except Exception:
        shutil.rmtree(directory,ignore_errors=True)
        raise


@app.get("/api/v1/clip-catalog")
def list_clip_catalog(favoritesOnly: bool=False,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    query="SELECT * FROM clip_catalog"+(" WHERE favorite=1" if favoritesOnly else "")+" ORDER BY favorite DESC,updated DESC"
    with db() as conn: rows=conn.execute(query).fetchall()
    return [public_clip_catalog(row) for row in rows]


@app.get("/api/v1/clip-catalog/{item_id}/preview")
def clip_catalog_preview(item_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn: row=conn.execute("SELECT video_path,video_sha256,start_frame FROM clip_catalog WHERE id=?",(item_id,)).fetchone()
    if not row: raise HTTPException(404,"Catalog clip not found")
    source=Path(row["video_path"])
    if not source.is_file() or not secrets.compare_digest(file_hash(source),str(row["video_sha256"])):
        raise HTTPException(409,"Catalog source failed its integrity check.")
    try:
        import cv2
        with materialize_media_paths([source]) as mapping:
            frame,_,_=decode_mask_preview_frame(Path(mapping.get(_path_key(source),str(source))),int(row["start_frame"]),480,270)
        ok,encoded=cv2.imencode(".jpg",frame,[int(cv2.IMWRITE_JPEG_QUALITY),82])
        if not ok: raise RuntimeError("Could not encode the catalog thumbnail")
        return Response(content=encoded.tobytes(),media_type="image/jpeg",headers={"Cache-Control":"private, no-store"})
    except HTTPException: raise
    except Exception as exc: raise HTTPException(503,f"Catalog preview unavailable: {str(exc)[:180]}") from exc


@app.patch("/api/v1/clip-catalog/{item_id}")
def update_clip_catalog(item_id: str,payload: ClipCatalogUpdate,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    updates=[];values=[]
    if payload.name is not None: updates.append("display_name=?");values.append(payload.name.strip()[:120] or "Saved clip")
    if payload.favorite is not None: updates.append("favorite=?");values.append(1 if payload.favorite else 0)
    if payload.tags is not None:
        tags=list(dict.fromkeys(str(tag).strip()[:40] for tag in payload.tags if str(tag).strip()))[:20]
        updates.append("tags=?");values.append(json.dumps(tags))
    if updates:
        updates.append("updated=?");values.append(time.time());values.append(item_id)
        with db() as conn: changed=conn.execute("UPDATE clip_catalog SET "+",".join(updates)+" WHERE id=?",values).rowcount
    else:
        with db() as conn: changed=conn.execute("SELECT 1 FROM clip_catalog WHERE id=?",(item_id,)).fetchone() is not None
    if not changed: raise HTTPException(404,"Catalog clip not found")
    with db() as conn: row=conn.execute("SELECT * FROM clip_catalog WHERE id=?",(item_id,)).fetchone()
    return public_clip_catalog(row)


@app.delete("/api/v1/clip-catalog/{item_id}")
def remove_clip_catalog(item_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        row=conn.execute("SELECT id FROM clip_catalog WHERE id=?",(item_id,)).fetchone()
        if not row: raise HTTPException(404,"Catalog clip not found")
        conn.execute("DELETE FROM clip_catalog WHERE id=?",(item_id,))
    shutil.rmtree(catalog_item_directory(item_id),ignore_errors=True)
    return {"removed":True,"id":item_id}


@app.post("/api/v1/clip-catalog/{item_id}/use")
def use_catalog_clip(item_id: str,payload: ClipCatalogUse,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn: item=conn.execute("SELECT * FROM clip_catalog WHERE id=?",(item_id,)).fetchone()
    if not item: raise HTTPException(404,"Catalog clip not found")
    public=public_clip_catalog(item)
    if not public["ready"]: raise HTTPException(409,"This catalog source or mask failed its integrity check. Remove it and save the reviewed clip again.")
    reference_source=None
    if payload.referenceProjectId:
        reference_project=get_project(payload.referenceProjectId)
        source=Path(str(reference_project.get("reference_path") or ""))
        if source.is_file(): reference_source=(source,str(reference_project.get("reference_filename") or source.name),int(reference_project.get("reference_bytes") or source.stat().st_size))
    new_id=uuid.uuid4().hex[:16];project_path=project_dir(new_id);project_path.mkdir(parents=True,exist_ok=False)
    identity=hashlib.sha256((str(item["video_sha256"])+":"+str(item["mask_sha256"])+":"+item_id).encode()).hexdigest()[:32]
    source_video=Path(item["video_path"]);source_mask=Path(item["mask_path"])
    new_video=project_path/"inputs"/source_video.name;new_video.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source_video,new_video)
    new_mask=project_path/"media"/"catalog-mask"/source_mask.name;new_mask.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source_mask,new_mask)
    shutil.copy2(source_mask.with_suffix(".json"),new_mask.with_suffix(".json"))
    mask_meta=json.loads(item["mask_metadata"] or "{}")
    mask_meta.update({"videoRevision":identity,"mediaRevision":identity,"points":json.loads(item["mask_points"] or "[]"),"maskBytes":new_mask.stat().st_size,
                      "catalogItemId":item_id,"catalogSourceVideoSha256":str(item["video_sha256"]),"maskSha256":str(item["mask_sha256"])})
    new_mask.with_suffix(".json").write_text(json.dumps(mask_meta,indent=2),encoding="utf-8")
    reference_path=None;reference_name=None;reference_bytes=None
    if reference_source:
        src,reference_name,reference_bytes=reference_source
        reference_path=project_path/"inputs"/src.name
        shutil.copy2(src,reference_path)
    project_name=(payload.name or item["display_name"] or "Catalog clip").strip()[:120] or "Catalog clip"
    settings={"_videoRevisionOverride":identity,"_mediaRevisionOverride":identity,"_catalogItemId":item_id}
    now=time.time()
    with db() as conn:
        conn.execute("INSERT INTO projects(id,name,created,reference_path,video_path,width,height,reference_filename,reference_bytes,video_filename,video_bytes,fps,frames,mask_path,mask_points,settings,stage,progress,message,error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (new_id,project_name,now,str(reference_path) if reference_path else None,str(new_video),int(item["width"]),int(item["height"]),reference_name,reference_bytes,str(item["video_filename"] or "Catalog clip"),int(item["video_bytes"] or new_video.stat().st_size),float(item["fps"]),int(item["frames"]),str(new_mask),item["mask_points"],json.dumps(settings),"mask_ready",1.0,"Reviewed catalog clip loaded · choose or confirm the appearance reference", ""))
    selected_start=int(item["start_frame"]);selected_end=int(item["end_frame"]);mask_digest=file_hash(new_mask)
    attachment_identity={"videoRevision":identity,"maskSha256":mask_digest,"startFrame":selected_start,"endFrame":selected_end}
    attachment=hashlib.sha256(json.dumps(attachment_identity,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return {"projectId":new_id,"name":project_name,"referenceReady":bool(reference_path),"startFrame":selected_start,"endFrame":selected_end,
        "videoRevision":identity,"mediaRevision":identity,"maskSha256":mask_digest,"attachmentSha256":attachment,
        "frames":int(item["frames"]),"catalogItemId":item_id}


@app.post("/api/v1/projects/{project_id}/mask-points")
def set_points(project_id: str,points: list[MaskPoint],x_scail_token: str | None=Header(default=None),
               x_scail_video_revision: str | None=Header(default=None)):
    authenticate(x_scail_token)
    if not x_scail_video_revision:
        raise HTTPException(409,"Update SCAIL Studio to save mask points safely for the current video.")
    if len(points)>256: raise HTTPException(400,"At most 256 mask correction points are allowed")
    payload=[x.model_dump() for x in points]
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row=conn.execute("SELECT video_path,frames,mask_points,settings FROM projects WHERE id=?",(project_id,)).fetchone()
        if not row or not row["video_path"]: raise HTTPException(409,"Upload a video first")
        revision_project=dict(row)
        try: revision_project["settings"]=json.loads(revision_project.get("settings") or "{}")
        except (TypeError,ValueError): revision_project["settings"]={}
        if not secrets.compare_digest(video_revision(revision_project),x_scail_video_revision):
            raise HTTPException(409,"These points belong to a previous video. Open the current video and mark its person again.")
        if any(point["frame"] >= int(row["frames"] or 0) for point in payload):
            raise HTTPException(422,"A correction point is outside the current video. Review its frames and try again.")
        if payload != json.loads(row["mask_points"] or "[]"):
            conn.execute("UPDATE projects SET mask_points=?,mask_path=NULL,stage='masking',message='Mask corrections saved' WHERE id=?",(json.dumps(payload),project_id))
    return {"ok":True,"pointCount":len(payload),"project":get_project(project_id)}


class TrackMaskRequest(BaseModel):
    startFrame: int = Field(default=0, ge=0)
    endFrame: int | None = Field(default=None, ge=0)


def require_mask_video_revision(project: dict[str, Any], requested: str | None) -> None:
    if not requested:
        raise HTTPException(409,"Update SCAIL Studio to submit mask work safely for the current video.")
    if not secrets.compare_digest(str(project.get("video_revision") or ""),requested):
        raise HTTPException(409,"This mask request belongs to a previous video. Review the current video and its points again.")


@app.post("/api/v1/projects/{project_id}/track-mask")
def track_mask(project_id: str,request: Request,payload: TrackMaskRequest=TrackMaskRequest(),x_scail_token: str | None=Header(default=None),x_scail_video_revision: str | None=Header(default=None)):
    authenticate(x_scail_token);p=get_project(project_id)
    require_mask_video_revision(p,x_scail_video_revision)
    if not p.get("video_path") or not p.get("mask_points"): raise HTTPException(409,"Upload video and save at least one Include point first")
    start=payload.startFrame
    end=int(p.get("frames") or 0)-1 if payload.endFrame is None else payload.endFrame
    if start<0 or end<start or end>=int(p.get("frames") or 0):
        raise HTTPException(422,"Choose a valid source-frame range before building the person mask.")
    points=p.get("mask_points") or []
    if not any(start<=int(point.get("frame",-1))<=end and int(point.get("label",1))==1 for point in points):
        raise HTTPException(409,"Add an Include point inside the selected clip before building its mask.")
    for frame_index in sorted({int(point.get("frame",-1)) for point in points if start<=int(point.get("frame",-1))<=end}):
        issue=mask_preview_correction_issue(project_id,frame_index)
        if issue:
            raise HTTPException(409,issue+" Change the correction points and preview that frame before building the full mask.")
        frame_points=[point for point in points if int(point.get("frame",-1))==frame_index]
        if any(int(point.get("label",1))==1 for point in frame_points):
            review=current_mask_preview_review(project_id,frame_index)
            if review is None or review.get("reviewState")!="ready":
                raise HTTPException(409,
                    f"Check source frame {frame_index+1} before building the full mask. Use “Check this frame” to validate its Include/Exclude points; tracking has not started.")
    video=Path(p["video_path"])
    settings={"startFrame":start,"endFrame":end,"_videoPath":str(video),"_videoSha256":file_hash(video),
              "_videoRevision":p["video_revision"],"_sourceFrames":int(p["frames"]),"_maskPointsSnapshot":points,
              "_trackFrameCount":end-start+1,
              "_trackControlPath":str(derived_dir(project_id)/"control"/f"track-control-832x480-f{start}-{end}.mp4")}
    jid=put_job(project_id,"track",settings,request.headers.get("idempotency-key"))
    return {"jobId":jid,"startFrame":start,"endFrame":end,"frameCount":end-start+1,"sourceFrames":int(p["frames"])}


@app.post("/api/v1/projects/{project_id}/mask-preview/{frame_index}")
def preview_mask(project_id: str,frame_index: int,request: Request,x_scail_token: str | None=Header(default=None),x_scail_video_revision: str | None=Header(default=None)):
    authenticate(x_scail_token);p=get_project(project_id)
    require_mask_video_revision(p,x_scail_video_revision)
    if not p.get("video_path"): raise HTTPException(409,"Upload a driving video first")
    points=p.get("mask_points") or []
    if not any(int(x.get("frame",-1))==frame_index and int(x.get("label",1))==1 for x in points):
        raise HTTPException(409,"Add an Include point on the selected frame before previewing its mask")
    snapshot=list(points)
    settings={"frame":frame_index,"_videoRevision":p["video_revision"],
        "_pointRevision":mask_points_revision(snapshot),"_sourceMediaRevision":p["media_revision"],"_maskPointsSnapshot":snapshot}
    jid=put_job(project_id,"mask_preview",settings,request.headers.get("idempotency-key"))
    return {"jobId":jid,"frame":frame_index}


@app.get("/api/v1/projects/{project_id}/mask-frame/{frame_index}")
def get_mask_frame(project_id: str,frame_index: int,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token);return FileResponse(mask_frame_path(project_id,frame_index),media_type="image/png")


@app.get("/api/v1/projects/{project_id}/mask-preview-frame/{frame_index}")
def get_mask_preview_frame(project_id: str,frame_index: int,jobId: str | None=None,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    if jobId:
        with db() as conn: row=conn.execute("SELECT project_id,kind,status,settings FROM jobs WHERE id=?",(jobId,)).fetchone()
        if row is None or row["project_id"]!=project_id or row["kind"]!="mask_preview" or row["status"]!="complete":
            raise HTTPException(404,"Completed preview job not found")
        settings=json.loads(row["settings"] or "{}")
        if int(settings.get("frame",-1))!=frame_index:
            raise HTTPException(409,"This preview job belongs to a different frame")
        project=get_project(project_id)
        if (project.get("video_revision")!=settings.get("_videoRevision")
                or project.get("media_revision")!=settings.get("_sourceMediaRevision")
                or project.get("mask_points")!=settings.get("_maskPointsSnapshot")):
            raise HTTPException(409,"The video or corrections changed after this preview. Check the current frame again.")
        path=mask_preview_artifact_for_job(project_id,frame_index,jobId,settings.get("_videoRevision"),
            settings.get("_pointRevision"),settings.get("_sourceMediaRevision"))
    else:
        path=latest_mask_preview_path(project_id,frame_index)
    if path is None or not path.is_file(): raise HTTPException(404,"The single-frame preview is no longer available. Preview this correction frame again.")
    try: metadata=json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError,ValueError): raise HTTPException(409,"The mask preview metadata is missing. Preview this frame again.")
    project=get_project(project_id)
    if metadata.get("videoRevision")!=video_revision(project) or metadata.get("pointRevision")!=mask_points_revision(project.get("mask_points") or []):
        raise HTTPException(409,"The video or corrections changed after this preview. Preview this frame again.")
    return FileResponse(path,media_type="image/png",headers={"X-Mask-Preview-Job":str(metadata.get("producerJobId") or "")})


@app.post("/api/v1/projects/{project_id}/prepare")
def prepare(project_id: str,payload: PrepareRequest,request: Request,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); p=get_project(project_id)
    if not p.get("reference_path") or not p.get("video_path"): raise HTTPException(409,"Upload a reference image and video first")
    settings=effective_qwen_settings(payload,p)
    with db() as conn:
        row=conn.execute("SELECT settings FROM projects WHERE id=?",(project_id,)).fetchone()
        project_settings=json.loads(row["settings"] or "{}") if row else {}
        project_settings.pop("referenceApproval",None)
        project_settings.pop("qwenPrompt",None)
        conn.execute("UPDATE projects SET settings=?,guide_choice=NULL,stage='qwen_queued',message='Generating a new guide; approval is required before SCAIL' WHERE id=?",(json.dumps(project_settings),project_id))
    jid=put_job(project_id,"qwen",settings,request.headers.get("idempotency-key"))
    return {"jobId":jid,"projectId":project_id}


@app.post("/api/v1/projects/{project_id}/approve-guide")
def approve(project_id: str,payload: ApproveGuideRequest,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); p=get_project(project_id)
    choice=payload.choice
    if payload.mediaRevision!=p["media_revision"]: raise HTTPException(409,"The uploaded reference or video changed. Review the current inputs before approving a reference.")
    if choice=="original":
        actual=file_hash(Path(p["reference_path"]))
        if payload.referenceSha256!=actual: raise HTTPException(409,"The original photo changed. Review it again before approving.")
        approval={"choice":"original","mediaRevision":p["media_revision"],"referenceSha256":actual}
    else:
        if not p.get("guide_path") or not p.get("guide_sha256"): raise HTTPException(409,"No Qwen guide is ready")
        if payload.guideSha256!=p["guide_sha256"] or payload.guideJobId!=p["guide_job_id"]:
            raise HTTPException(409,"The Qwen image changed since you reviewed it. Load the newest guide and approve that exact image.")
        if p.get("guide_media_revision")!=p["media_revision"]:
            raise HTTPException(409,"This Qwen guide was made from different media. Generate a fresh guide for the current reference and video.")
        if payload.referenceSha256!=p["guide_sha256"]: raise HTTPException(409,"The selected Qwen guide hash does not match the image you reviewed.")
        approval={"choice":"guide","mediaRevision":p["media_revision"],"referenceSha256":p["guide_sha256"],"guideSha256":p["guide_sha256"],"guideJobId":p["guide_job_id"]}
    with db() as conn:
        row=conn.execute("SELECT settings FROM projects WHERE id=?",(project_id,)).fetchone()
        project_settings=json.loads(row["settings"] or "{}") if row else {}
        project_settings["referenceApproval"]=approval
        conn.execute("UPDATE projects SET settings=?,guide_choice=?,stage='ready',message='Reference accepted',error='' WHERE id=?",(json.dumps(project_settings),choice,project_id))
    return get_project(project_id)


@app.post("/api/v1/projects/{project_id}/prepared-references")
def prepare_reference(project_id: str,payload: PrepareReferenceRequest,request: Request,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); project=get_project(project_id)
    if payload.mediaRevision!=project["media_revision"]: raise HTTPException(409,"The media changed. Review the current reference before preparing it.")
    if (payload.width,payload.height) not in {(832,480),(640,384)}: raise HTTPException(422,"Choose a supported SCAIL canvas: 832×480 or 640×384.")
    source,source_hash=reference_source(project,payload.route)
    if not secrets.compare_digest(source_hash,payload.sourceSha256): raise HTTPException(409,"The selected appearance image changed. Load it again before preparation.")
    if payload.corrections and not any(point.label==1 for point in payload.corrections):
        raise HTTPException(422,"Add at least one Include mark so the reference mask contains the intended person.")
    intent={"route":payload.route,"sourceRevision":reference_revision(project,payload.route),"fitMode":payload.fitMode,
            "width":payload.width,"height":payload.height,"seed":payload.seed,"corrections":[point.model_dump() for point in payload.corrections],
            "sourceScaleMatchVersion":1}
    idempotency_key=request.headers.get("Idempotency-Key")
    if idempotency_key:
        with db() as conn: prior=conn.execute("SELECT id,settings FROM jobs WHERE idempotency_key=?",(idempotency_key,)).fetchone()
        if prior:
            prior_settings=json.loads(prior["settings"] or "{}")
            if prior_settings.get("_referenceIntent")!=intent: raise HTTPException(409,"This reference-preparation key was already used with different image, framing or mask corrections. Start a new preparation.")
            return {"jobId":str(prior["id"]),"artifactId":str(prior_settings.get("_artifactId") or ""),"projectId":project_id}
    artifact_id=uuid.uuid4().hex
    source_rev=intent["sourceRevision"]
    artifact_dir=project_dir(project_id)/"references"/artifact_id
    artifact_dir.mkdir(parents=True,exist_ok=False)
    with db() as conn:
        conn.execute("INSERT INTO prepared_references(id,project_id,status,route,source_revision,source_path,source_sha256,preparation_version,fit_mode,width,height,seed,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (artifact_id,project_id,"queued",payload.route,source_rev,str(source),source_hash,2,payload.fitMode,payload.width,payload.height,payload.seed,time.time()))
    settings={"_artifactId":artifact_id,"_sourcePath":str(source),"_sourceSha256":source_hash,"_sourceRevision":source_rev,
              "route":payload.route,"fitMode":payload.fitMode,"width":payload.width,"height":payload.height,
              "seed":payload.seed,"corrections":intent["corrections"],"_referenceIntent":intent,"_mediaRevision":project["media_revision"]}
    try: job_id=put_job(project_id,"reference_prepare",settings,idempotency_key)
    except Exception:
        with db() as conn: conn.execute("DELETE FROM prepared_references WHERE id=? AND status='queued'",(artifact_id,))
        shutil.rmtree(artifact_dir,ignore_errors=True)
        raise
    with db() as conn: conn.execute("UPDATE prepared_references SET job_id=? WHERE id=?",(job_id,artifact_id))
    project_settings=dict(project.get("settings") or {})
    project_settings.pop("referenceApproval",None)
    with db() as conn:
        conn.execute("UPDATE projects SET settings=?,guide_choice=NULL,stage='reference_preparing',message='Preparing the selected image and person mask for review' WHERE id=?",
            (json.dumps(project_settings),project_id))
    return {"jobId":job_id,"artifactId":artifact_id,"projectId":project_id}


@app.get("/api/v1/projects/{project_id}/prepared-references/{artifact_id}")
def inspect_prepared_reference(project_id: str,artifact_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    artifact=get_prepared_reference(artifact_id,project_id)
    for field in ("source_path","image_path","mask_path"): artifact.pop(field,None)
    return artifact


@app.get("/api/v1/projects/{project_id}/prepared-references/{artifact_id}/{asset}")
def prepared_reference_asset(project_id: str,artifact_id: str,asset: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); artifact=get_prepared_reference(artifact_id,project_id)
    if artifact["status"]!="ready": raise HTTPException(409,"Prepared reference is not ready yet.")
    if asset=="image": path=Path(artifact["image_path"]); expected=artifact["image_sha256"]
    elif asset=="mask": path=Path(artifact["mask_path"]); expected=artifact["mask_sha256"]
    elif asset in ("source","editable-mask"):
        transform=artifact.get("transform") or {}
        plain_field="sourcePreviewSha256" if asset=="source" else "editableMaskSha256"
        cipher_field="sourcePreviewCipherSha256" if asset=="source" else "editableMaskCipherSha256"
        path=project_dir(project_id)/"references"/artifact_id/("source-preview.png.scailenc" if asset=="source" else "editable-mask.png.scailenc")
        expected=transform.get(plain_field);expected_cipher=transform.get(cipher_field)
        if not expected or not expected_cipher:
            raise HTTPException(404,"This prepared reference predates the editable mask preview. Rebuild it to add or remove mask regions.")
        if not path.is_file() or not secrets.compare_digest(file_hash(path),str(expected_cipher)):
            raise HTTPException(409,"The encrypted mask-edit preview failed its integrity check. Rebuild the reference before editing.")
        try: preview_bytes=decrypt_bytes(path.read_bytes())
        except Exception as exc: raise HTTPException(409,"The encrypted mask-edit preview could not be opened. Rebuild the reference before editing.") from exc
        if not secrets.compare_digest(hashlib.sha256(preview_bytes).hexdigest(),str(expected)):
            raise HTTPException(409,"The mask-edit preview failed its integrity check. Rebuild the reference before editing.")
        return Response(preview_bytes,media_type="image/png",headers={"Cache-Control":"no-store","X-Artifact-SHA256":str(expected)})
    else: raise HTTPException(404,"Unknown prepared reference image.")
    if not path.is_file() or not secrets.compare_digest(file_hash(path),str(expected)):
        raise HTTPException(409,"Prepared reference file failed its integrity check. Rebuild it before approval.")
    return FileResponse(path,media_type="image/png",headers={"Cache-Control":"no-store","X-Artifact-SHA256":str(expected)})


@app.post("/api/v1/projects/{project_id}/prepared-references/approve")
def approve_prepared_reference(project_id: str,payload: ApprovePreparedReferenceRequest,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); project=get_project(project_id)
    artifact=get_prepared_reference(payload.artifactId,project_id)
    if artifact["status"]!="ready": raise HTTPException(409,"Wait for reference preparation to complete before approving it.")
    if artifact["source_revision"]!=reference_revision(project,artifact["route"]): raise HTTPException(409,"The source image changed after preparation. Prepare the current image again.")
    if not secrets.compare_digest(str(artifact["image_sha256"] or ""),payload.imageSha256) or not secrets.compare_digest(str(artifact["mask_sha256"] or ""),payload.maskSha256):
        raise HTTPException(409,"The prepared image or mask changed since you inspected it. Reload and review the current artifact.")
    for field,digest in (("image_path",artifact["image_sha256"]),("mask_path",artifact["mask_sha256"])):
        path=Path(artifact[field] or "")
        if not path.is_file() or not secrets.compare_digest(file_hash(path),str(digest)):
            raise HTTPException(409,"A prepared reference file failed its integrity check. Rebuild it before approval.")
    with db() as conn:
        conn.execute("UPDATE prepared_references SET approved=0 WHERE project_id=?",(project_id,))
        conn.execute("UPDATE prepared_references SET approved=1 WHERE id=?",(artifact["id"],))
        row=conn.execute("SELECT settings FROM projects WHERE id=?",(project_id,)).fetchone()
        settings=json.loads(row["settings"] or "{}") if row else {}
        settings["referenceApproval"]={"choice":artifact["route"],"artifactId":artifact["id"],"imageSha256":artifact["image_sha256"],"maskSha256":artifact["mask_sha256"],"sourceRevision":artifact["source_revision"],"mediaRevision":project["media_revision"],"preparationVersion":artifact["preparation_version"]}
        conn.execute("UPDATE projects SET settings=?,guide_choice=?,stage='ready',message='Prepared SCAIL reference approved',error='' WHERE id=?",(json.dumps(settings),artifact["route"],project_id))
    return get_project(project_id)


@app.post("/api/v1/projects/{project_id}/render")
def render(project_id: str,payload: RenderRequest,request: Request,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); p=get_project(project_id)
    if payload.faceModel and payload.sourceFace: raise HTTPException(422,"Choose either one saved FaceForge identity or the reference photo, not both.")
    if payload.faceTargetMode == "all_female" and (not payload.faceModel or payload.sourceFace):
        raise HTTPException(422,"All-female FaceForge mode requires one saved FaceForge identity.")
    if payload.faceModel and (Path(payload.faceModel).name!=payload.faceModel or payload.faceModel not in saved_face_model_names()):
        raise HTTPException(422,"The selected FaceForge identity is unavailable. Refresh the saved-face list and choose again.")
    if not p.get("reference_path") or not p.get("video_path"): raise HTTPException(409,"Upload both inputs first")
    if not p.get("mask_points"): raise HTTPException(409,"Tap Include on the person, then save the mask")
    if p.get("guide_path") and not p.get("guide_choice"): raise HTTPException(409,"Approve the Qwen guide or choose the original photo first")
    if payload.requireTrackedMask and not p.get("mask_ready"):
        raise HTTPException(409,"Build the person mask for this video and selection before rendering.")
    width,height=(640,384) if payload.resolution=="640x384" else (832,480)
    with materialize_media_paths([p.get("video_path") or ""]) as mapping:
        source_info=media_info(Path(resolve_media_path(p["video_path"]) or p["video_path"]))
    start_frame=payload.startFrame; end_frame=source_info["frames"]-1 if payload.endFrame is None else payload.endFrame
    if start_frame>=source_info["frames"] or end_frame<start_frame or end_frame>=source_info["frames"]: raise HTTPException(422,"Trim range must select source frames within the video")
    if payload.requireTrackedMask and not mask_range_matches_selection(int(p.get("mask_start_frame",0)),int(p.get("mask_end_frame",source_info["frames"]-1)),
                                                                       source_info["frames"],start_frame,end_frame):
        raise HTTPException(409,"Build and send the person mask for the same trim range selected for this render.")
    validate_creation_checklist(payload,p,start_frame,end_frame,source_info["frames"])
    # `guide_choice` is legacy state from the pre-PreparedReference flow. A
    # newly approved PreparedReference is the authoritative route and artifact;
    # older drafts and approval restores can legitimately leave guide_choice
    # unset even though the immutable artifact is current and approved. The
    # exact route, source revision and hashes are validated below.
    prepared=p.get("prepared_reference")
    if not prepared or not prepared.get("approved") or prepared.get("route")!=payload.referenceChoice:
        raise HTTPException(409,"Prepare and approve the exact appearance image and mask in Step 4 before rendering.")
    reference=Path(prepared.get("image_path") or "")
    reference_mask=Path(prepared.get("mask_path") or "")
    if not reference.is_file() or not reference_mask.is_file():
        raise HTTPException(409,"The approved prepared reference image/mask pair is missing. Rebuild it in Step 4.")
    actual_reference_hash=file_hash(reference)
    actual_reference_mask_hash=file_hash(reference_mask)
    if (not p.get("approved_reference_sha256") or not secrets.compare_digest(actual_reference_hash,p["approved_reference_sha256"])
            or not secrets.compare_digest(actual_reference_mask_hash,str(prepared.get("mask_sha256") or ""))):
        raise HTTPException(409,"The approved appearance image changed. Return to Step 4 and approve the current image again.")
    scale_match=(prepared.get("transform") or {}).get("sourceScaleMatch") or {}
    if scale_match.get("applied"):
        current_mask=Path(p.get("mask_path") or "")
        if (not p.get("mask_ready") or not current_mask.is_file()
                or not secrets.compare_digest(file_hash(current_mask),str(scale_match.get("sourceMaskSha256") or ""))):
            raise HTTPException(409,"The tracked person mask changed after the reference was size-matched. Rebuild and approve the reference again so the render keeps the actor's current size.")
    selected_points=points_for_trim(p["mask_points"],start_frame,end_frame)
    if not p.get("mask_ready") and not any(int(point.get("label",0))==1 for point in selected_points): raise HTTPException(409,"Add an Include mark inside the selected trim range")
    is_full_range=start_frame==0 and end_frame==source_info["frames"]-1
    expected_frames=end_frame-start_frame+1
    model_frames=scail2_legal_model_frames(expected_frames)
    tail_pad_frames=model_frames-expected_frames
    suffix="" if is_full_range else f"-f{start_frame}-{end_frame}"
    if tail_pad_frames: suffix+=f"-pad{model_frames}"
    control=derived_dir(project_id)/"control"/f"control-{width}x{height}{suffix}.mp4"
    settings=payload.model_dump()
    settings["endFrame"]=end_frame;settings["_maskPoints"]=selected_points
    settings["_controlPath"]=str(control)
    settings["_referencePath"]=str(reference)
    settings["_referenceMaskPath"]=str(reference_mask)
    settings["_preparedReferenceId"]=str(prepared["id"])
    settings["_preparedReferenceSha256"]=actual_reference_hash
    settings["_preparedReferenceMaskSha256"]=actual_reference_mask_hash
    settings["_referenceTransform"]=prepared.get("transform",{})
    settings["_referenceSourcePath"]=str(prepared.get("source_path") or "")
    settings["_referenceSourceSha256"]=str(prepared.get("source_sha256") or "")
    settings["_originalReferencePath"]=str(p["reference_path"])
    settings["_originalReferenceSha256"]=file_hash(Path(p["reference_path"]))
    settings["_referenceSourceRevision"]=str(prepared.get("source_revision") or "")
    settings["_approvedReferenceSha256"]=actual_reference_hash
    settings["_referenceApprovalSnapshot"]=dict(p.get("settings",{}).get("referenceApproval") or {})
    settings["_videoPath"]=p["video_path"]
    settings["_videoSha256"]=file_hash(Path(p["video_path"]))
    settings["_videoRevision"]=video_revision(p)
    settings["_controlSnapshotPath"]=str(p.get("control_path") or "")
    settings["_maskPointsSnapshot"]=list(p.get("mask_points") or [])
    settings["_sourceMediaRevision"]=p["media_revision"]
    if payload.requireTrackedMask or payload.requireChecklist:
        settings["requireTrackedMask"]=True
        settings["_verifiedMaskPath"]=p["mask_path"]
        settings["_verifiedMaskSha256"]=file_hash(Path(p["mask_path"]))
        settings["_verifiedMaskStartFrame"]=int(p.get("mask_start_frame",0))
        settings["_verifiedMaskEndFrame"]=int(p.get("mask_end_frame",source_info["frames"]-1))
    settings["_sourceFrames"]=expected_frames;settings["_modelFrames"]=model_frames;settings["_tailPadFrames"]=tail_pad_frames
    settings["_clientRequestHash"]=hashlib.sha256(_canonical_settings(payload.model_dump()).encode("utf-8")).hexdigest()
    if payload.standbyOnly:
        standby_id=save_render_standby(project_id,settings,p.get("name") or "SCAIL project",request.headers.get("idempotency-key"))
        return {"standbyId":standby_id,"projectId":project_id,"status":"ready"}
    jid=put_job(project_id,"render",settings,request.headers.get("idempotency-key"))
    return {"jobId":jid,"projectId":project_id}


def save_render_standby(project_id: str,settings: dict[str,Any],display_name: str,request_key: str | None) -> str:
    if not request_key: raise HTTPException(422,"A stable request key is required to save this render in the standby queue.")
    canonical=_canonical_settings(settings)
    request_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    item_id=uuid.uuid4().hex
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        prior=conn.execute("SELECT id,project_id,request_hash FROM render_standby WHERE request_key=?",(request_key,)).fetchone()
        if prior:
            if prior["project_id"]!=project_id or not secrets.compare_digest(str(prior["request_hash"]),request_hash):
                raise HTTPException(409,"This request key was used for different standby inputs. Review the project and try again.")
            return str(prior["id"])
        conn.execute("INSERT INTO render_standby(id,project_id,created,status,display_name,settings,request_key,request_hash) VALUES(?,?,?,'ready',?,?,?,?)",
                     (item_id,project_id,time.time(),str(display_name)[:200],canonical,request_key,request_hash))
    return item_id


def public_render_standby(row: Any) -> dict[str,Any]:
    settings=json.loads(row["settings"] or "{}")
    selected=int(settings.get("_sourceFrames") or 0)
    trim_start=int(settings.get("startFrame") or 0);trim_end=int(settings.get("endFrame") if settings.get("endFrame") is not None else trim_start+selected-1)
    return {"id":str(row["id"]),"projectId":str(row["project_id"]),"projectName":str(row["display_name"]),
            "created":float(row["created"]),"status":str(row["status"]),"jobId":str(row["job_id"] or ""),
            "jobStatus":str(row["job_status"] or ""),"frames":selected,"startFrame":trim_start,"endFrame":trim_end,
            "faceTargetMode":str(settings.get("faceTargetMode") or "selected_actor"),"faceModel":str(settings.get("faceModel") or ""),"seed":int(settings.get("seed",42017)),
            "upscale":bool(settings.get("autoUpscale")),"error":str(row["error"] or "")}


def validate_standby_snapshot(project_id: str,settings: dict[str,Any]) -> str | None:
    get_project(project_id)  # The project must still exist; its current media may change.
    for path_key,hash_key,label in (("_videoPath","_videoSha256","source video"),
                                    ("_referencePath","_preparedReferenceSha256","prepared reference"),
                                    ("_referenceMaskPath","_preparedReferenceMaskSha256","prepared reference mask"),
                                    ("_verifiedMaskPath","_verifiedMaskSha256","reviewed person mask")):
        value=str(settings.get(path_key) or "");expected=str(settings.get(hash_key) or "")
        if not value and path_key=="_verifiedMaskPath" and not settings.get("requireTrackedMask"): continue
        path=Path(value) if value else None
        if path is None or not path.is_file(): return f"The {label} expired or is missing. Reopen the project, rebuild or upload it, review it, and add the render again."
        if not expected or not secrets.compare_digest(file_hash(path),expected):
            return f"The {label} changed after preparation. Reopen the project, review the current inputs, and add the render again."
    approval=settings.get("_referenceApprovalSnapshot") or {}
    if (not settings.get("_sourceMediaRevision") or not settings.get("_preparedReferenceId")
            or approval.get("artifactId")!=settings.get("_preparedReferenceId")
            or approval.get("imageSha256")!=settings.get("_preparedReferenceSha256")
            or approval.get("maskSha256")!=settings.get("_preparedReferenceMaskSha256")):
        return "The saved reference approval is missing or does not match its prepared image and mask. Review it and add the render again."
    try: prepared=get_prepared_reference(str(settings["_preparedReferenceId"]),project_id)
    except HTTPException: return "The saved prepared-reference record is missing. Review the reference and add the render again."
    if (prepared.get("status")!="ready" or prepared.get("image_sha256")!=settings["_preparedReferenceSha256"]
            or prepared.get("mask_sha256")!=settings["_preparedReferenceMaskSha256"]):
        return "The saved prepared-reference record changed. Review the reference and add the render again."
    if settings.get("sourceFace"):
        original=Path(str(settings.get("_originalReferencePath") or ""))
        digest=str(settings.get("_originalReferenceSha256") or "")
        if not original.is_file() or not digest or not secrets.compare_digest(file_hash(original),digest):
            return "The original photo for FaceForge is missing from this saved render. Review it and add the render again."
    return None


def launch_render_standby(standby_id: str) -> dict[str,Any]:
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row=conn.execute("SELECT * FROM render_standby WHERE id=?",(standby_id,)).fetchone()
        if row is None: raise HTTPException(404,"Standby render not found")
        if row["status"]=="submitted" and row["job_id"]:
            job=conn.execute("SELECT status FROM jobs WHERE id=?",(row["job_id"],)).fetchone()
            return {"id":standby_id,"jobId":str(row["job_id"]),"status":"submitted","jobStatus":str(job["status"] if job else "unknown")}
        if row["status"] not in ("ready","stale","failed"):
            raise HTTPException(409,f"This standby render is {row['status']} and cannot be started right now.")
        settings=json.loads(row["settings"] or "{}")
        conn.execute("UPDATE render_standby SET status='starting',error='' WHERE id=?",(standby_id,))
        project_id=str(row["project_id"]);launch_key=f"standby-render-{standby_id}"
    issue=validate_standby_snapshot(project_id,settings)
    if issue:
        with db() as conn: conn.execute("UPDATE render_standby SET status='stale',error=? WHERE id=?",(issue,standby_id))
        return {"id":standby_id,"status":"stale","error":issue}
    try:
        job_id=put_job(project_id,"render",{**settings,"_standbySnapshot":True},launch_key)
    except Exception as exc:
        with db() as conn: conn.execute("UPDATE render_standby SET status='failed',error=? WHERE id=?",(str(exc)[:500],standby_id))
        raise
    with db() as conn:
        conn.execute("UPDATE render_standby SET status='submitted',job_id=?,error='' WHERE id=?",(job_id,standby_id))
    with db() as conn: job=conn.execute("SELECT status FROM jobs WHERE id=?",(job_id,)).fetchone()
    return {"id":standby_id,"jobId":job_id,"status":"submitted","jobStatus":str(job["status"] if job else "queued")}


@app.get("/api/v1/render-standby")
def list_render_standby(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        rows=conn.execute("SELECT s.*,j.status AS job_status FROM render_standby s LEFT JOIN jobs j ON j.id=s.job_id WHERE s.status!='removed' ORDER BY s.created DESC LIMIT 100").fetchall()
    # Repair only entries rejected by the old project-revision check. Never
    # start work here, and do not revive missing or altered snapshots.
    for row in rows:
        if row["status"]=="stale" and str(row["error"] or "").startswith("Project media changed after this render was prepared."):
            issue=validate_standby_snapshot(str(row["project_id"]),json.loads(row["settings"] or "{}"))
            if issue is None:
                with db() as conn:
                    conn.execute("UPDATE render_standby SET status='ready',error='' WHERE id=? AND status='stale' AND error=?",(row["id"],row["error"]))
    with db() as conn:
        rows=conn.execute("SELECT s.*,j.status AS job_status FROM render_standby s LEFT JOIN jobs j ON j.id=s.job_id WHERE s.status!='removed' ORDER BY s.created DESC LIMIT 100").fetchall()
    return [public_render_standby(row) for row in rows]


@app.post("/api/v1/render-standby/{standby_id}/start")
def start_render_standby(standby_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    return launch_render_standby(standby_id)


@app.post("/api/v1/render-standby/start-all")
def start_all_render_standby(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        rows=conn.execute("SELECT id FROM render_standby WHERE status IN ('ready','failed') ORDER BY created").fetchall()
    results=[launch_render_standby(str(row["id"])) for row in rows]
    return {"submitted":sum(item["status"]=="submitted" for item in results),"results":results}


@app.delete("/api/v1/render-standby/{standby_id}")
def remove_render_standby(standby_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        row=conn.execute("SELECT status FROM render_standby WHERE id=?",(standby_id,)).fetchone()
        if row is None: raise HTTPException(404,"Standby render not found")
        if row["status"]=="submitted": raise HTTPException(409,"This render has already joined the GPU job queue; cancel it from Jobs if needed.")
        conn.execute("UPDATE render_standby SET status='removed' WHERE id=?",(standby_id,))
    return {"removed":True,"id":standby_id}


@app.post("/api/v1/projects/{project_id}/finish")
def finish(project_id: str,request: Request,sourceFace: bool=False,faceModel: str | None=None,targetSlot: int | None=None,
           rawArtifactId: str | None=None,rawSha256: str | None=None,scanId: str | None=None,
           upscale: bool=True,inputArtifactId: str | None=None,candidateId: str | None=None,candidateIds: str | None=None,
           faceTargetMode: str="selected_actor",
           x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); p=get_project(project_id)
    if rawArtifactId:
        raw=resolve_output_artifact(rawArtifactId)
        if raw.get("project_id")!=project_id or raw.get("kind")!="raw": raise HTTPException(404,"Selected raw render does not belong to this project")
    else:
        try: raw=resolve_latest_output_artifact(project_id,"raw")
        except HTTPException:
            if not p.get("raw_path"): raise HTTPException(409,"The raw SCAIL video is not complete")
            path=Path(p["raw_path"]);raw={"id":"legacy","project_id":project_id,"path":str(path),"sha256":file_hash(path)}
    if rawSha256 and not secrets.compare_digest(str(raw["sha256"]),rawSha256):
        raise HTTPException(409,"This result changed after face detection. Scan the selected render again.")
    if faceTargetMode not in {"selected_actor","all_female"}:
        raise HTTPException(422,"Choose a supported FaceForge target mode.")
    if faceTargetMode == "all_female" and (not faceModel or sourceFace):
        raise HTTPException(422,"All-female FaceForge mode requires one saved FaceForge identity.")
    if faceModel and sourceFace: raise HTTPException(422,"Choose one FaceForge identity for this result.")
    if not upscale and not (faceModel or sourceFace): raise HTTPException(422,"Choose FaceForge or 2× upscaling.")
    if inputArtifactId and (faceModel or sourceFace or not upscale):
        raise HTTPException(422,"An existing FaceForge output can only be used as the input to a 2× upscale.")
    descriptor_path=None;descriptor_sha="";selected_candidate="";selected_candidates=[]
    if faceModel or sourceFace:
        if faceTargetMode != "all_female":
            if targetSlot is None or not scanId: raise HTTPException(409,"Choose a detected face from this render before applying FaceForge.")
            with db() as conn:
                scan=conn.execute("SELECT * FROM face_scans WHERE id=? AND project_id=? AND raw_artifact_id=?",(scanId,project_id,str(raw["id"]))).fetchone()
            if scan is None or not secrets.compare_digest(str(scan["raw_sha256"]),str(raw["sha256"])):
                raise HTTPException(409,"The face selection belongs to another or changed render. Scan this result again.")
            candidates=json.loads(scan["people_json"] or "[]")
            selected=next((person for person in candidates if int(person.get("slotId",-1))==int(targetSlot)),None)
            if selected is None:
                raise HTTPException(422,"The selected face track is not present in this scan.")
            selected_candidate=str(selected.get("candidateId") or "")
            if not selected_candidate or (candidateId and not secrets.compare_digest(selected_candidate,candidateId)):
                raise HTTPException(409,"The selected face belongs to an older scan. Detect faces again and choose the person.")
            requested_candidates=[value.strip() for value in str(candidateIds or "").split(",") if value.strip()]
            if requested_candidates:
                if len(requested_candidates)!=len(set(requested_candidates)) or selected_candidate not in requested_candidates:
                    raise HTTPException(422,"Face candidate selection must contain unique IDs and include the primary selected face.")
                available={str(person.get("candidateId") or "") for person in candidates}
                if not set(requested_candidates).issubset(available):
                    raise HTTPException(422,"One or more selected face variants are not part of this exact scan.")
                selected_candidates=requested_candidates
            else:
                selected_candidates=[selected_candidate]
            descriptor_path=project_dir(project_id)/"face-scans"/f"{scanId}.json"
            if not descriptor_path.is_file(): raise HTTPException(409,"This face scan is missing its saved identity. Detect faces again and choose the person.")
            descriptor_sha=str(scan["descriptor_sha256"] or "")
            if not descriptor_sha or not secrets.compare_digest(file_hash(descriptor_path),descriptor_sha):
                raise HTTPException(409,"The saved face scan changed. Detect faces again and choose the person.")
    raw_path=Path(raw["path"])
    if not raw_path.is_file() or not secrets.compare_digest(file_hash(raw_path),str(raw["sha256"])):
        raise HTTPException(409,"This raw render changed before finishing. Refresh Results and scan it again.")
    source=raw
    if inputArtifactId:
        source=resolve_output_artifact(inputArtifactId)
        if source.get("project_id")!=project_id or source.get("kind")!="face" or source.get("source_artifact_id")!=raw["id"]:
            raise HTTPException(409,"That FaceForge video does not belong to this raw render. Refresh Results and choose the correct video.")
    raw_job_settings={}
    if raw.get("job_id"):
        with db() as conn: row=conn.execute("SELECT settings FROM jobs WHERE id=?",(raw["job_id"],)).fetchone()
        if row:
            try: raw_job_settings=json.loads(row["settings"] or "{}")
            except (TypeError,ValueError,json.JSONDecodeError): pass
    settings={"sourceFace":sourceFace,"faceModel":faceModel,"targetSlot":targetSlot,"faceTargetMode":faceTargetMode,"_scanId":scanId,
              "_sourceArtifactId":raw["id"],"_inputArtifactId":source["id"],"_sourcePath":source["path"],"_sourceSha256":source["sha256"],
              "_rawPath":raw["path"],"_upscale":upscale,"_videoPath":raw_job_settings.get("_videoPath") or p.get("video_path"),"_videoSha256":raw_job_settings.get("_videoSha256") or "",
              "_candidateId":selected_candidate,"_scanDescriptorPath":str(descriptor_path) if descriptor_path else "","_scanDescriptorSha256":descriptor_sha,
              "_candidateIds":selected_candidates,
              "_faceReferencePath":raw_job_settings.get("_originalReferencePath") or (raw_job_settings.get("_referencePath") if not sourceFace else "") or (p.get("reference_path") if not raw_job_settings.get("_standbySnapshot") else "")}
    settings["_clientRequestHash"]=hashlib.sha256(_canonical_settings(settings).encode("utf-8")).hexdigest()
    idem=request.headers.get("idempotency-key") if request else None
    jid=put_job(project_id,"finish",settings,idem)
    return {"jobId":jid,"rawArtifactId":raw["id"]}


def queue_all_female_face_finish(render_job_id: str) -> str:
    """Queue all-female FaceForge directly, without a separate face-selection scan."""
    from types import SimpleNamespace
    with db() as conn:
        row=conn.execute("SELECT project_id,settings FROM jobs WHERE id=? AND kind='render' AND status='complete'",(render_job_id,)).fetchone()
    if not row:
        raise RuntimeError("The completed render record is unavailable for FaceForge finishing.")
    render_settings=json.loads(row["settings"] or "{}")
    face_model=render_settings.get("faceModel")
    if render_settings.get("faceTargetMode")!="all_female" or not face_model or render_settings.get("sourceFace"):
        raise RuntimeError("The saved render does not contain a valid all-female FaceForge request.")
    raw=resolve_latest_output_artifact(str(row["project_id"]),"raw",render_job_id)
    request=SimpleNamespace(headers={"idempotency-key":"auto-all-female-finish-"+render_job_id})
    result=finish(str(row["project_id"]),request,sourceFace=False,faceModel=face_model,targetSlot=None,
        rawArtifactId=str(raw["id"]),rawSha256=str(raw["sha256"]),upscale=bool(render_settings.get("autoUpscale")),
        faceTargetMode="all_female",x_scail_token=TOKEN)
    return str(result["jobId"])


@app.get("/api/v1/face-library")
def face_library(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    import urllib.request
    faces=saved_face_model_names()
    try:
        with urllib.request.urlopen(FACEFORGE+"/status",timeout=5) as r: status=json.loads(r.read())
        faces=sorted(set(faces)|set(map(str,status.get("faceModels",[]))))
        ready=bool(status.get("faceForgeReady")) and bool(status.get("scailFaceScanJobs"))
    except Exception:
        ready=False
    return {"ready":ready,"message":"" if ready else "FaceForge Bridge is offline or needs its update. Start or restart it on the PC before swapping.","faces":[{"id":name,"name":name} for name in faces],"restorationDefault":False}


@app.get("/api/v1/face-library/preview")
def face_library_preview(name: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    if Path(name).name!=name or name not in saved_face_model_names(): raise HTTPException(404,"Saved FaceForge identity not found.")
    path=FACEFORGE_MODELS/name
    try:
        import io
        import numpy as np
        from PIL import Image
        from safetensors import safe_open
        with safe_open(str(path),framework="np") as tensors:
            if "face_crop" not in tensors.keys(): raise HTTPException(404,"This older saved identity does not include a preview.")
            crop=np.asarray(tensors.get_tensor("face_crop"))
        if crop.ndim!=3 or crop.shape[2]!=3 or crop.size==0: raise HTTPException(409,"The saved identity preview is invalid.")
        image=Image.fromarray(np.clip(crop,0,255).astype(np.uint8)[:,:,::-1].copy())
        output=io.BytesIO();image.save(output,format="JPEG",quality=90)
        return Response(output.getvalue(),media_type="image/jpeg",headers={"Cache-Control":"private, max-age=3600","X-Identity-SHA256":file_hash(path)})
    except HTTPException: raise
    except Exception as exc: raise HTTPException(409,"The saved identity preview could not be opened.") from exc


@app.post("/api/v1/projects/{project_id}/face-target-jobs")
def queue_face_targets(project_id: str,request: Request,rawArtifactId: str,rawSha256: str,
                       x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    raw=resolve_output_artifact(rawArtifactId)
    if raw.get("project_id")!=project_id or raw.get("kind")!="raw": raise HTTPException(404,"Selected raw render does not belong to this project")
    if not secrets.compare_digest(str(raw["sha256"]),rawSha256): raise HTTPException(409,"This result changed. Refresh it before detecting faces.")
    fingerprint=hashlib.sha256((rawArtifactId+":"+rawSha256).encode()).hexdigest()
    jid=put_job(project_id,"face_scan",{"_sourceArtifactId":rawArtifactId,"_sourceSha256":rawSha256,"_clientRequestHash":fingerprint},request.headers.get("idempotency-key"))
    return {"jobId":jid,"rawArtifactId":rawArtifactId}


def lookup_bridge_face_scan(job_id: str) -> dict[str,Any] | None:
    import urllib.request, urllib.error
    try:
        with urllib.request.urlopen(FACEFORGE+"/face-scans/by-request/"+job_id,timeout=5) as response: return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code==404: return None
        raise


def _perform_face_targets(project_id: str,rawArtifactId: str | None=None,rawSha256: str | None=None,x_scail_token: str | None=None,jobId: str | None=None):
    authenticate(x_scail_token); p=get_project(project_id)
    if rawArtifactId:
        raw=resolve_output_artifact(rawArtifactId)
        if raw.get("project_id")!=project_id or raw.get("kind")!="raw": raise HTTPException(404,"Selected raw render does not belong to this project")
        source=Path(raw["path"]);raw_id=str(raw["id"]);digest=str(raw["sha256"])
    else:
        source=Path(p["raw_path"]) if p.get("raw_path") else None
        if source is None or not source.is_file(): raise HTTPException(409,"Finish the SCAIL render first")
        raw_id="legacy";digest=file_hash(source)
    if rawSha256 and not secrets.compare_digest(digest,rawSha256): raise HTTPException(409,"This result changed. Refresh the card before scanning faces.")
    if not source.is_file() or not secrets.compare_digest(file_hash(source),digest): raise HTTPException(409,"The selected raw render changed. Refresh Results before scanning faces.")
    if jobId:
        with db() as conn: job=conn.execute("SELECT project_id,kind,settings FROM jobs WHERE id=?",(jobId,)).fetchone()
        try: scan_settings=json.loads(job["settings"] or "{}") if job else {}
        except (TypeError,ValueError,json.JSONDecodeError): scan_settings={}
        if not job or job["project_id"]!=project_id or job["kind"]!="face_scan" or scan_settings.get("_sourceArtifactId")!=raw_id:
            raise HTTPException(409,"This face-detection job does not match the selected render.")
    import urllib.request
    private_result=None
    try:
        if jobId:
            found=lookup_bridge_face_scan(jobId)
            if not found:
                payload={"videoBase64":base64.b64encode(source.read_bytes()).decode("ascii"),"videoExtension":".mp4","externalJobId":jobId}
                request=urllib.request.Request(FACEFORGE+"/video-people-async",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},method="POST")
                with urllib.request.urlopen(request,timeout=180) as response: found=json.loads(response.read())
            bridge_id=str(found.get("jobId") or "")
            if not found.get("ok") or not re.fullmatch(r"\d{8}_\d{6}_[0-9a-f]{8}",bridge_id): raise RuntimeError("The FaceForge bridge did not return a valid face-detection job ID.")
            with db() as conn: conn.execute("INSERT INTO worker_handles(job_id,bridge_job_id) VALUES(?,?) ON CONFLICT(job_id) DO UPDATE SET bridge_job_id=excluded.bridge_job_id",(jobId,bridge_id))
            last_message="";last_event=0.0
            while True:
                with urllib.request.urlopen(FACEFORGE+"/jobs/"+bridge_id,timeout=30) as response: state=json.loads(response.read())
                progress_message=str(state.get("progress") or state.get("state") or "Detecting faces")
                if progress_message!=last_message or time.monotonic()-last_event>=15:
                    event(jobId,"detecting",.1,progress_message);last_message=progress_message;last_event=time.monotonic()
                if state.get("state")=="done": break
                if state.get("state") in ("failed","canceled"): raise RuntimeError(state.get("error") or "Face detection failed")
                time.sleep(2)
            private_result=FACEFORGE_PRIVATE_SCANS/f"{bridge_id}.json"
            if not private_result.is_file(): raise RuntimeError("Face detection finished without its saved result. Retry detection.")
            result=json.loads(private_result.read_text(encoding="utf-8"))
        else:
            payload={"videoBase64":base64.b64encode(source.read_bytes()).decode("ascii"),"videoExtension":".mp4"}
            request=urllib.request.Request(FACEFORGE+"/video-people",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},method="POST")
            with urllib.request.urlopen(request,timeout=3600) as response: result=json.loads(response.read())
    except Exception as exc: raise HTTPException(503,"Face track scan failed: "+str(exc))
    if not result.get("ok"): raise HTTPException(500,result.get("error","Face track scan failed"))
    import math
    people=result.get("people",[])
    scan_id=uuid.uuid4().hex
    fps=media_info(source)["fps"]
    private_people=[]
    for person in people:
        embedding=person.pop("embedding",None)
        if not isinstance(embedding,list) or len(embedding)!=512 or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in embedding):
            raise HTTPException(502,"Face detection could not save a stable face identity. Restart FaceForge Bridge and scan this result again.")
        person["candidateId"]=uuid.uuid4().hex
        frame=int(person.get("frameNumber",0));person["timestampSeconds"]=frame/max(fps,.001)
        private_people.append({**person,"embedding":embedding})
    auto_slot=result.get("unambiguousTargetSlot")
    auto_person=next((person for person in people if isinstance(auto_slot,int) and not isinstance(auto_slot,bool) and int(person.get("slotId",-1))==auto_slot),None)
    auto_candidate=str(auto_person["candidateId"]) if auto_person else ""
    scan_dir=project_dir(project_id)/"face-scans"
    scan_dir.mkdir(parents=True,exist_ok=True)
    descriptor=scan_dir/f"{scan_id}.json"
    temporary=descriptor.with_suffix(".tmp")
    temporary.write_text(json.dumps({"version":1,"scanId":scan_id,"jobId":jobId,"rawArtifactId":raw_id,"rawSha256":digest,"candidates":private_people,"unambiguousCandidateId":auto_candidate,"unambiguousTargetSlot":auto_slot if auto_person else None,"autoEvidence":result.get("autoEvidence",{})},separators=(",",":")),encoding="utf-8")
    os.replace(temporary,descriptor)
    with db() as conn:
        conn.execute("INSERT INTO face_scans(id,project_id,raw_artifact_id,raw_sha256,people_json,created,job_id,descriptor_sha256) VALUES(?,?,?,?,?,?,?,?)",
                     (scan_id,project_id,raw_id,digest,json.dumps(people,separators=(",",":")),time.time(),jobId,file_hash(descriptor)))
    if private_result:
        try: private_result.unlink(missing_ok=True)
        except OSError: logger.warning("Could not remove consumed temporary face-scan result for job %s",jobId)
    return {"scanId":scan_id,"rawArtifactId":raw_id,"rawSha256":digest,"fps":fps,"people":people,"unambiguousCandidateId":auto_candidate,"unambiguousTargetSlot":auto_slot if auto_person else None,"message":result.get("message","")}


@app.post("/api/v1/projects/{project_id}/face-targets")
def face_targets(project_id: str,rawArtifactId: str | None=None,rawSha256: str | None=None,x_scail_token: str | None=Header(default=None)):
    """Keep older clients working while sharing the single GPU worker lock."""
    authenticate(x_scail_token)
    if _queue_loop is None or not _queue_loop.is_running(): raise HTTPException(503,"The PC job queue is not ready. Retry face detection shortly.")
    async def run_legacy_scan():
        with db() as conn: recovery=conn.execute("SELECT 1 FROM jobs WHERE status='interrupted' LIMIT 1").fetchone()
        if recovery: raise HTTPException(409,"The PC is checking an interrupted worker. Open Jobs before starting face detection.")
        if _worker_lock.locked(): raise HTTPException(409,"The PC is processing another job. Wait for it to finish, then detect faces again.")
        async with _worker_lock:
            return await asyncio.to_thread(_perform_face_targets,project_id,rawArtifactId,rawSha256,x_scail_token)
    return asyncio.run_coroutine_threadsafe(run_legacy_scan(),_queue_loop).result(timeout=3700)


@app.get("/api/v1/projects/{project_id}/face-scans/{scan_id}")
def get_face_scan(project_id: str,scan_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn: row=conn.execute("SELECT * FROM face_scans WHERE id=? AND project_id=?",(scan_id,project_id)).fetchone()
    if row is None: raise HTTPException(404,"Face detection for this result is unavailable. Scan the selected render again.")
    scan=dict(row)
    try: people=json.loads(scan.pop("people_json") or "[]")
    except (TypeError,ValueError,json.JSONDecodeError): people=[]
    raw=resolve_output_artifact(str(scan["raw_artifact_id"]))
    if raw.get("project_id")!=project_id or raw.get("kind")!="raw" or not secrets.compare_digest(str(raw["sha256"]),str(scan["raw_sha256"])):
        raise HTTPException(409,"The render changed after face detection. Scan the selected result again.")
    return {"scanId":scan_id,"rawArtifactId":scan["raw_artifact_id"],"rawSha256":scan["raw_sha256"],"people":people}


def queue_unambiguous_face_finish(scan_job_id: str) -> str | None:
    """Resume only a single-frame-sequence target proven unambiguous by the saved scan."""
    from types import SimpleNamespace
    with db() as conn:
        job=conn.execute("SELECT * FROM jobs WHERE id=? AND kind='face_scan' AND status='complete'",(scan_job_id,)).fetchone()
    if not job: return None
    try: scan_settings=json.loads(job["settings"] or "{}")
    except (TypeError,ValueError,json.JSONDecodeError): return None
    render_id=scan_settings.get("_renderJobId");scan_id=scan_settings.get("_faceScanId")
    if not render_id or not scan_id: return None
    with db() as conn:
        render=conn.execute("SELECT settings FROM jobs WHERE id=? AND project_id=? AND kind='render' AND status='complete'",(render_id,job["project_id"])).fetchone()
        scan=conn.execute("SELECT * FROM face_scans WHERE id=? AND job_id=? AND project_id=?",(scan_id,scan_job_id,job["project_id"])).fetchone()
    if not render or not scan: return None
    try: render_settings=json.loads(render["settings"] or "{}")
    except (TypeError,ValueError,json.JSONDecodeError): return None
    if not render_settings.get("orchestratedFinishing") or not (render_settings.get("faceModel") or render_settings.get("sourceFace")): return None
    raw=resolve_output_artifact(str(scan["raw_artifact_id"]))
    if raw.get("job_id")!=render_id or not secrets.compare_digest(str(raw["sha256"]),str(scan["raw_sha256"])): return None
    with db() as conn:
        already=conn.execute("SELECT 1 FROM output_artifacts WHERE project_id=? AND source_artifact_id=? AND kind='face' LIMIT 1",(job["project_id"],raw["id"])).fetchone()
    if already: return None
    descriptor=project_dir(str(job["project_id"]))/"face-scans"/f"{scan_id}.json"
    if not descriptor.is_file() or not scan["descriptor_sha256"] or not secrets.compare_digest(file_hash(descriptor),str(scan["descriptor_sha256"])): return None
    data=json.loads(descriptor.read_text(encoding="utf-8"))
    candidate=str(data.get("unambiguousCandidateId") or "");slot=data.get("unambiguousTargetSlot")
    if not candidate or not isinstance(slot,int) or isinstance(slot,bool): return None
    request=SimpleNamespace(headers={"idempotency-key":"auto-face-finish-"+scan_job_id})
    result=finish(str(job["project_id"]),request,sourceFace=bool(render_settings.get("sourceFace")),
        faceModel=render_settings.get("faceModel"),targetSlot=slot,rawArtifactId=str(raw["id"]),
        rawSha256=str(raw["sha256"]),scanId=str(scan_id),upscale=bool(render_settings.get("autoUpscale")),
        candidateId=candidate,x_scail_token=TOKEN)
    return str(result["jobId"])


@app.get("/api/v1/jobs")
def jobs(x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn: rows=conn.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 100").fetchall()
    return [public_job(x) for x in rows]


@app.get("/api/v1/jobs/{job_id}")
def job_status(job_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    with db() as conn:
        row=conn.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
        events=conn.execute("SELECT at,stage,progress,message FROM events WHERE job_id=? ORDER BY id DESC LIMIT 50",(job_id,)).fetchall()
    if row is None: raise HTTPException(404,"Job not found")
    return {"job":public_job(row),"events":[dict(x) for x in events]}


def resolve_output_artifact(artifact_id: str) -> dict[str,Any]:
    with db() as conn: row=conn.execute("SELECT * FROM output_artifacts WHERE id=?",(artifact_id,)).fetchone()
    if row is None: raise HTTPException(404,"Output artifact not found")
    artifact=dict(row);path=Path(artifact["path"])
    if not path.is_file():
        raise HTTPException(409,"This saved output is missing. Refresh Results and contact support if it repeats.")
    stat=path.stat();signature=(stat.st_size,stat.st_mtime_ns,str(artifact["sha256"]))
    cache_key=str(path.resolve())+"::"+str(artifact["sha256"])
    cached=_verified_artifact_files.get(cache_key)
    if cached is None or cached[:3]!=signature:
        is_valid=secrets.compare_digest(file_hash(path),str(artifact["sha256"]))
        _verified_artifact_files[cache_key]=(signature[0],signature[1],signature[2],is_valid)
        if len(_verified_artifact_files)>256: _verified_artifact_files.pop(next(iter(_verified_artifact_files)))
    elif len(cached)>3: is_valid=cached[3]
    else: is_valid=True
    if not is_valid:
        raise HTTPException(409,"This saved output failed its integrity check. Refresh Results and contact support if it repeats.")
    return artifact


def ensure_result_preview_cache(source: Path, cache_dir: Path, indices: list[int], fps: float) -> list[Path]:
    """Create selected immutable preview frames once and persist a completion manifest."""
    cache_dir.mkdir(parents=True,exist_ok=True)
    expected=[cache_dir/f"frame-{i+1:02d}.jpg" for i in range(len(indices))]
    manifest_path=cache_dir/"manifest.json"
    with _preview_generation_lock:
        if manifest_path.is_file() and all(p.is_file() and p.stat().st_size>0 for p in expected):
            return expected
        for old in cache_dir.glob("frame-*.jpg"): old.unlink(missing_ok=True)
        selector="+".join(f"eq(n\\,{index})" for index in indices)
        pattern=cache_dir/"frame-%02d.jpg"
        _run([str(FFMPEG),"-hide_banner","-loglevel","error","-i",str(source),"-vf",f"select='{selector}',scale='min(960,iw)':-2","-vsync","0","-frames:v",str(len(indices)),"-q:v","3",str(pattern)])
        if not all(p.is_file() and p.stat().st_size>0 for p in expected):
            raise HTTPException(500,"Preview extraction did not produce all requested frames")
        temp=manifest_path.with_suffix(".json.tmp")
        temp.write_text(json.dumps({"version":1,"frames":[{"index":idx,"timestampSeconds":idx/max(fps,.001),"file":path.name} for idx,path in zip(indices,expected)]},separators=(",",":")),encoding="utf-8")
        temp.replace(manifest_path)
    return expected


@app.get("/api/v1/output-artifacts/{artifact_id}/file")
def output_artifact_file(artifact_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token);artifact=resolve_output_artifact(artifact_id);path=Path(artifact["path"])
    return FileResponse(path,filename=path.name,headers={"Cache-Control":"private, no-store","X-Artifact-SHA256":artifact["sha256"]})


@app.get("/api/v1/output-artifacts/{artifact_id}/reference-preview")
def output_reference_preview(artifact_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token);artifact=resolve_output_artifact(artifact_id)
    if artifact.get("kind")!="raw": raise HTTPException(404,"Reference preview is only available for a raw render.")
    with db() as conn: job=conn.execute("SELECT settings FROM jobs WHERE id=? AND project_id=?",(artifact["job_id"],artifact["project_id"])).fetchone()
    try: settings=json.loads(job["settings"] or "{}") if job else {}
    except (TypeError,ValueError,json.JSONDecodeError): settings={}
    source=str(settings.get("_referencePath") or "");expected=str(settings.get("_preparedReferenceSha256") or settings.get("_approvedReferenceSha256") or "")
    path=Path(source) if source else None
    if path is None or not path.is_file() or not expected or not secrets.compare_digest(file_hash(path),expected):
        raise HTTPException(409,"The exact reference for this render is unavailable. Choose a saved FaceForge identity instead.")
    return FileResponse(path,headers={"Cache-Control":"private, max-age=3600","X-Reference-SHA256":expected})


@app.get("/api/v1/output-artifacts/{artifact_id}/previews")
def output_artifact_previews(artifact_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token);artifact=resolve_output_artifact(artifact_id);source=Path(artifact["path"])
    info=media_info(source);count=info["frames"]
    indices=result_preview_indices(count,1)
    target=project_dir(artifact["project_id"])/"previews"/f"artifact-{artifact_id}-{artifact['sha256'][:20]}-1f-v2"
    ensure_result_preview_cache(source,target,indices,float(info["fps"]))
    raw_artifact=artifact
    if artifact.get("kind")!="raw" and artifact.get("source_artifact_id"):
        try: raw_artifact=resolve_output_artifact(str(artifact["source_artifact_id"]))
        except HTTPException: raw_artifact=artifact
    metadata_path=metadata_path_for(Path(raw_artifact["path"]))
    metadata={}
    if metadata_path.is_file():
        try: metadata=json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError,ValueError): metadata={}
    source_preview=None
    try:
        source_preview=ensure_artifact_source_preview(raw_artifact)
    except (HTTPException,OSError,ValueError,KeyError,TypeError,RuntimeError):
        # The source can expire independently of the rendered artifact. Keep the
        # rendered first-frame preview available and report sourcePreview as null.
        source_preview=None
    return JSONResponse({"artifactId":artifact_id,"kind":artifact["kind"],"artifactSha256":artifact["sha256"],"width":info["width"],"height":info["height"],"metadata":metadata,
        "sourcePreview":source_preview,
        "frames":[{"index":index,"timestampSeconds":index/max(info["fps"],.001),"url":f"/api/v1/output-artifacts/{artifact_id}/previews/{n}"} for n,index in enumerate(indices)]},headers={"Cache-Control":"private, max-age=31536000, immutable"})


def ensure_artifact_source_preview(raw_artifact: dict[str,Any]) -> dict[str,Any]:
    """Cache the exact first selected source frame associated with a raw render."""
    with db() as conn:
        job=conn.execute("SELECT settings FROM jobs WHERE id=? AND project_id=?",(raw_artifact["job_id"],raw_artifact["project_id"])).fetchone()
    if job is None: raise HTTPException(404,"Source render settings are unavailable")
    try: settings=json.loads(job["settings"] or "{}")
    except (TypeError,ValueError,json.JSONDecodeError): settings={}
    source_value=str(settings.get("_videoPath") or "")
    expected_hash=str(settings.get("_videoSha256") or "")
    source=Path(source_value) if source_value else None
    if source is None or not source.is_file(): raise HTTPException(404,"The source video is no longer available")
    if not expected_hash or not secrets.compare_digest(file_hash(source),expected_hash):
        raise HTTPException(409,"The source video changed or failed its integrity check")
    source_info=media_info(source)
    source_index=int(settings.get("sourceTrimStartFrame",settings.get("startFrame",0)))
    if source_index<0 or source_index>=int(source_info["frames"]):
        raise HTTPException(409,"The selected source frame is outside the original clip")
    cache_key=f"source-{expected_hash[:20]}-frame-{source_index}-v1"
    cache_dir=project_dir(str(raw_artifact["project_id"]))/"previews"/cache_key
    ensure_result_preview_cache(source,cache_dir,[source_index],float(source_info["fps"]))
    return {"index":source_index,"timestampSeconds":source_index/max(float(source_info["fps"]),.001),
            "url":f"/api/v1/output-artifacts/{raw_artifact['id']}/source-preview"}


@app.get("/api/v1/output-artifacts/{artifact_id}/source-preview")
def output_artifact_source_preview(artifact_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token);artifact=resolve_output_artifact(artifact_id)
    raw_artifact=artifact
    if artifact.get("kind")!="raw" and artifact.get("source_artifact_id"):
        raw_artifact=resolve_output_artifact(str(artifact["source_artifact_id"]))
    source_preview=ensure_artifact_source_preview(raw_artifact)
    settings_job=None
    with db() as conn:
        settings_job=conn.execute("SELECT settings FROM jobs WHERE id=? AND project_id=?",(raw_artifact["job_id"],raw_artifact["project_id"])).fetchone()
    settings=json.loads(settings_job["settings"] or "{}") if settings_job else {}
    source=Path(str(settings.get("_videoPath") or ""));video_hash=str(settings.get("_videoSha256") or "")
    cache_dir=project_dir(str(raw_artifact["project_id"]))/"previews"/f"source-{video_hash[:20]}-frame-{source_preview['index']}-v1"
    path=cache_dir/"frame-01.jpg"
    if not path.is_file(): raise HTTPException(404,"Request the preview manifest first")
    return FileResponse(path,media_type="image/jpeg",headers={"Cache-Control":"private, max-age=31536000, immutable","X-Source-Video-SHA256":video_hash})


@app.get("/api/v1/output-artifacts/{artifact_id}/previews/{preview_index}")
def output_artifact_preview_frame(artifact_id: str,preview_index: int,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token);artifact=resolve_output_artifact(artifact_id)
    if preview_index!=0: raise HTTPException(404,"Only the first rendered frame is available in the static preview")
    target=project_dir(artifact["project_id"])/"previews"/f"artifact-{artifact_id}-{artifact['sha256'][:20]}-1f-v2"/"frame-01.jpg"
    if not target.is_file(): raise HTTPException(404,"Request the preview manifest first")
    return FileResponse(target,media_type="image/jpeg",headers={"Cache-Control":"private, max-age=31536000, immutable","X-Artifact-SHA256":artifact["sha256"]})


@app.get("/api/v1/projects/{project_id}/result/{kind}")
def result(project_id: str,kind: str,sha256: str | None=None,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); p=get_project(project_id)
    mapping={"reference":p.get("reference_path"),"raw":p.get("raw_path"),"face":p.get("face_path"),"upscaled":p.get("upscale_path"),"guide":p.get("guide_path"),"spec":str(spec_path_for(p["raw_path"])) if p.get("raw_path") else None,"settings":str(metadata_path_for(p["raw_path"])) if p.get("raw_path") else None}
    path=Path(mapping[kind]) if kind in mapping and mapping[kind] else None
    if path is None or not path.is_file(): raise HTTPException(404,"Result not available")
    if kind in ("guide","reference") and sha256 and not secrets.compare_digest(file_hash(path),sha256):
        label="Qwen guide" if kind=="guide" else "Reference photo"
        raise HTTPException(409,f"The {label} changed. Refresh its preview before using it.")
    if kind=="reference" and is_encrypted(path):
        # Originals are encrypted at rest. The phone's card preview needs image
        # bytes, so decrypt to a uniquely named short-lived response file and
        # remove it after FileResponse finishes streaming.
        PRIVATE_MEDIA_WORK.mkdir(parents=True,exist_ok=True)
        display_name=str(p.get("reference_filename") or "reference.png")
        suffix=Path(display_name).suffix.lower()
        preview_path=PRIVATE_MEDIA_WORK/("reference-preview-"+uuid.uuid4().hex+suffix)
        try:
            decrypt_file(path,preview_path)
        except Exception:
            preview_path.unlink(missing_ok=True)
            raise
        return FileResponse(preview_path,filename=display_name,background=BackgroundTask(preview_path.unlink,missing_ok=True))
    return FileResponse(path,filename=path.name)


@app.get("/api/v1/projects/{project_id}/result-previews/{kind}")
def result_previews(project_id: str, kind: str, x_scail_token: str | None=Header(default=None)):
    """Create a cached first-frame preview for one completed video artifact."""
    authenticate(x_scail_token); p=get_project(project_id)
    sources={"raw":p.get("raw_path"),"face":p.get("face_path"),"upscaled":p.get("upscale_path")}
    if kind not in sources: raise HTTPException(404,"Unknown result version")
    source=Path(sources[kind] or "")
    if not source.is_file(): raise HTTPException(404,"This result version is not available")
    identity=preview_source_hash(source)
    info=media_info(source)
    count=info["frames"]
    indices=result_preview_indices(count,1)
    target=project_dir(project_id)/"previews"/f"{kind}-{identity[:24]}-1f-v2"
    ensure_result_preview_cache(source,target,indices,float(info["fps"]))
    return JSONResponse({"projectId":project_id,"kind":kind,"artifactSha256":identity,"width":info["width"],"height":info["height"],"frames":[{"index":n,"timestampSeconds":n/max(info["fps"],0.001),"url":f"/api/v1/projects/{project_id}/result-preview-files/{kind}/{identity}/{j}"} for j,n in enumerate(indices)]},headers={"Cache-Control":"private, max-age=31536000, immutable"})


def result_preview_indices(frame_count: int, sample_count: int = 3) -> list[int]:
    """Return evenly spaced frame indices; static Results uses sample_count=1."""
    if frame_count <= 1:
        return [0]
    if sample_count<=1: return [0]
    return sorted({round(i * (frame_count - 1) / (sample_count - 1)) for i in range(sample_count)})


@app.get("/api/v1/projects/{project_id}/result-previews/{kind}/{preview_index}")
def result_preview_frame(project_id: str,kind: str,preview_index: int,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); p=get_project(project_id)
    sources={"raw":p.get("raw_path"),"face":p.get("face_path"),"upscaled":p.get("upscale_path")}
    if kind not in sources: raise HTTPException(404,"Unknown result version")
    source=Path(sources[kind] or "")
    if not source.is_file(): raise HTTPException(404,"This result version is not available")
    identity=file_hash(source)
    if preview_index!=0: raise HTTPException(404,"Only the first rendered frame is available in the static preview")
    path=project_dir(project_id)/"previews"/f"{kind}-{identity[:24]}-1f-v2"/"frame-01.jpg"
    if not path.is_file(): raise HTTPException(404,"Request the preview manifest first")
    return FileResponse(path,media_type="image/jpeg",headers={"Cache-Control":"private, max-age=3600"})


@app.get("/api/v1/projects/{project_id}/result-preview-files/{kind}/{identity}/{preview_index}")
def immutable_result_preview_frame(project_id: str,kind: str,identity: str,preview_index: int,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token)
    if kind not in ("raw","face","upscaled") or not re.fullmatch(r"[a-fA-F0-9]{64}",identity): raise HTTPException(404,"Preview not found")
    target=project_dir(project_id)/"previews"/f"{kind}-{identity[:24]}-3f"/f"frame-{preview_index+1:02d}.jpg"
    if not target.is_file(): raise HTTPException(404,"Preview not found")
    return FileResponse(target,media_type="image/jpeg",headers={"Cache-Control":"private, max-age=31536000, immutable","X-Artifact-SHA256":identity})


@app.get("/api/v1/projects/{project_id}")
def project(project_id: str,x_scail_token: str | None=Header(default=None)):
    authenticate(x_scail_token); return get_project(project_id)
