import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

import server as service


def main() -> None:
    with tempfile.TemporaryDirectory(dir=r"G:\SCAILStudio\temp") as temp:
        service.DATA = Path(temp)
        service.DB = service.DATA / "smoke.sqlite3"
        service.TOKEN = "smoke-test-token"
        with TestClient(service.app) as client:
            assert client.get("/health").status_code == 401
            headers = {"X-Scail-Token": service.TOKEN}
            health = client.get("/health", headers=headers)
            assert health.status_code == 200
            assert health.json()["service"] == "SCAIL Studio Companion"
            project = client.post("/api/v1/projects", headers=headers, json={"name": "Smoke"})
            assert project.status_code == 200, project.text
            project_id = project.json()["id"]
            with service.db() as conn:
                conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message) VALUES(?,?,?,?,?,?,?)",
                             ("queued", project_id, "track", "queued", time.time(), "queued", "test"))
                conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message) VALUES(?,?,?,?,?,?,?)",
                             ("failed", project_id, "invalid-kind", "failed", time.time(), "failed", "test"))
            assert client.post("/api/v1/jobs/queued/cancel", headers=headers).status_code == 200
            assert client.post("/api/v1/jobs/failed/retry", headers=headers).status_code == 200
            assert client.get("/api/v1/projects", headers=headers).status_code == 200
        print("PASS: auth, health, project create/list, queued cancellation, retry; temporary SQLite directory cleaned")


if __name__ == "__main__":
    main()
