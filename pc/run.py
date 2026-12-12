from __future__ import annotations
import socket
import os
from pathlib import Path
import uvicorn
import msvcrt

ROOT=Path(__file__).resolve().parents[1]
ROOT.mkdir(parents=True,exist_ok=True)
import sys
sys.path.insert(0,str(ROOT))
lock_file=(ROOT/"companion.lock").open("a+b")
lock_file.seek(0,2)
if lock_file.tell()==0:
    lock_file.write(b"0"); lock_file.flush()
lock_file.seek(0)
try:
    msvcrt.locking(lock_file.fileno(),msvcrt.LK_NBLCK,1)
except OSError:
    raise SystemExit("SCAIL Studio companion is already running")
ports=list(range(8765,8781))
try:
    preferred=int(os.environ.get("SCAIL_STUDIO_PORT","8766"))
    if preferred in ports: ports.remove(preferred);ports.insert(0,preferred)
except ValueError: pass
for port in ports:
    active=socket.socket()
    active.settimeout(.25)
    already_listening=active.connect_ex(("127.0.0.1",port)) == 0
    active.close()
    if already_listening:
        continue
    probe=socket.socket()
    try:
        probe.bind(("0.0.0.0",port))
        probe.close()
        break
    except OSError:
        probe.close()
else:
    raise SystemExit("No available SCAIL Studio companion port in 8765-8780")
(ROOT/"companion-port.txt").write_text(str(port),encoding="ascii")
print(f"SCAIL Studio Companion listening on 0.0.0.0:{port}",flush=True)
print(f"Pairing token: {ROOT / 'pairing-token.txt'}",flush=True)
try:
    from pc.server import app
    server=uvicorn.Server(uvicorn.Config(app,host="0.0.0.0",port=port,workers=1,log_level="info"))
    app.state.uvicorn_server=server
    server.run()
finally:
    lock_file.seek(0)
    msvcrt.locking(lock_file.fileno(),msvcrt.LK_UNLCK,1)
    lock_file.close()
