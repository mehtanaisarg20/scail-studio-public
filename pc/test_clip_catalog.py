import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from pc import server


class ClipCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.db_patch=patch.object(server,"DB",self.root/"studio.sqlite3");self.data_patch=patch.object(server,"DATA",self.root)
        self.db_patch.start();self.data_patch.start();self.token_patch=patch.object(server,"TOKEN","token");self.token_patch.start();server.init_db()
        self.video=self.root/"clip.mp4";self.video.write_bytes(b"video bytes")
        self.mask=self.root/"mask.mp4";self.mask.write_bytes(b"mask bytes")
        self.points=[{"frame":0,"x":0.5,"y":0.5,"label":1}]
        self.video_revision="video-revision-1";self.media_revision="media-revision-1"
        self.video_hash=server.file_hash(self.video);self.mask_hash=server.file_hash(self.mask)
        self.mask.with_suffix(".json").write_text(json.dumps({"videoRevision":self.video_revision,"mediaRevision":self.media_revision,
            "points":self.points,"frames":12,"sourceFrames":12,"startFrame":0,"endFrame":11,"maskBytes":self.mask.stat().st_size,
            "maskSha256":self.mask_hash,"reviewState":"ready","correctionAnchors":[{"frame":0}]}),encoding="utf-8")
        attachment_identity={"videoRevision":self.video_revision,"maskSha256":self.mask_hash,"startFrame":0,"endFrame":11}
        attachment=hashlib.sha256(json.dumps(attachment_identity,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        self.payload=server.ClipCatalogCreate(projectId="source",name="Favorite dance",tags=["dance"],mediaRevision=self.media_revision,
            videoRevision=self.video_revision,maskSha256=self.mask_hash,attachmentSha256=attachment,startFrame=0,endFrame=11)
        self.project={"id":"source","name":"Current project","video_path":str(self.video),"mask_path":str(self.mask),
            "mask_ready":True,"mask_points":self.points,"media_revision":self.media_revision,"video_revision":self.video_revision,
            "mask_start_frame":0,"mask_end_frame":11,"frames":12,"fps":24,"width":1280,"height":720,
            "video_filename":"dance.mp4","video_bytes":11,"reference_path":None,"reference_filename":None,"reference_bytes":None}

    def tearDown(self): self.token_patch.stop();self.db_patch.stop();self.data_patch.stop();self.temp.cleanup()

    def test_save_list_favorite_and_use_clip_creates_independent_project_with_reviewed_mask(self):
        with patch.object(server,"get_project",return_value=self.project):
            item=server.save_clip_to_catalog(self.payload,"token")
        self.assertTrue(item["ready"]);self.assertEqual(item["status"],"Ready for a reference")
        item_id=item["id"]
        with patch.object(server,"authenticate"), patch.object(server,"get_project",return_value=self.project):
            server.update_clip_catalog(item_id,server.ClipCatalogUpdate(favorite=True),"token")
            listed=server.list_clip_catalog("unused")
        self.assertEqual(listed[0]["id"],item_id);self.assertTrue(listed[0]["favorite"])
        used=server.use_catalog_clip(item_id,server.ClipCatalogUse(),"token")
        self.assertFalse(used["referenceReady"]);self.assertEqual(used["startFrame"],0);self.assertEqual(used["endFrame"],11)
        cloned=server.get_project(used["projectId"])
        self.assertTrue(cloned["mask_ready"]);self.assertEqual(cloned["mask_points"],self.points)
        self.assertEqual(server.file_hash(Path(cloned["mask_path"])),used["maskSha256"])
        self.assertEqual(server.video_revision(cloned),used["videoRevision"])

    def test_current_reference_is_copied_and_project_survives_catalog_removal(self):
        reference=self.root/"reference.png";reference.write_bytes(b"photo bytes")
        source={**self.project,"reference_path":str(reference),"reference_filename":"current-photo.png","reference_bytes":11}
        with patch.object(server,"get_project",return_value=source): item=server.save_clip_to_catalog(self.payload,"token")
        with patch.object(server,"get_project",return_value=source):
            used=server.use_catalog_clip(item["id"],server.ClipCatalogUse(referenceProjectId="source"),"token")
        cloned=server.get_project(used["projectId"])
        self.assertTrue(used["referenceReady"]);self.assertEqual(Path(cloned["reference_path"]).read_bytes(),b"photo bytes")
        server.remove_clip_catalog(item["id"],"token")
        self.assertTrue(Path(cloned["video_path"]).is_file());self.assertTrue(Path(cloned["mask_path"]).is_file())

    def test_saving_stale_attachment_is_rejected_before_catalog_copy(self):
        bad=self.payload.model_copy(update={"attachmentSha256":"bad"})
        with patch.object(server,"get_project",return_value=self.project), self.assertRaises(HTTPException) as raised:
            server.save_clip_to_catalog(bad,"token")
        self.assertEqual(raised.exception.status_code,409)

    def test_catalog_integrity_detects_mutated_mask(self):
        with patch.object(server,"get_project",return_value=self.project): item=server.save_clip_to_catalog(self.payload,"token")
        Path(server.catalog_item_directory(item["id"])/"person-mask.mp4").write_bytes(b"replaced")
        with server.db() as conn: row=conn.execute("SELECT * FROM clip_catalog WHERE id=?",(item["id"],)).fetchone()
        self.assertFalse(server.public_clip_catalog(row)["ready"])

    def test_duplicate_save_reuses_catalog_entry_without_copying_again(self):
        with patch.object(server,"get_project",return_value=self.project):
            first=server.save_clip_to_catalog(self.payload,"token")
            second=server.save_clip_to_catalog(self.payload,"token")
        self.assertEqual(first["id"],second["id"])
        with server.db() as conn: self.assertEqual(conn.execute("SELECT COUNT(*) FROM clip_catalog").fetchone()[0],1)


if __name__=="__main__": unittest.main()
