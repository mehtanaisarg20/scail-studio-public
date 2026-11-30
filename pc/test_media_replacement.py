import json
import types
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
import pc.server as server


class MediaReplacementTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.patches=[patch.object(server,"DB",self.root/"test.sqlite3"),patch.object(server,"DATA",self.root),patch.object(server,"PRIVATE_MEDIA_WORK",self.root/"private-work")]
        for item in self.patches:item.start()
        server.init_db()
        with server.db() as conn:conn.execute("INSERT INTO projects(id,name,created) VALUES('test','test',0)")
        self.client=TestClient(server.app)
        self.headers={"X-Scail-Token":server.TOKEN}
        self.clips=[]
        for name,color,frames in [("a","red",9),("b","blue",17)]:
            path=self.root/(name+".mp4")
            server._run([str(server.FFMPEG),"-y","-v","error","-f","lavfi","-i",f"color={color}:s=64x32:r=24","-frames:v",str(frames),str(path)])
            self.clips.append(path)
        self.photo=self.root/"portrait.png"
        server._run([str(server.FFMPEG),"-y","-v","error","-f","lavfi","-i","color=green:s=32x48","-frames:v","1",str(self.photo)])

    def tearDown(self):
        self.client.close()
        for item in reversed(self.patches):item.stop()
        self.temp.cleanup()

    def legacy(self,path):
        response=self.client.put("/api/v1/projects/test/media/video?filename=driver.mp4",headers=self.headers,content=path.read_bytes())
        self.assertEqual(response.status_code,200,response.text)
        return response.json()["project"]

    def plaintext(self,path):
        encrypted=Path(path)
        with server.materialize_media_paths([encrypted]) as mapping:
            return Path(mapping[server._path_key(encrypted)]).read_bytes()

    def test_media_cards_receive_original_names_sizes_and_independent_metadata(self):
        photo=self.client.put("/api/v1/projects/test/media/reference?filename=portrait.png",headers=self.headers,content=self.photo.read_bytes())
        self.assertEqual(photo.status_code,200,photo.text)
        project=photo.json()["project"]
        self.assertEqual(project["reference_filename"],"portrait.png")
        self.assertEqual(project["reference_bytes"],self.photo.stat().st_size)

        video=self.client.put("/api/v1/projects/test/media/video?filename=walk.mp4",headers=self.headers,content=self.clips[0].read_bytes())
        self.assertEqual(video.status_code,200,video.text)
        project=video.json()["project"]
        self.assertEqual(project["reference_filename"],"portrait.png")
        self.assertEqual(project["reference_bytes"],self.photo.stat().st_size)
        self.assertEqual(project["video_filename"],"walk.mp4")
        self.assertEqual(project["video_bytes"],self.clips[0].stat().st_size)

        replacement=self.client.put("/api/v1/projects/test/media/reference?filename=new-face.png",headers=self.headers,content=self.photo.read_bytes())
        self.assertEqual(replacement.status_code,200,replacement.text)
        project=replacement.json()["project"]
        self.assertEqual(project["reference_filename"],"new-face.png")
        self.assertEqual(project["reference_bytes"],self.photo.stat().st_size)
        self.assertEqual(project["video_filename"],"walk.mp4")
        self.assertEqual(project["video_bytes"],self.clips[0].stat().st_size)

    def test_encrypted_reference_preview_is_decoded_and_temporary_plaintext_is_removed(self):
        source=self.photo.read_bytes()
        response=self.client.put("/api/v1/projects/test/media/reference?filename=portrait.png",headers=self.headers,content=source)
        self.assertEqual(response.status_code,200,response.text)
        project=response.json()["project"]
        encrypted=Path(project["reference_path"])
        self.assertTrue(server.is_encrypted(encrypted))

        preview=self.client.get(f"/api/v1/projects/test/result/reference?sha256={project['reference_sha256']}",headers=self.headers)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.content,source)
        self.assertTrue(preview.headers["content-type"].startswith("image/png"))
        self.assertEqual(list((self.root/"private-work").glob("reference-preview-*")),[])

    def test_original_reference_revision_is_stable_during_encrypted_worker_materialization(self):
        response=self.client.put("/api/v1/projects/test/media/reference?filename=portrait.png",headers=self.headers,content=self.photo.read_bytes())
        self.assertEqual(response.status_code,200,response.text)
        project=response.json()["project"]
        queued_revision=server.reference_revision(project,"original")
        encrypted_path=project["reference_path"]

        with server.materialize_media_paths([encrypted_path]):
            worker_project=server.get_project("test")
            self.assertNotEqual(worker_project["reference_path"],encrypted_path)
            self.assertEqual(server.stable_media_path(worker_project["reference_path"]),encrypted_path)
            self.assertEqual(server.reference_revision(worker_project,"original"),queued_revision)

    def test_replacement_changes_preview_and_keeps_old_artifacts(self):
        first=self.legacy(self.clips[0])
        old_video=Path(first["video_path"])
        old_scope=server.derived_dir("test")
        old_points=[{"frame":3,"x":.3,"y":.4,"label":1},{"frame":3,"x":.8,"y":.6,"label":0}]
        with server.db() as conn:
            conn.execute("UPDATE projects SET mask_points=?,mask_path=? WHERE id='test'",(json.dumps(old_points),str(old_scope/"old-mask.mkv")))
        old_preview=server.mask_preview_cache_path("test",3,"old-preview-job")
        old_preview.parent.mkdir(parents=True,exist_ok=True);old_preview.write_bytes(b"old preview")
        old_preview.with_suffix(".json").write_text(json.dumps({
            "kind":"single_frame_preview","frame":3,"producerJobId":"old-preview-job",
            "videoRevision":server.video_revision(server.get_project("test")),
            "pointRevision":server.mask_points_revision(old_points),"reviewState":"needs_correction",
            "reviewMessage":"old clip failure"}),encoding="utf-8")
        old_guide=old_scope/"qwen"/"guide.png"
        old_guide.parent.mkdir(parents=True);old_guide.write_bytes(b"old guide")
        before=self.client.get("/api/v1/projects/test/frame/0",headers=self.headers)
        self.assertEqual(before.status_code,200)
        second=self.legacy(self.clips[1])
        after=self.client.get("/api/v1/projects/test/frame/0",headers=self.headers)
        self.assertEqual(after.status_code,200)
        self.assertNotEqual(before.content,after.content)
        self.assertEqual((first["frames"],second["frames"]),(9,17))
        self.assertNotEqual(old_scope,server.derived_dir("test"))
        self.assertEqual(self.plaintext(old_video),self.clips[0].read_bytes())
        self.assertEqual(old_guide.read_bytes(),b"old guide")
        self.assertEqual(after.headers["cache-control"],"no-store")
        self.assertIsNone(second["control_path"])
        self.assertEqual(second["mask_points"],[])
        self.assertIsNone(second["mask_path"])
        self.assertIsNone(server.latest_mask_preview_path("test",3))
        self.assertIsNone(server.mask_preview_correction_issue("test",3))
        self.assertTrue(old_preview.is_file())  # old evidence is retained but unreachable by the new revision
        self.assertIsNone(second["guide_path"])

    def test_reselecting_completed_upload_reactivates_selected_video(self):
        a=self.clips[0]
        payload={"role":"video","filename":"driver.mp4","size":a.stat().st_size,"sha256":server.file_hash(a)}
        init=self.client.post("/api/v1/projects/test/uploads",headers=self.headers,json=payload).json()
        route="/api/v1/projects/test/uploads/"+init["uploadId"]
        self.assertEqual(self.client.put(route+"/chunks/0",headers=self.headers,content=a.read_bytes()).status_code,200)
        first=self.client.post(route+"/complete",headers=self.headers)
        self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(first.json()["project"]["video_filename"],"driver.mp4")
        self.assertEqual(first.json()["project"]["video_bytes"],a.stat().st_size)
        self.legacy(self.clips[1])
        reused=self.client.post("/api/v1/projects/test/uploads",headers=self.headers,json=payload)
        self.assertEqual(reused.status_code,200,reused.text)
        self.assertTrue(reused.json()["complete"])
        self.assertEqual(reused.json()["project"]["video_path"],first.json()["project"]["video_path"])
        self.assertEqual(reused.json()["project"]["frames"],9)
        # An exact repeat is idempotent and retains valid derived state.
        with server.db() as conn:conn.execute("UPDATE projects SET guide_choice='original' WHERE id='test'")
        again=self.client.post("/api/v1/projects/test/uploads",headers=self.headers,json=payload)
        self.assertEqual(again.json()["project"]["guide_choice"],"original")

    def test_old_video_points_and_mask_requests_cannot_mutate_replacement(self):
        first=self.legacy(self.clips[0]); old_revision=first["video_revision"]
        old_headers={**self.headers,"X-Scail-Video-Revision":old_revision}
        points=[{"frame":0,"x":.5,"y":.5,"label":1}]
        saved=self.client.post('/api/v1/projects/test/mask-points',headers=old_headers,json=points)
        self.assertEqual(saved.status_code,200,saved.text)
        second=self.legacy(self.clips[1]); new_revision=second["video_revision"]
        self.assertNotEqual(old_revision,new_revision)
        stale=self.client.post('/api/v1/projects/test/mask-points',headers=old_headers,json=points)
        self.assertEqual(stale.status_code,409,stale.text)
        self.assertEqual(server.get_project('test')['mask_points'],[])
        self.assertEqual(self.client.post('/api/v1/projects/test/mask-points',headers=self.headers,json=points).status_code,409)
        self.assertEqual(self.client.post('/api/v1/projects/test/mask-preview/0',headers=old_headers).status_code,409)
        self.assertEqual(self.client.post('/api/v1/projects/test/track-mask',headers=old_headers,json={'startFrame':0,'endFrame':1}).status_code,409)
        fresh=self.client.post('/api/v1/projects/test/mask-points',headers={**self.headers,'X-Scail-Video-Revision':new_revision},json=points)
        self.assertEqual(fresh.status_code,200,fresh.text)
        self.assertEqual(server.get_project('test')['mask_points'],points)

    def test_queued_mask_snapshot_is_rechecked_inside_job_transaction(self):
        first=self.legacy(self.clips[0]); old_revision=first["video_revision"]
        points=[{"frame":0,"x":.5,"y":.5,"label":1}]
        self.legacy(self.clips[1])
        fake_loop=types.SimpleNamespace(is_running=lambda:True)
        with patch.object(server,"_queue_loop",fake_loop):
            with self.assertRaises(server.HTTPException) as error:
                server.put_job('test','track',{'_videoRevision':old_revision,'_maskPointsSnapshot':points})
        self.assertEqual(error.exception.status_code,409)
        with server.db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs WHERE kind='track'").fetchone()[0],0)

    def test_old_failed_job_cannot_reuse_controls_after_media_changes(self):
        self.legacy(self.clips[0])
        settings=json.dumps({"_mediaRevision":server.derived_dir("test").name})
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,settings,stage,message) VALUES('old','test','render','failed',0,?,'failed','test')",(settings,))
        self.legacy(self.clips[1])
        result=self.client.post("/api/v1/jobs/old/retry",headers=self.headers)
        self.assertEqual(result.status_code,409,result.text)
        self.assertIn("media changed",result.text)

    def test_media_replacement_does_not_overwrite_active_job_input(self):
        first=self.legacy(self.clips[0])
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,settings,stage,message) VALUES('active','test','render','running',0,'{}','sampling','test')")
        result=self.client.put("/api/v1/projects/test/media/video?filename=driver.mp4",headers=self.headers,content=self.clips[1].read_bytes())
        self.assertEqual(result.status_code,409,result.text)
        self.assertEqual(server.get_project("test")["video_path"],first["video_path"])
        self.assertEqual(self.plaintext(first["video_path"]),self.clips[0].read_bytes())

    def test_missing_completed_asset_requires_reupload(self):
        a=self.clips[0]
        payload={"role":"video","filename":"driver.mp4","size":a.stat().st_size,"sha256":server.file_hash(a)}
        init=self.client.post("/api/v1/projects/test/uploads",headers=self.headers,json=payload).json()
        with server.db() as conn:conn.execute("UPDATE upload_sessions SET status='complete' WHERE id=?",(init["uploadId"],))
        recovered=self.client.post("/api/v1/projects/test/uploads",headers=self.headers,json=payload)
        self.assertEqual(recovered.status_code,200,recovered.text)
        self.assertFalse(recovered.json()["complete"])

if __name__=="__main__":unittest.main()
