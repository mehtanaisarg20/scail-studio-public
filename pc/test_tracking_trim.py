"""Regression tests for tracking only the selected source-frame interval."""
import ast
import unittest
from pathlib import Path


def load_helpers():
    source=Path(__file__).with_name("server.py")
    tree=ast.parse(source.read_text(encoding="utf-8"),filename=str(source))
    wanted={"points_for_trim","tracked_mask_slice","mask_range_matches_selection","prepare_control_video"}
    nodes=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in wanted]
    namespace={"Any":object,"Path":Path,"FFMPEG":"ffmpeg"}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(source),"exec"),namespace)
    return namespace


class SelectedTrackingRangeTests(unittest.TestCase):
    def setUp(self):
        self.api=load_helpers()

    def test_selection_points_are_filtered_and_rebased_to_the_trim(self):
        points=[
            {"frame":899,"x":0.1,"y":0.2,"label":1},
            {"frame":920,"x":0.5,"y":0.4,"label":1},
            {"frame":1049,"x":0.7,"y":0.8,"label":0},
            {"frame":1050,"x":0.9,"y":0.9,"label":1},
        ]
        selected=self.api["points_for_trim"](points,900,1049)
        self.assertEqual([p["frame"] for p in selected],[20,149])
        self.assertEqual([p["label"] for p in selected],[1,0])

    def test_only_full_source_or_matching_trim_masks_cover_the_render(self):
        covers=self.api["mask_range_matches_selection"]
        self.assertTrue(covers(0,1999,2000,900,1049))
        self.assertTrue(covers(900,1049,2000,900,1049))
        self.assertFalse(covers(850,999,2000,900,1049))
        self.assertFalse(covers(900,1048,2000,900,1049))
        self.assertEqual(self.api["tracked_mask_slice"](900,1049,2000,900,1049),(0,149))
        self.assertEqual(self.api["tracked_mask_slice"](0,1999,2000,900,1049),(900,1049))

    def test_control_preparation_uses_the_selected_frames_only(self):
        calls=[]
        namespace=self.api
        namespace["media_info"]=lambda _path:{"frames":2000}
        namespace["_run"]=lambda cmd,**_kwargs:calls.append(cmd)
        namespace["prepare_control_video"](Path("source.mp4"),Path("selected.mp4"),832,480,900,1049)
        self.assertEqual(len(calls),1)
        filter_value=calls[0][calls[0].index("-vf")+1]
        self.assertIn("trim=start_frame=900:end_frame=1050",filter_value)
        self.assertNotIn("tpad=",filter_value)


if __name__=="__main__":
    unittest.main()
