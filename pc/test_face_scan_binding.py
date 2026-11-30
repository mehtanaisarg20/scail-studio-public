"""Exercise the FaceForge scan contract without loading GPU models."""
import ast
import base64
import hashlib
import json
import os
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np


def load_worker_functions():
    path=Path(r"G:\FaceForgeBridge\worker_video_faceforge.py")
    tree=ast.parse(path.read_text(encoding="utf-8"),filename=str(path))
    names={"setting_bool","build_studio_scan_assignments"}
    nodes=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in names]
    class Assignment:
        def __init__(self,**values): self.values=values
        def to_state_dict(self): return self.values
    namespace={"Path":Path,"np":np,"cv2":cv2,"hashlib":hashlib,"base64":base64,"json":json,
               "SwapAssignment":Assignment,"FaceForgeUI":object}
    module=ast.Module(body=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0),*nodes],type_ignores=[])
    exec(compile(ast.fix_missing_locations(module),str(path),"exec"),namespace)
    return namespace["build_studio_scan_assignments"]


def load_auto_target_rule():
    path=Path(r"G:\FaceForgeBridge\worker_analyze_video.py")
    tree=ast.parse(path.read_text(encoding="utf-8"),filename=str(path))
    node=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=="unambiguous_target")
    namespace={"np":np}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(path),"exec"),namespace)
    return namespace["unambiguous_target"]


class FaceScanBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.video=self.root/"video.mp4";self.video.write_bytes(b"exact test video")
        self.reference=self.root/"reference.png";cv2.imwrite(str(self.reference),np.full((24,24,3),128,dtype=np.uint8))
        ok,crop=cv2.imencode(".jpg",np.full((24,24,3),127,dtype=np.uint8));self.assertTrue(ok)
        encoded=base64.b64encode(crop.tobytes()).decode("ascii")
        self.people=[{"candidateId":"person-a","embedding":[1.0]+[0.0]*511,"cropBase64":encoded},
                     {"candidateId":"person-b","embedding":[0.0,1.0]+[0.0]*510,"cropBase64":encoded}]
        self.manifest=self.root/"scan.json"
        self.manifest.write_text(json.dumps({"version":1,"rawSha256":hashlib.sha256(self.video.read_bytes()).hexdigest(),"candidates":self.people}),encoding="utf-8")
        self.settings={"studioScanPath":str(self.manifest),"studioScanSha256":hashlib.sha256(self.manifest.read_bytes()).hexdigest(),"studioCandidateId":"person-b","targetByReference":True}
        face=SimpleNamespace(embedding=np.ones(512,dtype=np.float32))
        self.ui=SimpleNamespace(get_analyzer=lambda:SimpleNamespace(get_faces=lambda image:[face]))
        self.build=load_worker_functions()

    def tearDown(self): self.temp.cleanup()

    def test_selected_scan_candidate_is_used_and_other_person_is_preserved(self):
        assignments,binding=self.build(self.ui,str(self.video),self.settings,str(self.reference))
        self.assertEqual([item["action"] for item in assignments],["skip","swap_photo"])
        self.assertEqual(binding["candidateId"],"person-b")
        np.testing.assert_array_equal(assignments[1]["reference_embedding"],np.asarray(self.people[1]["embedding"],dtype=np.float32))

    def test_changed_video_or_scan_is_rejected(self):
        self.video.write_bytes(b"different video")
        with self.assertRaisesRegex(ValueError,"does not match"):
            self.build(self.ui,str(self.video),self.settings,str(self.reference))
        self.manifest.write_text("{}",encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"scan changed"):
            self.build(self.ui,str(self.video),self.settings,str(self.reference))

    def test_missing_candidate_is_rejected(self):
        self.settings["studioCandidateId"]="missing"
        with self.assertRaisesRegex(ValueError,"missing or ambiguous"):
            self.build(self.ui,str(self.video),self.settings,str(self.reference))

    def test_auto_target_requires_consistent_single_face_in_every_short_clip_frame(self):
        rule=load_auto_target_rule();embedding=np.asarray(self.people[0]["embedding"],dtype=np.float32)
        samples=[{"embedding":embedding}]
        observations=[[(embedding,0.95)] for _ in range(3)]
        self.assertEqual(rule(samples,observations,3),0)
        self.assertIsNone(rule(samples,observations,31))
        self.assertIsNone(rule(samples,observations[:2],3))
        self.assertIsNone(rule(samples,[observations[0],[],observations[2]],3))
        self.assertIsNone(rule(samples,[observations[0],[(embedding,0.99),(embedding,0.99)],observations[2]],3))
        other=np.asarray(self.people[1]["embedding"],dtype=np.float32)
        self.assertIsNone(rule(samples,[observations[0],[(other,0.99)],observations[2]],3))

    def test_bridge_scan_request_is_idempotent_and_keeps_descriptors_private(self):
        path=Path(r"G:\FaceForgeBridge\server.py")
        tree=ast.parse(path.read_text(encoding="utf-8"),filename=str(path))
        node=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=="start_video_people_job")
        jobs={};calls=[];private=self.root/"private";private.mkdir();inputs=self.root/"inputs"
        class ImmediateThread:
            def __init__(self,target,daemon): self.target=target
            def start(self): self.target()
        def update(job_id,**values): jobs[job_id].update(values)
        def decode(value,destination): destination.parent.mkdir(parents=True,exist_ok=True);destination.write_bytes(b"video");return destination
        def worker(*args,**kwargs): calls.append(1);return {"ok":True,"people":[{"embedding":[1.0]*512}],"stdoutTail":"private"}
        namespace={"uuid":uuid,"JOBS_LOCK":threading.RLock(),"JOBS":jobs,"now_id":lambda:"20261029_010101_abcdef12",
                   "save_jobs":lambda:None,"INPUT_DIR":inputs,"PRIVATE_SCAN_DIR":private,"decode_blob":decode,"update_job":update,
                   "cleanup_job_workspace":lambda *args,**kwargs:0,"threading":SimpleNamespace(Thread=ImmediateThread),
                   "FACEFORGE_LOCK":threading.Lock(),"run_worker":worker,"FACEFORGE_PYTHON":self.root/"python",
                   "WORKER_ANALYZE_VIDEO":self.root/"worker.py","APP_ROOT":self.root,"json":json,"os":os,
                   "time":SimpleNamespace(time=lambda:1)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(path),"exec"),namespace)
        request={"externalJobId":"0123456789abcdef0123456789abcdef","videoBase64":"AA=="}
        first=namespace["start_video_people_job"](request);second=namespace["start_video_people_job"](request)
        self.assertEqual(first["jobId"],second["jobId"]);self.assertEqual(len(calls),1)
        self.assertEqual(jobs[first["jobId"]]["state"],"done")
        self.assertFalse(jobs[first["jobId"]]["resultPath"])
        saved=json.loads((private/(first["jobId"]+".json")).read_text(encoding="utf-8"))
        self.assertNotIn("stdoutTail",saved);self.assertEqual(len(saved["people"][0]["embedding"]),512)


if __name__=="__main__": unittest.main()
