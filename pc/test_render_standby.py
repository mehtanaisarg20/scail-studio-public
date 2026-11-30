import hashlib
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from pc import server


class RenderStandbyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.database=self.root/"studio.sqlite3"
        self.db_patch=patch.object(server,"DB",self.database)
        self.db_patch.start()
        server.init_db()
        with server.db() as conn:
            conn.execute("INSERT INTO projects(id,name,created) VALUES(?,?,?)",("project","Clip one",time.time()))

    def tearDown(self):
        self.db_patch.stop()
        self.temp.cleanup()

    def test_standby_submission_is_idempotent_and_rejects_changed_intent(self):
        settings={"_sourceFrames":150,"startFrame":900,"endFrame":1049,"seed":77}
        first=server.save_render_standby("project",settings,"Clip one","request-1")
        second=server.save_render_standby("project",settings,"Clip one","request-1")
        self.assertEqual(first,second)
        with self.assertRaises(HTTPException) as raised:
            server.save_render_standby("project",{**settings,"seed":78},"Clip one","request-1")
        self.assertEqual(raised.exception.status_code,409)

    def test_standby_list_exposes_summary_without_internal_input_paths(self):
        settings={"_sourceFrames":150,"startFrame":900,"endFrame":1049,"seed":77,
                  "faceTargetMode":"all_female","faceModel":"identity.safetensors","_videoPath":"private.mp4"}
        standby_id=server.save_render_standby("project",settings,"Clip one","request-2")
        with server.db() as conn:
            row=conn.execute("SELECT s.*,NULL AS job_status FROM render_standby s WHERE id=?",(standby_id,)).fetchone()
        public=server.public_render_standby(row)
        self.assertEqual(public["frames"],150)
        self.assertEqual(public["startFrame"],900)
        self.assertEqual(public["faceTargetMode"],"all_female")
        self.assertEqual(public["seed"],77)
        self.assertNotIn("settings",public)
        self.assertNotIn("private.mp4",json.dumps(public))

    def test_standby_preflight_uses_approved_snapshot_after_project_changes(self):
        video=self.root/"video.mp4";video.write_bytes(b"video")
        reference=self.root/"reference.png";reference.write_bytes(b"reference")
        mask=self.root/"reference-mask.png";mask.write_bytes(b"mask")
        digest=hashlib.sha256(video.read_bytes()).hexdigest()
        refhash=hashlib.sha256(reference.read_bytes()).hexdigest()
        maskhash=hashlib.sha256(mask.read_bytes()).hexdigest()
        snapshot={"_sourceMediaRevision":"revision-1","_videoPath":str(video),"_videoSha256":digest,"_preparedReferenceId":"ref-1",
                  "_referenceApprovalSnapshot":{"artifactId":"ref-1","imageSha256":refhash,"maskSha256":maskhash},
                  "_referencePath":str(reference),"_preparedReferenceSha256":hashlib.sha256(reference.read_bytes()).hexdigest(),
                  "_referenceMaskPath":str(mask),"_preparedReferenceMaskSha256":hashlib.sha256(mask.read_bytes()).hexdigest()}
        prepared={"status":"ready","image_sha256":refhash,"mask_sha256":maskhash}
        with patch.object(server,"get_prepared_reference",return_value=prepared), patch.object(server,"get_project",return_value={"media_revision":"revision-1"}):
            self.assertIsNone(server.validate_standby_snapshot("project",snapshot))
        with patch.object(server,"get_prepared_reference",return_value=prepared), patch.object(server,"get_project",return_value={"media_revision":"revision-2"}):
            self.assertIsNone(server.validate_standby_snapshot("project",snapshot))
        with patch.object(server,"get_project",return_value={"media_revision":"revision-1"}):
            self.assertIn("source video changed",server.validate_standby_snapshot("project",{**snapshot,"_videoSha256":"0"*64}))
        with patch.object(server,"get_project",return_value={"media_revision":"revision-2"}):
            self.assertIn("approval",server.validate_standby_snapshot("project",{**snapshot,"_referenceApprovalSnapshot":{}}))

    def test_starting_a_ready_item_submits_one_immutable_render_job(self):
        standby_id=server.save_render_standby("project",{"_sourceFrames":18,"startFrame":12,"endFrame":29,"seed":41},"Clip one","request-3")
        with (patch.object(server,"validate_standby_snapshot",return_value=None),
              patch.object(server,"put_job",return_value="job-1") as submit):
            first=server.launch_render_standby(standby_id)
            second=server.launch_render_standby(standby_id)
        self.assertEqual(first["status"],"submitted")
        self.assertEqual(first["jobId"],"job-1")
        self.assertEqual(second["jobId"],"job-1")
        self.assertEqual(submit.call_count,1)
        self.assertEqual(submit.call_args.args[1],"render")
        self.assertEqual(submit.call_args.args[2]["seed"],41)
        with server.db() as conn:
            saved=conn.execute("SELECT status,job_id FROM render_standby WHERE id=?",(standby_id,)).fetchone()
        self.assertEqual((saved["status"],saved["job_id"]),("submitted","job-1"))

    def test_stale_standby_item_never_reaches_gpu_queue(self):
        standby_id=server.save_render_standby("project",{"_sourceFrames":18,"_videoPath":"gone.mp4"},"Clip one","request-4")
        with patch.object(server,"validate_standby_snapshot",return_value="The source video expired") as validate, \
             patch.object(server,"put_job") as submit:
            result=server.launch_render_standby(standby_id)
        self.assertEqual(result["status"],"stale")
        self.assertEqual(result["error"],"The source video expired")
        validate.assert_called_once()
        submit.assert_not_called()

    def test_list_recovers_only_revision_rejections_with_valid_snapshot(self):
        item=server.save_render_standby("project",{"valid":True},"Clip","request-recover")
        damaged=server.save_render_standby("project",{"valid":False},"Clip","request-damaged")
        message="Project media changed after this render was prepared. Reopen that project, review its media and approvals, then add it again."
        with server.db() as conn:
            conn.execute("UPDATE render_standby SET status='stale',error=? WHERE id IN (?,?)",(message,item,damaged))
        with patch.object(server,"authenticate"), patch.object(server,"validate_standby_snapshot",side_effect=lambda _project,settings: None if settings["valid"] else "mask missing"):
            results=server.list_render_standby("token")
        self.assertEqual({row["id"]:row["status"] for row in results},{item:"ready",damaged:"stale"})


if __name__=="__main__":
    unittest.main()
