"""Regression checks for reusing verified editor masks on render trims."""
import ast
import unittest
from pathlib import Path


def load_mask_reuse_rule():
    source=Path(__file__).with_name("server.py")
    tree=ast.parse(source.read_text(encoding="utf-8"),filename=str(source))
    wanted={"points_for_trim","should_reuse_tracked_mask"}
    nodes=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in wanted]
    module=ast.Module(body=nodes,type_ignores=[])
    namespace={"Any":object}
    exec(compile(ast.fix_missing_locations(module),str(source),"exec"),namespace)
    return namespace["should_reuse_tracked_mask"]


class VerifiedMaskTrimReuseTests(unittest.TestCase):
    def setUp(self):
        self.rule=load_mask_reuse_rule()

    def test_verified_full_source_mask_is_reused_for_nonzero_trim_start(self):
        # Trimming rebases frame 83 to frame 0, so comparing the rebased list
        # with the editor's original points used to reject this valid mask.
        points=[{"frame":83,"x":0.5,"y":0.4,"label":1}]
        self.assertTrue(self.rule(points,83,173,True))

    def test_verified_mask_reuse_does_not_require_points_to_be_inside_trim(self):
        points=[{"frame":20,"x":0.5,"y":0.4,"label":1}]
        self.assertTrue(self.rule(points,83,173,True))

    def test_unverified_optional_mask_keeps_existing_trim_point_rule(self):
        inside=[{"frame":0,"x":0.5,"y":0.4,"label":1}]
        outside=[{"frame":20,"x":0.5,"y":0.4,"label":1}]
        self.assertTrue(self.rule(inside,0,100,False))
        self.assertFalse(self.rule(outside,83,173,False))


if __name__=="__main__":
    unittest.main()
