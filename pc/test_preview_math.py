import unittest
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from pc.server import source_point_to_canvas, display_dimensions, mask_frame_path, mask_preview_cache_path, result_preview_indices, ensure_artifact_source_preview


class PreviewMappingTests(unittest.TestCase):
    def test_static_result_preview_is_only_first_frame(self):
        self.assertEqual(result_preview_indices(101,1),[0])
        self.assertEqual(result_preview_indices(1,1),[0])

    def test_source_preview_uses_render_trim_start_and_immutable_video_hash(self):
        with tempfile.TemporaryDirectory() as root:
            source=Path(root)/"input.mp4"
            source.write_bytes(b"test video")
            class FakeCursor:
                def fetchone(self):
                    return {"settings":'{"_videoPath":"'+str(source).replace('\\','\\\\')+'","_videoSha256":"video-hash","startFrame":7}'}
            class FakeConnection:
                def execute(self,*_args):
                    return FakeCursor()
            @contextmanager
            def fake_db(): yield FakeConnection()
            def fake_cache(_source,cache_dir,indices,_fps):
                self.assertEqual(indices,[7])
                cache_dir.mkdir(parents=True,exist_ok=True)
                (cache_dir/"frame-01.jpg").write_bytes(b"cached")
            with patch("pc.server.db",fake_db), \
                 patch("pc.server.file_hash",return_value="video-hash"), \
                 patch("pc.server.media_info",return_value={"frames":20,"fps":10.0}), \
                 patch("pc.server.project_dir",return_value=Path(root)/"project"), \
                 patch("pc.server.ensure_result_preview_cache",side_effect=fake_cache):
                result=ensure_artifact_source_preview({"job_id":"job","project_id":"project","id":"artifact"})
            self.assertEqual(result["index"],7)
            self.assertEqual(result["timestampSeconds"],0.7)
            self.assertEqual(result["url"],"/api/v1/output-artifacts/artifact/source-preview")

    def test_single_frame_preview_is_available_before_full_video_tracking(self):
        with tempfile.TemporaryDirectory() as root:
            project={"id":"project","video_path":"video.mp4","mask_path":None,"mask_points":[]}
            with patch("pc.server.video_revision",return_value="revision123456789"), \
                 patch("pc.server.get_project",return_value=project), \
                 patch("pc.server.derived_dir",return_value=Path(root)/"project"):
                preview = mask_preview_cache_path("project",3,"preview-job")
            preview.parent.mkdir(parents=True)
            preview.write_bytes(b"overlay")
            with patch("pc.server.derived_dir", return_value=Path(root) / "project"), \
                 patch("pc.server.get_project", return_value=project), \
                 patch("pc.server.video_revision",return_value="revision123456789"):
                self.assertEqual(mask_frame_path("project", 3), preview)

    def test_rotation_uses_display_dimensions(self):
        self.assertEqual(display_dimensions(1920,1080,90),(1080,1920))
        self.assertEqual(display_dimensions(1920,1080,270),(1080,1920))
        self.assertEqual(display_dimensions(1920,1080,180),(1920,1080))

    def test_landscape_letterbox_padding_is_accounted_for(self):
        self.assertEqual(source_point_to_canvas(.5,.5,3840,2160,832,480),(.5,.5))
        left,top=source_point_to_canvas(0,0,3840,2160,832,480)
        right,bottom=source_point_to_canvas(1,1,3840,2160,832,480)
        self.assertAlmostEqual(left,0,places=6)
        self.assertAlmostEqual(right,1,places=6)
        self.assertAlmostEqual(top,6/480,places=6)
        self.assertAlmostEqual(bottom,474/480,places=6)

    def test_portrait_letterbox_padding_is_accounted_for(self):
        left,top=source_point_to_canvas(0,0,1080,1920,832,480)
        right,bottom=source_point_to_canvas(1,1,1080,1920,832,480)
        self.assertGreater(left,0.3)
        self.assertLess(right,0.7)
        self.assertEqual(top,0)
        self.assertEqual(bottom,1)

    def test_points_are_bounded(self):
        x,y=source_point_to_canvas(2,-1,3840,2160,832,480)
        self.assertEqual((x,y),(1.0,0.0))


if __name__ == "__main__":
    unittest.main()
