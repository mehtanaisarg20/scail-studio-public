import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pc.server as server


class JobCancelTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/"studio.sqlite3"
        self.db_patch=patch.object(server,"DB",self.db)
        self.db_patch.start(); self.addCleanup(self.db_patch.stop)
        server.init_db()
        with server.db() as conn:
            conn.execute("INSERT INTO projects(id,name,created) VALUES('p','test',0)")
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message) VALUES('j','p','render',? ,0,'queued','Waiting')",(self.status,))

    status="queued"

    def call_cancel(self):
        with patch.object(server,"authenticate"):
            return server.cancel_job("j","test-token")

    def read_job(self):
        with server.db() as conn: return dict(conn.execute("SELECT * FROM jobs WHERE id='j'").fetchone())

    def test_queued_job_cancels_without_starting(self):
        result=self.call_cancel()
        row=self.read_job()
        self.assertEqual(result["status"],"canceled")
        self.assertEqual(row["status"],"canceled")
        self.assertEqual(row["cancel_requested"],0)

    def test_running_job_reports_cancelling_and_sets_durable_flag(self):
        with server.db() as conn: conn.execute("UPDATE jobs SET status='running' WHERE id='j'")
        result=self.call_cancel()
        row=self.read_job()
        self.assertEqual(result["status"],"cancelling")
        self.assertEqual(row["status"],"running")
        self.assertEqual(row["stage"],"cancelling")
        self.assertEqual(row["cancel_requested"],1)

    def test_running_job_stops_only_registered_worker(self):
        with server.db() as conn: conn.execute("UPDATE jobs SET status='running' WHERE id='j'")
        process=object()
        with server._worker_process_lock: server._worker_processes["j"]=process
        self.addCleanup(lambda: server._worker_processes.pop("j",None))
        with patch.object(server,"stop_worker_process") as stop:
            self.call_cancel()
        stop.assert_called_once_with(process)

    def test_running_faceforge_job_forwards_cancel_to_bridge(self):
        with server.db() as conn:
            conn.execute("UPDATE jobs SET status='running' WHERE id='j'")
            conn.execute("INSERT INTO worker_handles(job_id,bridge_job_id) VALUES('j','bridge-123')")
        with patch.object(server,"request_faceforge_cancel") as bridge_cancel:
            result=self.call_cancel()
        self.assertEqual(result["status"],"cancelling")
        bridge_cancel.assert_called_once_with("bridge-123")

    def test_completed_job_cannot_be_cancelled(self):
        with server.db() as conn: conn.execute("UPDATE jobs SET status='complete' WHERE id='j'")
        with self.assertRaises(server.HTTPException) as error: self.call_cancel()
        self.assertEqual(error.exception.status_code,409)


if __name__=="__main__": unittest.main()
