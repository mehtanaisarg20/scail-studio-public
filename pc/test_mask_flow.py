import asyncio
import json
import types
import tempfile
import unittest
import sys
from pathlib import Path
from unittest.mock import patch
import numpy as np
from fastapi.testclient import TestClient
from fastapi import HTTPException
import pc.server as server

if str(server.WANGP) not in sys.path: sys.path.insert(0,str(server.WANGP))


class MaskFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.patches=[patch.object(server,"DB",self.root/"test.sqlite3"),patch.object(server,"DATA",self.root)]
        for item in self.patches:item.start()
        server.init_db()
        self.video=self.root/"video.mp4"
        server._run([str(server.FFMPEG),"-y","-v","error","-f","lavfi","-i","color=red:s=64x36:r=24","-frames:v","9",str(self.video)])
        from PIL import Image
        self.reference=self.root/"reference.png";Image.new("RGB",(64,36),(90,140,210)).save(self.reference)
        self.points=[{"frame":0,"x":0.5,"y":0.5,"label":1}]
        with server.db() as conn:
            conn.execute("INSERT INTO projects(id,name,created,reference_path,video_path,width,height,frames,fps,mask_points) VALUES('test','test',0,?,?,64,36,9,24,?)",(str(self.reference),str(self.video),json.dumps(self.points)))
        self.client=TestClient(server.app)
        self.headers={"X-Scail-Token":server.TOKEN,"X-Scail-Video-Revision":server.video_revision(server.get_project("test"))}

    def test_companion_restart_rejects_active_jobs_and_schedules_supervised_idle_restart(self):
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('active','test','render','running',1,'render','busy','{}')")
        rejected=self.client.post("/api/v1/control/restart",headers={"X-Scail-Token":server.TOKEN})
        self.assertEqual(rejected.status_code,409)
        self.assertIn("active or queued",rejected.text)
        with server.db() as conn: conn.execute("UPDATE jobs SET status='complete' WHERE id='active'")
        server.app.state.uvicorn_server=types.SimpleNamespace(should_exit=False)
        with patch.object(server.subprocess,"Popen") as spawn, patch.object(server.threading,"Timer") as timer:
            response=self.client.post("/api/v1/control/restart",headers={"X-Scail-Token":server.TOKEN})
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(response.json()["restarting"])
        self.assertTrue(Path(spawn.call_args.args[0][1]).name=="restart_supervisor.py")
        timer.assert_called_once()

    def test_sam3_target_mask_does_not_follow_returned_object_order_or_area(self):
        palette=np.array([[0,0,255]],dtype=np.uint8)
        color_map={1:(0,0,255)}
        # Object 2 is deliberately larger and returned first. Object 1 remains
        # the person selected by the app and must be the only blue region.
        outputs={"out_obj_ids":np.array([2,1]),
                 "out_binary_masks":np.array([[[1,1,1,1],[1,1,1,1]],
                                                [[0,0,1,0],[0,0,1,0]]],dtype=bool)}
        mask=server.sam3_selected_object_mask(outputs,1,2,4,palette,color_map)
        self.assertEqual(int((mask[:,:,2]>0).sum()),2)
        self.assertTrue(np.all(mask[:,2,2]==255))
        self.assertTrue(np.all(mask[:,:2,:]==0))

    def test_sam3_target_mask_fails_closed_without_object_ids(self):
        with self.assertRaisesRegex(RuntimeError,"object identities"):
            server.sam3_selected_object_mask({"out_binary_masks":np.ones((1,2,4),dtype=bool)},1,2,4,
                np.array([[0,0,255]],dtype=np.uint8),{1:(0,0,255)})

    def test_sam3_preview_rejects_collapsed_near_full_frame_mask(self):
        coverage,message=server.sam3_preview_collapse_issue(np.ones((100,100),dtype=bool))
        self.assertEqual(coverage,1.0)
        self.assertIn("collapsed whole-frame mask",message)
        self.assertIn("Full tracking was not started",message)
        coverage,message=server.sam3_preview_collapse_issue(np.pad(np.ones((90,100),dtype=bool),((0,10),(0,0))))
        self.assertAlmostEqual(coverage,.9)
        self.assertIsNone(message)

    def test_nearest_correction_anchor_selects_direction_and_earlier_on_tie(self):
        anchors=[2,8]
        self.assertEqual(server.sam3_nearest_anchor_direction(0,anchors),"backward")
        self.assertEqual(server.sam3_nearest_anchor_direction(5,anchors),"forward")
        self.assertEqual(server.sam3_nearest_anchor_direction(6,anchors),"backward")
        self.assertEqual(server.sam3_nearest_anchor_direction(10,anchors),"forward")

    def test_sam3_propagation_coverage_excludes_prompt_anchor_outputs(self):
        self.assertEqual(server.sam3_expected_propagation_frames("backward",0,5,[0]),set())
        self.assertEqual(server.sam3_expected_propagation_frames("backward",4,5,[0,2,4]),{1,3})
        self.assertEqual(server.sam3_expected_propagation_frames("forward",0,5,[0,2,4]),{1,3})
        with self.assertRaisesRegex(ValueError,"Unknown SAM3"):
            server.sam3_expected_propagation_frames("sideways",0,5,[])

    def test_sam3_short_clip_uses_native_gpu_mode_only_with_measured_headroom(self):
        fast=server.sam3_tracker_offload_policy(18,5*1024**3,6*1024**3)
        self.assertEqual(fast,{"offload_video_to_cpu":False,"offload_state_to_cpu":False,"mode":"gpu-resident"})
        for frames,free,total in ((25,5*1024**3,6*1024**3),(18,3*1024**3,6*1024**3),(18,5*1024**3,4*1024**3)):
            safe=server.sam3_tracker_offload_policy(frames,free,total)
            self.assertTrue(safe["offload_video_to_cpu"])
            self.assertTrue(safe["offload_state_to_cpu"])
            self.assertEqual(safe["mode"],"low-memory-cpu-offload")

    def test_sam3_point_prompt_tensors_use_native_precision_and_label_dtype(self):
        import torch
        with patch.object(torch.cuda,"is_available",return_value=True):
            coords,labels=server.sam3_native_point_payload([[.25,.75]],[0],torch)
        self.assertEqual(coords.dtype,torch.float32)
        self.assertEqual(coords.tolist(),[[.25,.75]])
        self.assertEqual(labels.dtype,torch.int32)
        self.assertEqual(labels.tolist(),[0])

    def test_original_reference_corrections_use_relative_points_and_selected_object_and_keep_source_canvas(self):
        from contextlib import nullcontext
        from PIL import Image
        import torch
        artifact_id="reference-correction-test"
        revision=server.reference_revision(server.get_project("test"),"original")
        with server.db() as conn:
            conn.execute("INSERT INTO prepared_references(id,project_id,status,route,source_revision,source_path,source_sha256,preparation_version,fit_mode,width,height,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (artifact_id,"test","queued","original",revision,str(self.reference),server.file_hash(self.reference),2,"preserve",832,480,1))
        target=np.zeros((480,832),dtype=bool)
        target[220:260,188:228]=True
        unrelated=np.ones((480,832),dtype=bool)
        class Predictor:
            def __init__(self): self.requests=[]
            def handle_request(self,request):
                if request["type"]=="start_session": return {"session_id":"ref-session"}
                if request["type"]=="add_prompt":
                    self.requests.append(request)
                    return {"outputs":{"out_obj_ids":np.array([2,1]),"out_binary_masks":np.stack([unrelated,target])}}
                return {"is_success":True}
            def shutdown(self): pass
        predictor=Predictor()
        class Reporter:
            def update(self,*args,**kwargs): pass
            def start(self): pass
            def close(self): pass
        args={"_artifactId":artifact_id,"_sourcePath":str(self.reference),"_sourceSha256":server.file_hash(self.reference),
            "_sourceRevision":revision,"route":"original","width":832,"height":480,"fitMode":"preserve",
            "corrections":[{"frame":0,"x":.25,"y":.5,"label":1},{"frame":0,"x":.75,"y":.5,"label":0}]}
        with patch.object(server,"wan_generation_lock",return_value=nullcontext()), \
             patch.object(server,"ProgressHeartbeat",return_value=Reporter()), \
             patch("preprocessing.sam3.preprocessor._load_predictor",return_value=predictor), \
             patch("preprocessing.sam3.preprocessor.encode_sam3_keyword_prompts",return_value={"<text placeholder>":{}}):
            server.run_reference_prepare("reference-correction-test-job","test",args)
        self.assertEqual(len(predictor.requests),3)
        self.assertEqual(predictor.requests[0]["text"],"person")
        self.assertNotIn("points",predictor.requests[0])
        correction=predictor.requests[1]
        self.assertEqual(correction["points"].dtype,torch.float32)
        self.assertEqual(correction["points"].tolist(),[[.25,.5]])
        self.assertEqual(correction["point_labels"].tolist(),[1])
        self.assertTrue(correction["rel_coordinates"])
        self.assertEqual(correction["obj_id"],1)
        self.assertTrue(correction["clear_old_points"])
        self.assertEqual(predictor.requests[2]["point_labels"].tolist(),[0])
        self.assertFalse(predictor.requests[2]["clear_old_points"])
        self.assertEqual(predictor.requests[2]["obj_id"],1)
        artifact=server.get_prepared_reference(artifact_id,"test")
        self.assertTrue(artifact["transform"]["sourcePreviewSha256"])
        self.assertTrue(artifact["transform"]["editableMaskSha256"])
        source_path=server.project_dir("test")/"references"/artifact_id/"source-preview.png.scailenc"
        mask_path=server.project_dir("test")/"references"/artifact_id/"editable-mask.png.scailenc"
        self.assertTrue(source_path.read_bytes().startswith(b"SCAILENC"))
        self.assertTrue(mask_path.read_bytes().startswith(b"SCAILENC"))
        source=np.asarray(Image.open(__import__("io").BytesIO(server.decrypt_bytes(source_path.read_bytes()))))
        edit_mask=np.asarray(Image.open(__import__("io").BytesIO(server.decrypt_bytes(mask_path.read_bytes()))))
        self.assertEqual(source[200,400].tolist(),[90,140,210])
        self.assertGreater(int((edit_mask[:,:,2]>edit_mask[:,:,0]).sum()),1000)
        self.assertLess(int((edit_mask[:,:,2]>edit_mask[:,:,0]).sum()),2000)
        downloaded_source=self.client.get(f"/api/v1/projects/test/prepared-references/{artifact_id}/source",headers=self.headers)
        downloaded_mask=self.client.get(f"/api/v1/projects/test/prepared-references/{artifact_id}/editable-mask",headers=self.headers)
        self.assertEqual(downloaded_source.status_code,200)
        self.assertEqual(downloaded_mask.status_code,200)
        self.assertFalse(downloaded_source.content.startswith(b"SCAILENC"))
        self.assertFalse(downloaded_mask.content.startswith(b"SCAILENC"))

    def test_reference_correction_selects_seed_instance_by_include_not_output_order(self):
        outputs={"out_obj_ids":np.array([42,7]),"out_binary_masks":np.stack([
            np.pad(np.ones((20,20),dtype=bool),((0,60),(0,100))),
            np.pad(np.ones((20,20),dtype=bool),((40,20),(70,30)))])}
        points=[{"x":.72,"y":.52,"label":1},{"x":.2,"y":.2,"label":0}]
        self.assertEqual(server.sam3_reference_target_object_id(outputs,points,80,120),7)

    def test_reference_mask_cleanup_fills_micro_holes_but_keeps_exclude_anchor_open(self):
        mask=np.zeros((80,120,3),dtype=np.uint8);mask[10:70,20:100]=(0,0,255)
        mask[30:33,40:43]=0
        mask[25,60]=0
        mask[4,4]=(0,0,255)
        cleaned=server.sam3_clean_reference_correction_mask(mask,[{"x":.5,"y":.32,"label":0}])
        self.assertTrue(np.all(cleaned[31,41]==(0,0,255)))
        self.assertTrue(np.all(cleaned[25,60]==(0,0,0)))
        self.assertTrue(np.all(cleaned[4,4]==(0,0,0)))

    def test_sam3_anchor_validation_allows_only_small_raster_boundary_tolerance(self):
        import numpy as np
        point={"x":.5,"y":.5,"label":1}
        mask=np.zeros((80,120,3),dtype=np.uint8)
        # The exact click pixel is background, but the selected mask touches it
        # inside the 2-pixel boundary tolerance used for rasterized SAM output.
        mask[40,61,2]=255
        convert=lambda x,y:(x,y)
        self.assertTrue(server.sam3_anchor_is_honored(mask,point,convert))
        mask[:]=0
        self.assertFalse(server.sam3_anchor_is_honored(mask,point,convert))
        negative={"x":.5,"y":.5,"label":0}
        mask[39:42,59:62,2]=255
        self.assertFalse(server.sam3_anchor_is_honored(mask,negative,convert))

    def test_sam3_refines_failed_exclude_without_changing_points_or_painting_mask(self):
        points=[{"x":.2,"y":.5,"label":1},{"x":.8,"y":.5,"label":0}]
        failed=np.zeros((10,10,3),dtype=np.uint8);failed[:,1:9,2]=255
        corrected=np.zeros((10,10,3),dtype=np.uint8);corrected[:,1:4,2]=255
        class Predictor:
            def __init__(self): self.requests=[];self.streams=[]
            def handle_request(self,request):
                self.requests.append(request.copy())
                return {"outputs":failed if len(self.requests)==1 else corrected}
            def handle_stream_request(self,request):
                self.streams.append(request.copy())
                yield {"frame_index":3}
        predictor=Predictor()
        request={"session_id":"s","frame_index":3,"obj_id":1,"points":"unchanged","point_labels":"unchanged"}
        result=server.sam3_prompt_with_refinement(predictor,request,points,lambda x,y:(x,y),lambda outputs:outputs)
        self.assertTrue(np.array_equal(result,corrected))
        self.assertEqual(predictor.requests,[request,request])
        self.assertEqual(predictor.streams[0]["max_frame_num_to_track"],0)
        self.assertEqual(predictor.streams[0]["start_frame_index"],3)

    def test_sam3_skips_refinement_when_first_prediction_honors_points(self):
        points=[{"x":.2,"y":.5,"label":1},{"x":.8,"y":.5,"label":0}]
        selected=np.zeros((10,10,3),dtype=np.uint8);selected[:,1:4,2]=255
        class Predictor:
            def handle_request(self,request): return {"outputs":selected}
            def handle_stream_request(self,request): self.fail("Unexpected propagation")
        diagnostics=[]
        result=server.sam3_prompt_with_refinement(Predictor(),{"session_id":"s","frame_index":0},points,lambda x,y:(x,y),lambda output:output,diagnostics=diagnostics)
        self.assertTrue(np.array_equal(result,selected))
        self.assertEqual(diagnostics[0]["unhonoredPointNumbers"],[])
        self.assertEqual(len(diagnostics),1)

    def test_sam3_refinement_enables_previous_mask_input_on_tracker(self):
        tracker=types.SimpleNamespace(iter_use_prev_mask_pred=False,add_all_frames_to_correct_as_cond=False)
        predictor=types.SimpleNamespace(model=types.SimpleNamespace(tracker=types.SimpleNamespace(model=tracker)))
        server.sam3_enable_native_refinement(predictor)
        self.assertTrue(tracker.iter_use_prev_mask_pred)
        self.assertTrue(tracker.add_all_frames_to_correct_as_cond)

    def test_sam3_refinement_discards_only_missing_consolidated_output_indices(self):
        state={"output_dict":{"cond_frame_outputs":{0:object()},"non_cond_frame_outputs":{2:object()}},
               "consolidated_frame_inds":{"cond_frame_outputs":{0},"non_cond_frame_outputs":{0,2}}}
        predictor=types.SimpleNamespace(_get_session=lambda sid:{"state":{"tracker_inference_states":[state]}})
        server.sam3_reconcile_tracker_output_indices(predictor,"session")
        self.assertEqual(state["consolidated_frame_inds"]["cond_frame_outputs"],{0})
        self.assertEqual(state["consolidated_frame_inds"]["non_cond_frame_outputs"],{2})

    def test_sam3_checks_consolidated_indices_immediately_before_propagation(self):
        state={"output_dict":{"cond_frame_outputs":{0:object()},"non_cond_frame_outputs":{}},
               "consolidated_frame_inds":{"cond_frame_outputs":{0},"non_cond_frame_outputs":{0}}}
        def propagate(actual_state, **kwargs):
            self.assertEqual(actual_state["consolidated_frame_inds"]["non_cond_frame_outputs"],set())
            return iter(["ok"])
        tracker=types.SimpleNamespace(model=types.SimpleNamespace(iter_use_prev_mask_pred=False),propagate_in_video=propagate)
        predictor=types.SimpleNamespace(model=types.SimpleNamespace(tracker=tracker))
        server.sam3_enable_native_refinement(predictor)
        self.assertEqual(list(tracker.propagate_in_video(state,start_frame_idx=0)),["ok"])

    def test_sam3_promotes_new_refinement_over_old_conditioning_anchor(self):
        refined=object(); other=object()
        state={"output_dict":{"cond_frame_outputs":{0:object()}},
               "temp_output_dict_per_obj":{0:{"cond_frame_outputs":{},"non_cond_frame_outputs":{0:refined,3:other}}}}
        server.sam3_promote_refined_anchor_outputs(state)
        temp=state["temp_output_dict_per_obj"][0]
        self.assertIs(temp["cond_frame_outputs"][0],refined)
        self.assertEqual(temp["non_cond_frame_outputs"],{3:other})

    def test_sam3_speckle_cleanup_keeps_excluded_points_clear(self):
        mask=np.zeros((40,40,3),dtype=np.uint8);mask[10:30,10:30,2]=255
        mask[20,20,2]=0;mask[2,2,2]=255
        points=[{"x":.35,"y":.35,"label":1}]
        cleaned=server.sam3_clean_refinement_speckles(mask,points,lambda x,y:(x,y))
        self.assertEqual(cleaned[20,20,2],255)
        self.assertEqual(cleaned[2,2,2],0)
        points.append({"x":20/39,"y":20/39,"label":0})
        protected=server.sam3_clean_refinement_speckles(mask,points,lambda x,y:(x,y))
        self.assertEqual(protected[20,20,2],0)

    def test_correction_failure_message_says_exclude_inside_blue_means_sam3_failed(self):
        exclude=server.sam3_anchor_failure({"x":.3304,"y":.7195,"label":0},15,8)
        include=server.sam3_anchor_failure({"x":.3304,"y":.7195,"label":1},2,8)
        self.assertIn("Exclude correction at source frame 8, point 15",exclude)
        self.assertIn("is still inside the selected mask",exclude)
        self.assertIn("SAM3 did not honor this Exclude",exclude)
        self.assertIn("even when that area is blue",exclude)
        self.assertIn("Do not move it outside",exclude)
        self.assertIn("SAM3 did not honor Include at source frame 8, point 2",include)
        self.assertIn("is outside the selected mask",include)
        self.assertIn("intended person",include)
        export_exclude=server.sam3_anchor_export_failure({"x":.3304,"y":.7195,"label":0},15,8)
        self.assertIn("is still inside the selected mask",export_exclude)
        self.assertIn("SAM3 did not honor this Exclude",export_exclude)
        self.assertIn("Do not move it outside",export_exclude)
        self.assertNotIn("move Include farther inside",export_exclude)

    def test_preview_saves_overlay_and_marks_unhonored_exclude_as_needs_correction(self):
        from PIL import Image
        from types import SimpleNamespace
        from contextlib import nullcontext
        points=[{"frame":0,"x":.20,"y":.5,"label":1},{"frame":0,"x":.30,"y":.5,"label":0}]
        with server.db() as conn:
            conn.execute("UPDATE projects SET mask_points=? WHERE id='test'",(json.dumps(points),))
        source=Image.new("RGB",(64,36),(10,20,30));source_path=self.root/"preview-source.png";source.save(source_path)
        class Predictor:
            def handle_request(self,request):
                if request["type"]=="start_session": return {"session_id":"preview-session"}
                if request["type"]=="add_prompt":
                    # Simulate a user switching projects/media while SAM3 is
                    # running. The worker must still write under the queued
                    # snapshot, never under these now-current revisions.
                    with server.db() as conn:
                        row=conn.execute("SELECT settings FROM projects WHERE id='test'").fetchone()
                        current=json.loads(row["settings"] or "{}")
                        current.update({"_mediaRevisionOverride":"new-media-revision",
                                        "_videoRevisionOverride":"new-video-revision"})
                        conn.execute("UPDATE projects SET settings=? WHERE id='test'",(json.dumps(current),))
                    mask=np.zeros((1,36,64),dtype=bool);mask[:,:, :32]=True
                    return {"outputs":{"out_obj_ids":np.array([1]),"out_binary_masks":mask}}
                return {"is_success":True}
            def handle_stream_request(self,request):
                yield {"frame_index":0}
            def shutdown(self): pass
        queued_project=server.get_project("test")
        args={"_maskPointsSnapshot":points,"_videoRevision":queued_project["video_revision"],
              "_sourceMediaRevision":queued_project["media_revision"],
              "_pointRevision":server.mask_points_revision(points)}
        job_id="synthetic-preview-job"
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES(?,'test','mask_preview','running',1,'preview','Preview running',?)",
                (job_id,json.dumps({"frame":0,**args})))
        fake_torch=SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:False),float32=object(),int32=object(),
            as_tensor=lambda *args,**kwargs:object(),is_tensor=lambda value:False)
        fake_preprocessor=types.ModuleType("preprocessing.sam3.preprocessor")
        fake_preprocessor._load_predictor=lambda **kwargs:Predictor()
        fake_preprocessor.encode_sam3_keyword_prompts=lambda *args,**kwargs:{"<text placeholder>":{}}
        def color_mask(outputs,height,width,**kwargs):
            colored=np.zeros((height,width,3),dtype=np.uint8)
            colored[:,:,2]=outputs["out_binary_masks"][0].astype(np.uint8)*255
            return colored
        fake_preprocessor._sam3_outputs_to_binary_mask=color_mask
        with patch.object(server,"media_info",return_value={"width":64,"height":36,"frames":9,"fps":24}), \
             patch.object(server,"frame_path",return_value=source_path), \
             patch.object(server,"decode_mask_preview_frame",return_value=(np.zeros((36,64,3),dtype=np.uint8),64,36)), \
             patch.object(server,"wan_generation_lock",return_value=nullcontext()), \
             patch.dict("sys.modules",{"torch":fake_torch,"preprocessing.sam3":types.ModuleType("preprocessing.sam3"),
                 "preprocessing.sam3.preprocessor":fake_preprocessor}):
            result=server.run_mask_preview(job_id,"test",0,args)
        self.assertEqual(result["reviewState"],"needs_correction")
        self.assertIn("Exclude correction at source frame 1, point 2",result["message"])
        artifact=server.mask_preview_artifact_for_job("test",0,job_id,
            args["_videoRevision"],args["_pointRevision"],args["_sourceMediaRevision"])
        self.assertIn(args["_sourceMediaRevision"],str(artifact))
        metadata=json.loads(artifact.with_suffix(".json").read_text())
        self.assertEqual(metadata["mediaRevision"],args["_sourceMediaRevision"])
        self.assertEqual(metadata["videoRevision"],args["_videoRevision"])
        self.assertEqual(metadata["reviewState"],"needs_correction")
        self.assertTrue(metadata["anchorIssues"])

    def test_single_frame_preview_decoder_does_not_transcode_the_clip(self):
        from types import SimpleNamespace
        decoded=SimpleNamespace(returncode=0,stdout=bytes(832*480*3),stderr=b"")
        with patch.object(server.subprocess,"run",return_value=decoded) as run:
            frame,width,height=server.decode_mask_preview_frame(self.video,1)
        self.assertEqual(frame.shape,(480,832,3))
        self.assertEqual((width,height),(832,480))
        command=run.call_args.args[0]
        self.assertIn("select=eq(n\\,1)",command[command.index("-vf")+1])
        self.assertIn("scale=832:480:force_original_aspect_ratio=decrease",command[command.index("-vf")+1])
        self.assertNotIn("libx264",command)
        self.assertNotIn("-crf",command)

    def test_editor_frame_uses_exact_source_index_not_average_fps_seek(self):
        def fake_ffmpeg(command,**kwargs):
            Path(command[-1]).write_bytes(b"decoded-jpeg")
        with patch.object(server,"_run",side_effect=fake_ffmpeg) as run:
            frame=server.frame_path("test",7)
        command=run.call_args.args[0]
        self.assertIn("select=eq(n\\,7)",command[command.index("-vf")+1])
        self.assertNotIn("-ss",command)
        self.assertTrue(frame.is_file())
        self.assertEqual(server.media_revision(server.get_project("test")),frame.parent.parent.name)

    def test_editor_frame_rejects_indices_outside_current_video(self):
        with patch.object(server,"_run") as run:
            with self.assertRaises(server.HTTPException) as error:
                server.frame_path("test",9)
        self.assertEqual(error.exception.status_code,416)
        run.assert_not_called()

    def test_completed_track_overlay_and_attachment_work_with_encrypted_phone_video(self):
        encrypted=self.root/"video-encrypted.mp4.scailenc"
        server.encrypt_file(self.video,encrypted)
        with server.db() as conn:
            conn.execute("UPDATE projects SET video_path=? WHERE id='test'",(str(encrypted),))
        mask=self.install_mask()

        # The reviewed track is complete; overlay geometry must come from the
        # upload metadata instead of trying to feed .scailenc to FFmpeg.
        with patch.object(server,"frame_path",side_effect=AssertionError("overlay must not decode source video")):
            response=self.client.get("/api/v1/projects/test/mask-frame/8",headers={"X-Scail-Token":server.TOKEN})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["content-type"],"image/png")
        self.assertTrue(response.content.startswith(b"\x89PNG\r\n\x1a\n"))

        project=server.get_project("test")
        attached=self.client.post("/api/v1/projects/test/mask/attach",headers={"X-Scail-Token":server.TOKEN},json={
            "mediaRevision":project["media_revision"],"maskSha256":server.file_hash(mask),"startFrame":0,"endFrame":8})
        self.assertEqual(attached.status_code,200,attached.text)
        self.assertTrue(attached.json()["attached"])
        self.assertEqual(attached.json()["frameCount"],9)

    def test_single_frame_preview_decoder_returns_selected_video_frame(self):
        frame,width,height=server.decode_mask_preview_frame(self.video,3,64,36)
        self.assertEqual((width,height),(64,36))
        self.assertEqual(frame.shape,(36,64,3))
        self.assertGreater(float(frame[:,:,0].mean()),float(frame[:,:,1].mean()))

    def test_track_submission_is_blocked_by_current_failed_preview_until_points_change(self):
        points=[{"frame":0,"x":.2,"y":.5,"label":1},{"frame":0,"x":.3,"y":.5,"label":0}]
        with server.db() as conn:
            conn.execute("UPDATE projects SET mask_points=? WHERE id='test'",(json.dumps(points),))
        preview=server.mask_preview_cache_path("test",0,"failed-preview")
        preview.parent.mkdir(parents=True,exist_ok=True);preview.write_bytes(b"synthetic overlay")
        message=server.sam3_anchor_failure(points[1],2,1)
        preview.with_suffix(".json").write_text(json.dumps({
            "kind":"single_frame_preview","frame":0,"producerJobId":"failed-preview",
            "videoRevision":server.video_revision(server.get_project("test")),
            "pointRevision":server.mask_points_revision(points),"reviewState":"needs_correction",
            "reviewMessage":"Preview needs correction. "+message+" Full tracking was not started."}))
        response=self.client.post("/api/v1/projects/test/track-mask",headers=self.headers,json={"startFrame":0,"endFrame":8})
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn("Exclude correction at source frame 1, point 2",response.text)
        self.assertIn("Full tracking was not started",response.text)
        response=self.client.post("/api/v1/projects/test/mask-points",headers=self.headers,json=[
            {"frame":0,"x":.2,"y":.5,"label":1},{"frame":0,"x":.8,"y":.5,"label":0}])
        self.assertEqual(response.status_code,200,response.text)
        self.assertIsNone(server.mask_preview_correction_issue("test",0))

    def test_track_submission_requires_reviewed_preview_before_queuing_long_tracking(self):
        points=[{"frame":0,"x":.2,"y":.5,"label":1},{"frame":0,"x":.8,"y":.5,"label":0}]
        with server.db() as conn:
            conn.execute("UPDATE projects SET mask_points=? WHERE id='test'",(json.dumps(points),))
        response=self.client.post("/api/v1/projects/test/track-mask",headers=self.headers,json={"startFrame":0,"endFrame":8})
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn("Check source frame 1",response.text)
        self.assertIn("tracking has not started",response.text)
        with server.db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs WHERE kind='track'").fetchone()[0],0)

    def test_reference_scale_match_validates_the_verified_job_mask_not_an_unbound_local(self):
        digest=server.file_hash(self.video)
        contract={"applied":True,"sourceMaskSha256":digest}
        self.assertIsNone(server.validate_reference_scale_match_mask(contract,str(self.video),digest))
        with self.assertRaisesRegex(RuntimeError,"differs from the mask submitted"):
            server.validate_reference_scale_match_mask({**contract,"sourceMaskSha256":"0"*64},str(self.video),digest)
        with self.assertRaisesRegex(RuntimeError,"no longer attached"):
            server.validate_reference_scale_match_mask(contract,"","")

    def test_shared_gpu_lease_records_and_clears_owner_without_starting_inference(self):
        import threading
        lock_path=self.root/"gpu.lock"
        lease=server._SharedWanGenerationLease(threading.RLock(),"android","test-job","SAM3 test")
        lease.lease_path=lock_path
        with lease:
            owner=json.loads(lock_path.with_suffix(".lock.owner.json").read_text())
            self.assertEqual(owner["client"],"android")
            self.assertEqual(owner["jobId"],"test-job")
            self.assertEqual(owner["pid"],__import__("os").getpid())
        self.assertFalse(lock_path.with_suffix(".lock.owner.json").exists())

    def test_trim_mapping_records_source_and_relative_frames_and_rejects_outside(self):
        points=server.points_for_trim([{"frame":8,"x":.5,"y":.5,"label":0}],5,10)
        self.assertEqual(points[0]["frame"],3)
        self.assertEqual(points[0]["sourceFrame"],8)
        self.assertEqual(points[0]["trimFrame"],3)
        with self.assertRaisesRegex(ValueError,"outside the selected clip"):
            server.tracking_points_for_range([{"frame":4,"label":1}],20,5,10)

    def test_project_mask_manifest_exposes_hash_revision_range_and_correction_frames(self):
        self.install_mask()
        response=self.client.get("/api/v1/projects/test",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        project=response.json()
        manifest=project["mask_manifest"]
        self.assertEqual(manifest["artifactId"],project["mask_sha256"])
        self.assertEqual((manifest["startFrame"],manifest["endFrame"]),(0,8))
        self.assertEqual(manifest["correctionFrames"],[0])
        self.assertEqual(manifest["issues"],[])

    def test_mask_manifest_exposes_producer_and_point_revision(self):
        mask=self.install_mask()
        metadata_path=mask.with_suffix(".json")
        metadata=json.loads(metadata_path.read_text())
        metadata.update({"producerJobId":"track-job-123","pointRevision":server.mask_points_revision(self.points)})
        metadata_path.write_text(json.dumps(metadata))
        response=self.client.get("/api/v1/projects/test",headers=self.headers)
        manifest=response.json()["mask_manifest"]
        self.assertEqual(manifest["producerJobId"],"track-job-123")
        self.assertEqual(manifest["pointRevision"],server.mask_points_revision(self.points))

    def test_failed_rebuild_hides_prior_mask_but_preserves_diagnostic_file(self):
        mask=self.install_mask()
        self.assertTrue(server.get_project("test")["mask_ready"])
        server.clear_mask_after_tracking_failure("test","A correction was not honored")
        project=server.get_project("test")
        self.assertFalse(project["mask_ready"])
        self.assertIsNone(project["mask_manifest"])
        self.assertTrue(mask.is_file())

    def test_single_frame_preview_cache_is_separate_from_reviewed_track(self):
        mask=self.install_mask()
        project=server.get_project("test")
        tracked=server.derived_dir("test")/"preview"/f"tracked-mask-{project['mask_sha256'][:20]}-000000.png"
        tracked.parent.mkdir(parents=True,exist_ok=True);tracked.write_bytes(b"tracked-artifact")
        preview=server.mask_preview_cache_path("test",0,"preview-job-1")
        preview.parent.mkdir(parents=True,exist_ok=True);preview.write_bytes(b"single-frame-artifact")
        self.assertEqual(server.mask_frame_path("test",0),tracked)
        self.assertEqual(server.latest_mask_preview_path("test",0),preview)
        self.assertNotEqual(server.mask_frame_path("test",0),server.latest_mask_preview_path("test",0))

    def test_preview_job_completion_accepts_its_revision_keyed_saved_artifact(self):
        job_id="preview-job-complete"
        preview=server.mask_preview_cache_path("test",0,job_id)
        preview.parent.mkdir(parents=True,exist_ok=True)
        preview.write_bytes(b"saved-preview-overlay")
        metadata={"artifactId":server.file_hash(preview),"producerJobId":job_id,
            "mediaRevision":server.media_revision(server.get_project("test")),
            "videoRevision":server.video_revision(server.get_project("test")),
            "pointRevision":server.mask_points_revision(self.points),"frame":0,
            "startFrame":0,"endFrame":0,"kind":"single_frame_preview"}
        preview.with_suffix(".json").write_text(json.dumps(metadata))
        resolved=server.mask_preview_artifact_for_job("test",0,job_id)
        self.assertEqual(resolved,preview)

    def test_preview_job_completion_rejects_missing_or_wrong_job_artifact(self):
        with self.assertRaisesRegex(RuntimeError,"without saving"):
            server.mask_preview_artifact_for_job("test",0,"missing-preview-job")
        job_id="preview-job-wrong-owner"
        preview=server.mask_preview_cache_path("test",0,job_id)
        preview.parent.mkdir(parents=True,exist_ok=True);preview.write_bytes(b"saved")
        preview.with_suffix(".json").write_text(json.dumps({"artifactId":server.file_hash(preview),
            "producerJobId":"another-job","videoRevision":server.video_revision(server.get_project("test")),
            "pointRevision":server.mask_points_revision(self.points),"frame":0,"kind":"single_frame_preview"}))
        with self.assertRaisesRegex(RuntimeError,"does not match"):
            server.mask_preview_artifact_for_job("test",0,job_id)

    def test_preview_download_is_bound_to_the_completed_job_snapshot(self):
        project=server.get_project("test")
        job_id="preview-job-snapshot-download"
        snapshot={"frame":0,"_videoRevision":project["video_revision"],
            "_pointRevision":server.mask_points_revision(project["mask_points"]),
            "_sourceMediaRevision":project["media_revision"],"_maskPointsSnapshot":project["mask_points"]}
        preview=server.mask_preview_cache_path("test",0,job_id,snapshot["_sourceMediaRevision"],
            snapshot["_videoRevision"],snapshot["_pointRevision"])
        preview.parent.mkdir(parents=True,exist_ok=True)
        preview.write_bytes(b"the exact completed overlay")
        preview.with_suffix(".json").write_text(json.dumps({
            "kind":"single_frame_preview","frame":0,"producerJobId":job_id,
            "mediaRevision":snapshot["_sourceMediaRevision"],"videoRevision":snapshot["_videoRevision"],
            "pointRevision":snapshot["_pointRevision"],"artifactId":server.file_hash(preview)}))
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES(?,'test','mask_preview','complete',1,'complete','done',?)",
                (job_id,json.dumps(snapshot)))

        response=self.client.get(f"/api/v1/projects/test/mask-preview-frame/0?jobId={job_id}",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.content,b"the exact completed overlay")
        self.assertEqual(response.headers.get("x-mask-preview-job"),job_id)

        # An old result cannot be misrepresented as the current selection.
        with server.db() as conn:
            conn.execute("UPDATE projects SET settings=? WHERE id='test'",(json.dumps({"_videoRevisionOverride":"new-video"}),))
        stale=self.client.get(f"/api/v1/projects/test/mask-preview-frame/0?jobId={job_id}",headers=self.headers)
        self.assertEqual(stale.status_code,409,stale.text)
        self.assertIn("changed after this preview",stale.text)

    def test_preview_endpoint_rejects_a_preview_from_an_old_point_revision(self):
        preview=server.mask_preview_cache_path("test",0,"preview-job-old")
        preview.parent.mkdir(parents=True,exist_ok=True);preview.write_bytes(b"stale")
        preview.with_suffix(".json").write_text(json.dumps({"videoRevision":server.video_revision(server.get_project("test")),
            "pointRevision":"old-points","producerJobId":"preview-job-old"}))
        response=self.client.get("/api/v1/projects/test/mask-preview-frame/0",headers=self.headers)
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn("corrections changed",response.text)

    def test_tracking_uses_one_session_and_one_forward_pass_for_zero_start(self):
        import subprocess
        from types import SimpleNamespace
        from PIL import Image
        order=[];directions=[];refinement_flags=[]
        class Predictor:
            use_prev_mem_frame=False
            def handle_request(self,req):
                if req["type"]=="start_session":
                    sid=f"s{len([x for x in order if x[0]=='session'])}"
                    order.append(("session",sid));return {"session_id":sid}
                if req["type"]=="add_prompt":
                    refinement_flags.append(self.use_prev_mem_frame)
                    order.append(("anchor",req["session_id"],req["frame_index"],tuple(req["point_labels"])))
                    mask=np.ones((1,8,8),dtype=bool)
                    if req["frame_index"]==4:
                        # Model previous-memory refinement: without it, the
                        # installed wrapper can return an empty target on a
                        # fresh Exclude-only frame.
                        if not self.use_prev_mem_frame: mask[:]=False
                        mask[0,3,5]=False
                    return {"outputs":{"out_obj_ids":np.array([1]),"out_binary_masks":mask}}
                return {"is_success":True}
            def handle_stream_request(self,req):
                direction=req["propagation_direction"]; directions.append(direction)
                order.append(("propagate",direction,req["start_frame_index"]))
                end=req["start_frame_index"]+req["max_frame_num_to_track"]
                indices=range(req["start_frame_index"],min(end,4)+1) if direction=="forward" else range(req["start_frame_index"]-1,max(end,0)-1,-1)
                for i in indices:
                    mask=np.ones((1,8,8),dtype=bool)
                    mask[0,3,5]=False
                    yield {"frame_index":i,"outputs":{"out_obj_ids":np.array([1]),"out_binary_masks":mask}}
            def shutdown(self): pass
        points=[{"frame":0,"x":.3,"y":.4,"label":1},{"frame":4,"x":.7,"y":.4,"label":0}]
        source=self.root/"source.png";Image.new("RGB",(8,8)).save(source)
        target=self.root/"tracked.mkv"
        import subprocess as std_subprocess
        real_run=std_subprocess.run
        def decode_or_real(command,*args,**kwargs):
            if command and str(command[0]).lower().endswith("ffmpeg.exe") and "select=eq" not in " ".join(map(str,command)):
                return SimpleNamespace(returncode=0,stdout=bytes(8*8*3*5),stderr=b"")
            return real_run(command,*args,**kwargs)
        with patch.object(server,"media_info",return_value={"width":8,"height":8,"frames":5,"fps":24}), \
             patch.object(server,"frame_path",return_value=source), \
             patch.object(server.subprocess,"run",side_effect=decode_or_real), \
             patch("torch.cuda.is_available",return_value=False), \
             patch("preprocessing.sam3.preprocessor.encode_sam3_keyword_prompts",return_value={"<text placeholder>":{}}), \
             patch("preprocessing.sam3.preprocessor._load_predictor",return_value=Predictor()):
            server.make_sam3_colored_mask("test",self.video,points,target,lambda *args:None,publish_to_editor=False)
        self.assertEqual(directions,["forward"])
        self.assertEqual(len([x for x in order if x[0]=="session"]),1)
        self.assertEqual([x for x in order if x[0]=="propagate"],[('propagate','forward',0)])
        self.assertEqual([x[3] for x in order if x[0]=="anchor"],[(1,),(0,)])
        self.assertLess(order.index(("propagate","forward",0)),next(i for i,x in enumerate(order) if x[0]=="anchor" and x[2]==4))
        # The implementation enables Wan2GP's native previous-memory
        # refinement before applying the Exclude-only correction.
        self.assertEqual(refinement_flags,[True,True])

        with patch.object(server,"media_info",return_value={"width":8,"height":8,"frames":5,"fps":24}):
            # Intermediate frames come from the same predictor traversal.
            frames_out=subprocess.run([str(server.FFMPEG),"-v","error","-i",str(target),"-f","rawvideo","-pix_fmt","rgb24","pipe:1"],capture_output=True,check=True).stdout
        result=np.frombuffer(frames_out,dtype=np.uint8).reshape(5,8,8,3)
        self.assertEqual(int(result[1,2,2,2]),255)
        self.assertEqual(int(result[2,2,2,2]),255)
        self.assertEqual(int(result[3,2,2,2]),255)
        self.assertEqual(server.media_info(target)["frames"],5)

    def test_tracking_uses_shared_wan_lock_without_booting_full_wgp_runtime(self):
        from contextlib import nullcontext

        class Reporter:
            def update(self,*args,**kwargs): pass
            def start(self): pass
            def close(self): pass

        def write_control(_video,control,*_args):
            Path(control).parent.mkdir(parents=True,exist_ok=True)
            Path(control).write_bytes(b"control")

        def write_mask(_project,_control,_points,target,_progress,**_kwargs):
            Path(target).parent.mkdir(parents=True,exist_ok=True)
            Path(target).write_bytes(b"mask")

        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message) VALUES(?,?,?,?,?,?,?)",
                         ("track-without-wgp-runtime","test","track","queued",0,"queued",""))
        with patch.object(server,"wan_session",side_effect=AssertionError("full Wan2GP runtime must not be started for SAM3 tracking")) as full_runtime, \
             patch.object(server,"wan_generation_lock",return_value=nullcontext()) as shared_lock, \
             patch.object(server,"ProgressHeartbeat",return_value=Reporter()), \
             patch.object(server,"media_info",return_value={"frames":9,"width":64,"height":36,"fps":24}), \
             patch.object(server,"prepare_control_video",side_effect=write_control), \
             patch.object(server,"make_sam3_colored_mask",side_effect=write_mask):
            server.run_tracking("track-without-wgp-runtime","test",{"startFrame":0,"endFrame":8})
        full_runtime.assert_not_called()
        shared_lock.assert_called_once_with(None,"track-without-wgp-runtime","SAM3 full-mask tracking")
        self.assertTrue(server.get_project("test")["mask_ready"])

    def test_empty_exclude_only_anchor_reuses_safe_same_frame_prediction(self):
        import subprocess
        from types import SimpleNamespace
        from PIL import Image
        propagated=[]
        class Predictor:
            use_prev_mem_frame=False
            def handle_request(self,req):
                if req["type"]=="start_session": return {"session_id":"single"}
                if req["type"]=="add_prompt":
                    mask=np.ones((1,8,8),dtype=bool)
                    if req["frame_index"]==4: mask[:]=False
                    return {"outputs":{"out_obj_ids":np.array([1]),"out_binary_masks":mask}}
                return {"is_success":True}
            def handle_stream_request(self,req):
                propagated.append(req)
                end=req["start_frame_index"]+req["max_frame_num_to_track"]
                def frames():
                    for i in range(req["start_frame_index"],min(end,4)+1):
                        mask=np.ones((1,8,8),dtype=bool);mask[0,3,5]=False
                        yield {"frame_index":i,"outputs":{"out_obj_ids":np.array([1]),"out_binary_masks":mask}}
                return frames()
            def shutdown(self): pass
        points=[{"frame":0,"x":.3,"y":.4,"label":1},{"frame":4,"x":.7,"y":.4,"label":0}]
        source=self.root/"source.png";Image.new("RGB",(8,8)).save(source)
        target=self.root/"empty-exclude-anchor.mkv"
        real_run=subprocess.run
        def decode(command,*args,**kwargs):
            if command and str(command[0]).lower().endswith("ffmpeg.exe") and "select=eq" not in " ".join(map(str,command)):
                return SimpleNamespace(returncode=0,stdout=bytes(8*8*3*5),stderr=b"")
            return real_run(command,*args,**kwargs)
        with patch.object(server,"media_info",return_value={"width":8,"height":8,"frames":5,"fps":24}), \
             patch.object(server,"frame_path",return_value=source), patch.object(server.subprocess,"run",side_effect=decode), \
             patch("torch.cuda.is_available",return_value=False), \
             patch("preprocessing.sam3.preprocessor.encode_sam3_keyword_prompts",return_value={"<text placeholder>":{}}), \
             patch("preprocessing.sam3.preprocessor._load_predictor",return_value=Predictor()):
            server.make_sam3_colored_mask("test",self.video,points,target,lambda *args:None,publish_to_editor=False)
        self.assertEqual(len(propagated),1)
        self.assertEqual(propagated[0]["max_frame_num_to_track"],4)
        frames=subprocess.run([str(server.FFMPEG),"-v","error","-i",str(target),"-f","rawvideo","-pix_fmt","rgb24","pipe:1"],capture_output=True,check=True).stdout
        masks=np.frombuffer(frames,dtype=np.uint8).reshape(5,8,8,3)
        self.assertGreater(int((masks[4,:,:,2]>masks[4,:,:,0]).sum()),0)
        self.assertFalse(bool(masks[4,3,5,2]>masks[4,3,5,0]))

    def test_invalid_exclude_anchor_fails_after_only_its_prefix_was_tracked(self):
        import subprocess
        from types import SimpleNamespace
        from PIL import Image
        propagated=[]
        class Predictor:
            def handle_request(self,req):
                if req["type"]=="start_session": return {"session_id":"single"}
                if req["type"]=="add_prompt":
                    return {"outputs":{"out_obj_ids":np.array([1]),"out_binary_masks":np.ones((1,8,8),dtype=bool)}}
                return {"is_success":True}
            def handle_stream_request(self,req):
                propagated.append(req)
                end=req["start_frame_index"]+req["max_frame_num_to_track"]
                return iter({"frame_index":i,"outputs":{"out_obj_ids":np.array([1]),"out_binary_masks":np.ones((1,8,8),dtype=bool)}}
                    for i in range(req["start_frame_index"],min(end,4)+1))
            def shutdown(self): pass
        points=[{"frame":0,"x":.3,"y":.4,"label":1},{"frame":4,"x":.7,"y":.4,"label":0}]
        source=self.root/"source.png";Image.new("RGB",(8,8)).save(source)
        target=self.root/"invalid-anchor.mkv"
        real_run=subprocess.run
        def decode(command,*args,**kwargs):
            if command and str(command[0]).lower().endswith("ffmpeg.exe") and "select=eq" not in " ".join(map(str,command)):
                return SimpleNamespace(returncode=0,stdout=bytes(8*8*3*5),stderr=b"")
            return real_run(command,*args,**kwargs)
        with patch.object(server,"media_info",return_value={"width":8,"height":8,"frames":5,"fps":24}), \
             patch.object(server,"frame_path",return_value=source), patch.object(server.subprocess,"run",side_effect=decode), \
             patch("torch.cuda.is_available",return_value=False), \
             patch("preprocessing.sam3.preprocessor.encode_sam3_keyword_prompts",return_value={"<text placeholder>":{}}), \
             patch("preprocessing.sam3.preprocessor._load_predictor",return_value=Predictor()):
            with self.assertRaisesRegex(RuntimeError,"Exclude correction at source frame 5"):
                server.make_sam3_colored_mask("test",self.video,points,target,lambda *args:None,publish_to_editor=False)
        self.assertEqual(len(propagated),1)
        self.assertEqual(propagated[0]["max_frame_num_to_track"],4)

    def tearDown(self):
        self.client.close()
        for item in reversed(self.patches):item.stop()
        self.temp.cleanup()

    def install_face_scan(self,raw,scan_id="scan-one"):
        person={"slotId":0,"candidateId":"candidate-one","frameNumber":0,"cropBase64":"AA=="}
        descriptor=server.project_dir("test")/"face-scans"/f"{scan_id}.json"
        descriptor.parent.mkdir(parents=True,exist_ok=True)
        descriptor.write_text(json.dumps({"version":1,"scanId":scan_id,"rawArtifactId":raw["id"],"rawSha256":raw["sha256"],"candidates":[{**person,"embedding":[1.0]*512}]}),encoding="utf-8")
        with server.db() as conn:
            conn.execute("INSERT INTO face_scans(id,project_id,raw_artifact_id,raw_sha256,people_json,created,descriptor_sha256) VALUES(?,'test',?,?,?,1,?)",(scan_id,raw["id"],raw["sha256"],json.dumps([person]),server.file_hash(descriptor)))
        return descriptor

    def install_mask(self):
        mask=server.derived_dir("test")/"masks"/"person.mkv"
        mask.parent.mkdir(parents=True)
        frames=np.zeros((9,64,64,3),dtype=np.uint8)
        for n in range(9):frames[n,20:40,5+n:13+n,2]=255
        import subprocess
        result=subprocess.run([str(server.FFMPEG),"-y","-v","error","-f","rawvideo","-pix_fmt","rgb24","-s","64x64","-r","24","-i","pipe:0","-c:v","ffv1",str(mask)],input=frames.tobytes(),capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        meta={"mediaRevision":server.media_revision(server.get_project("test")),"videoRevision":server.video_revision(server.get_project("test")),"points":self.points,"pointRevision":server.mask_points_revision(self.points),"producerJobId":"test-track","frames":9,"maskBytes":mask.stat().st_size,"maskSha256":server.file_hash(mask)}
        mask.with_suffix(".json").write_text(json.dumps(meta))
        with server.db() as conn:conn.execute("UPDATE projects SET mask_path=? WHERE id='test'",(str(mask),))
        return mask

    def approve_prepared(self,route="original"):
        from PIL import Image,ImageDraw
        project=server.get_project("test")
        source=Path(project["reference_path"] if route=="original" else project["guide_path"])
        source_sha=server.file_hash(source)
        artifact_id="prepared-"+route
        directory=server.project_dir("test")/"references"/artifact_id
        directory.mkdir(parents=True,exist_ok=True)
        image_path=directory/"prepared-reference.png"
        mask_path=directory/"semantic-mask.png"
        with Image.open(source) as image: image.convert("RGB").resize((832,480)).save(image_path)
        mask=Image.new("RGB",(832,480),(0,0,0));ImageDraw.Draw(mask).rectangle((300,100,500,400),fill=(0,0,255));mask.save(mask_path)
        revision=server.reference_revision(project,route)
        with server.db() as conn:
            conn.execute("INSERT INTO prepared_references(id,project_id,status,route,source_revision,source_path,source_sha256,preparation_version,fit_mode,width,height,image_path,image_sha256,mask_path,mask_sha256,transform_json,approved,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (artifact_id,"test","ready",route,revision,str(source),source_sha,1,"preserve",832,480,str(image_path),server.file_hash(image_path),str(mask_path),server.file_hash(mask_path),"{}",1,1.0))
            approval={"choice":route,"artifactId":artifact_id,"imageSha256":server.file_hash(image_path),"maskSha256":server.file_hash(mask_path),"sourceRevision":revision}
            row=conn.execute("SELECT settings FROM projects WHERE id='test'").fetchone()
            settings=json.loads(row["settings"] or "{}");settings["referenceApproval"]=approval
            conn.execute("UPDATE projects SET guide_choice=?,settings=? WHERE id='test'",(route,json.dumps(settings)))
        return server.get_project("test"),image_path,approval

    def test_render_requires_completed_track_not_just_dots(self):
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json={"referenceChoice":"original","requireTrackedMask":True})
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn("Build the person mask",response.text)

    def test_selected_mask_export_is_advertised_and_requires_reviewed_mask(self):
        caps=self.client.get("/api/v1/capabilities",headers=self.headers)
        self.assertEqual(caps.status_code,200,caps.text)
        self.assertIn("selected_mask_composite_v1",caps.json()["exportModes"])
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json={
            "referenceChoice":"original","exportMode":"selected_mask_composite_v1","requireTrackedMask":True})
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn("reviewed mask sent",response.text)

    def test_selected_mask_export_rejects_faceforge_instead_of_silently_skipping(self):
        mask=self.install_mask()
        project=server.get_project("test");project.update(mask_ready=True,mask_path=str(mask))
        with patch.object(server,"get_project",return_value=project):
            response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json={
                "referenceChoice":"original","exportMode":"selected_mask_composite_v1","requireTrackedMask":True,
                "faceModel":"saved-face"})
        self.assertEqual(response.status_code,422,response.text)
        self.assertIn("does not support FaceForge",response.text)

    def test_restart_never_requeues_running_inference(self):
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('running','test','qwen','running',0,'qwen','test','{}')")
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('waiting','test','render','queued',1,'queued','test','{}')")
        server.init_db()
        with server.db() as conn: rows={row["id"]:row["status"] for row in conn.execute("SELECT id,status FROM jobs")}
        self.assertEqual(rows,{"running":"interrupted","waiting":"queued"})
        with patch.object(server,"interrupted_qwen_worker",return_value="unknown"): self.assertEqual(server.reconcile_interrupted_job("running"),"unknown")
        with server.db() as conn: self.assertEqual(conn.execute("SELECT status FROM jobs WHERE id='running'").fetchone()[0],"interrupted")

    def test_restart_marks_in_process_tracking_stopped_without_resubmitting(self):
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('track-old','test','track','running',0,'tracking','test','{}')")
        server.init_db()
        self.assertEqual(server.reconcile_interrupted_job("track-old"),"failed")
        with server.db() as conn: self.assertEqual(conn.execute("SELECT status FROM jobs WHERE id='track-old'").fetchone()[0],"failed")

    def test_qwen_recovery_leaves_busy_owned_worker_running_and_cleans_it_only_when_idle(self):
        from types import SimpleNamespace
        import psutil
        worker=self.root/"reference_studio"/"worker";worker.mkdir(parents=True)
        marker=worker/"owned-server.json";marker.write_text(json.dumps({"session":"qwen-job","pid":123,"created":100.0,"url":"http://127.0.0.1:8341"}))
        class FakeProcess:
            terminated=False
            def cmdline(self): return ["G:/softwares/Codex StyleGan/Comfyui/main.py",worker.as_posix()]
            def create_time(self): return 100.0
            def children(self,recursive=True): return []
            def net_connections(self,kind): return [SimpleNamespace(status=psutil.CONN_LISTEN,laddr=SimpleNamespace(port=8341))]
            def terminate(self): self.terminated=True
        class Reply:
            def __init__(self,payload): self.payload=payload
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self): return json.dumps(self.payload).encode()
        process=FakeProcess()
        with patch.object(server,"WANGP",self.root),patch("psutil.Process",return_value=process),patch("urllib.request.urlopen",return_value=Reply({"queue_running":[1],"queue_pending":[]})):
            self.assertEqual(server.interrupted_qwen_worker("qwen-job"),"running")
            self.assertFalse(process.terminated)
        with patch.object(server,"WANGP",self.root),patch("psutil.Process",return_value=process),patch("psutil.wait_procs",return_value=([],[])),patch("urllib.request.urlopen",return_value=Reply({"queue_running":[],"queue_pending":[]})):
            self.assertEqual(server.interrupted_qwen_worker("qwen-job"),"stopped")
        self.assertTrue(process.terminated);self.assertFalse(marker.exists())
        with patch.object(server,"WANGP",self.root),patch("psutil.process_iter",return_value=[]):
            self.assertEqual(server.interrupted_qwen_worker("qwen-job"),"stopped")

    def test_restart_recovers_verified_output_without_repeating_inference(self):
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('render-old','test','render','running',0,'exporting','test','{}')")
        server.register_output_artifact("test","render-old","raw",self.video)
        server.init_db()
        self.assertEqual(server.reconcile_interrupted_job("render-old"),"complete")
        with server.db() as conn: self.assertEqual(conn.execute("SELECT status FROM jobs WHERE id='render-old'").fetchone()[0],"complete")

    def test_restart_recovers_completed_face_and_leaves_upscale_retryable(self):
        raw=server.register_output_artifact("test","render-old","raw",self.video)
        settings={"sourceFace":True,"_sourceArtifactId":raw["id"],"_sourcePath":str(self.video),"_sourceSha256":raw["sha256"],"_rawPath":str(self.video),"_upscale":True}
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('finish-old','test','finish','running',0,'faceforge','test',?)",(json.dumps(settings),))
            conn.execute("INSERT INTO worker_handles(job_id,bridge_job_id) VALUES('finish-old','bridge-job')")
        server.init_db()
        class Reply:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self): return json.dumps({"state":"done","resultPath":str(self_video)}).encode()
        self_video=self.video
        with patch.object(server,"LOGS",self.root/"logs"),patch.object(server,"interrupted_process_present",return_value=False),patch("urllib.request.urlopen",return_value=Reply()):
            self.assertEqual(server.reconcile_interrupted_job("finish-old"),"failed")
        face=server.resolve_latest_output_artifact("test","face","finish-old")
        self.assertEqual(face["source_artifact_id"],raw["id"])
        with patch.object(server,"put_job",return_value="retry-upscale") as enqueue:
            response=self.client.post("/api/v1/jobs/finish-old/retry",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(enqueue.call_args.args[2]["_inputArtifactId"],face["id"])
        self.assertFalse(enqueue.call_args.args[2]["sourceFace"])

    def test_prepared_reference_submission_is_idempotent_and_clears_old_approval(self):
        self.install_mask();self.approve_prepared()
        project=server.get_project("test")
        payload={"route":"original","mediaRevision":project["media_revision"],"sourceSha256":project["reference_sha256"],"fitMode":"preserve","width":832,"height":480}
        calls=[]
        def store_job(project_id,kind,settings,key):
            calls.append((project_id,kind,key))
            with server.db() as conn:
                conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,idempotency_key,settings) VALUES('reference-job',?,?,?,0,'queued','test',?,?)",
                    (project_id,kind,"queued",key,json.dumps(settings)))
            return "reference-job"
        with patch.object(server,"put_job",side_effect=store_job):
            first=self.client.post("/api/v1/projects/test/prepared-references",headers={**self.headers,"Idempotency-Key":"prepare-one"},json=payload)
            second=self.client.post("/api/v1/projects/test/prepared-references",headers={**self.headers,"Idempotency-Key":"prepare-one"},json=payload)
        self.assertEqual(first.status_code,200,first.text);self.assertEqual(second.status_code,200,second.text)
        self.assertEqual(first.json(),second.json());self.assertEqual(len(calls),1)
        refreshed=server.get_project("test")
        self.assertFalse(refreshed["prepared_reference"]["approved"])
        self.assertIsNone(refreshed["guide_choice"])
        self.assertTrue(refreshed["mask_ready"])

    def test_reference_preparation_rejects_exclude_only_corrections(self):
        project=server.get_project("test")
        response=self.client.post("/api/v1/projects/test/prepared-references",headers=self.headers,json={
            "route":"original","mediaRevision":project["media_revision"],"sourceSha256":project["reference_sha256"],
            "fitMode":"preserve","width":832,"height":480,"corrections":[{"frame":0,"x":0.5,"y":0.5,"label":0}]})
        self.assertEqual(response.status_code,422,response.text)
        self.assertIn("Include",response.text)

    def test_output_artifact_download_and_preview_stay_bound_after_newer_project_output(self):
        artifact=server.register_output_artifact("test","render-old","raw",self.video)
        file_response=self.client.get(f"/api/v1/output-artifacts/{artifact['id']}/file",headers=self.headers)
        self.assertEqual(file_response.status_code,200)
        self.assertEqual(server.hashlib.sha256(file_response.content).hexdigest(),artifact["sha256"])
        manifest=self.client.get(f"/api/v1/output-artifacts/{artifact['id']}/previews",headers=self.headers)
        self.assertEqual(manifest.status_code,200,manifest.text)
        frames=manifest.json()["frames"]
        self.assertEqual(len(frames),3)
        self.assertIn(artifact["id"],frames[0]["url"])
        new_output=self.root/"newer.mp4"
        server._run([str(server.FFMPEG),"-y","-v","error","-f","lavfi","-i","color=blue:s=64x36:r=24","-frames:v","3",str(new_output)])
        with server.db() as conn: conn.execute("UPDATE projects SET raw_path=? WHERE id='test'",(str(new_output),))
        after=self.client.get(f"/api/v1/output-artifacts/{artifact['id']}/file",headers=self.headers)
        self.assertEqual(after.status_code,200)
        self.assertEqual(server.hashlib.sha256(after.content).hexdigest(),artifact["sha256"])
        frame_response=self.client.get(frames[0]["url"],headers=self.headers)
        self.assertEqual(frame_response.status_code,200,frame_response.text)

    def test_saved_face_preview_and_render_reference_are_authenticated_and_bound(self):
        from safetensors.numpy import save_file
        face_dir=self.root/"faces";face_dir.mkdir()
        save_file({"face_crop":np.full((16,16,3),127,dtype=np.uint8)},str(face_dir/"person.safetensors"))
        with patch.object(server,"FACEFORGE_MODELS",face_dir):
            response=self.client.get("/api/v1/face-library/preview?name=person.safetensors",headers=self.headers)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.headers["content-type"],"image/jpeg")
            self.assertEqual(self.client.get("/api/v1/face-library/preview?name=person.safetensors").status_code,401)
            self.assertEqual(self.client.get("/api/v1/face-library/preview?name=../person.safetensors",headers=self.headers).status_code,404)
        settings={"_referencePath":str(self.reference),"_preparedReferenceSha256":server.file_hash(self.reference)}
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('render-one','test','render','complete',0,'complete','done',?)",(json.dumps(settings),))
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        preview=self.client.get(f"/api/v1/output-artifacts/{raw['id']}/reference-preview",headers=self.headers)
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(server.hashlib.sha256(preview.content).hexdigest(),settings["_preparedReferenceSha256"])
        self.reference.write_bytes(b"changed")
        self.assertEqual(self.client.get(f"/api/v1/output-artifacts/{raw['id']}/reference-preview",headers=self.headers).status_code,409)

    def test_reference_download_rejects_a_stale_preview_hash(self):
        expected=server.file_hash(self.reference)
        response=self.client.get("/api/v1/projects/test/result/reference",headers=self.headers,params={"sha256":expected})
        self.assertEqual(response.status_code,200)
        changed=self.client.get("/api/v1/projects/test/result/reference",headers=self.headers,params={"sha256":"0"*64})
        self.assertEqual(changed.status_code,409)

    def test_unchanged_points_keep_track_and_corrections_invalidate_it(self):
        mask=self.install_mask()
        self.assertTrue(server.get_project("test")["mask_ready"])
        same=self.client.post("/api/v1/projects/test/mask-points",headers=self.headers,json=self.points)
        self.assertTrue(same.json()["project"]["mask_ready"])
        changed=self.client.post("/api/v1/projects/test/mask-points",headers=self.headers,json=[{"frame":0,"x":0.6,"y":0.5,"label":1}])
        self.assertFalse(changed.json()["project"]["mask_ready"])
        self.assertTrue(mask.is_file())

    def test_reused_mask_has_exact_trim_padding_canvas_and_palette(self):
        import subprocess
        mask=self.install_mask();output=self.root/"derived.mkv"
        server.reuse_tracked_mask(mask,output,server.media_info(self.video),2,7,9,128,96)
        info=server.media_info(output)
        self.assertEqual((info["frames"],info["width"],info["height"]),(9,128,96))
        data=subprocess.run([str(server.FFMPEG),"-v","error","-i",str(output),"-vsync","0","-f","rawvideo","-pix_fmt","rgb24","pipe:1"],capture_output=True,check=True).stdout
        frames=np.frombuffer(data,dtype=np.uint8).reshape(9,96,128,3)
        self.assertTrue(np.array_equal(frames[5],frames[6]))
        self.assertTrue(np.array_equal(frames[5],frames[8]))
        self.assertEqual(np.where(frames[0,:,:,2]==255)[1].min(),14)
        self.assertEqual(np.where(frames[5,:,:,2]==255)[1].min(),24)
        self.assertTrue(np.all((frames==0)|(frames==255)))
        self.assertEqual(int(frames[:,:12].max()),0)

    def test_tracked_mask_covers_trim_without_a_new_manual_anchor(self):
        self.install_mask()
        self.approve_prepared()
        with patch.object(server,"put_job",return_value="render") as submit:
            response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json={"referenceChoice":"original","requireTrackedMask":True,"startFrame":2,"endFrame":7})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(submit.call_args.args[2]["_maskPoints"],[])
        self.assertIn("_verifiedMaskPath",submit.call_args.args[2])

    def test_original_render_snapshots_the_explicitly_approved_file(self):
        self.install_mask()
        p,prepared_path,approval=self.approve_prepared()
        with patch.object(server,"put_job",return_value="render") as submit:
            response=self.client.post("/api/v1/projects/test/render",headers={**self.headers,"Idempotency-Key":"original-intent"},json={"referenceChoice":"original","requireTrackedMask":True})
        self.assertEqual(response.status_code,200,response.text)
        settings=submit.call_args.args[2]
        self.assertEqual(settings["_referencePath"],str(prepared_path))
        self.assertEqual(settings["_approvedReferenceSha256"],approval["imageSha256"])
        self.assertEqual(settings["_referenceApprovalSnapshot"]["artifactId"],"prepared-original")
        self.assertRegex(settings["_clientRequestHash"],r"^[0-9a-f]{64}$")

    def test_request_client_origin_survives_fastapi_worker_dispatch(self):
        self.approve_prepared("original")
        observed=[]
        def capture(*args,**kwargs):
            observed.append(server._request_client_origin.get())
            return "origin-test-job"
        with patch.object(server,"put_job",side_effect=capture):
            response=self.client.post("/api/v1/projects/test/render",headers={**self.headers,"X-Scail-Client":"hermes"},json={"referenceChoice":"original"})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(observed,["hermes"])

    def test_selected_mask_render_snapshots_mode_video_and_exact_mask_hash(self):
        mask=self.install_mask();self.approve_prepared()
        with patch.object(server,"put_job",return_value="render") as submit:
            response=self.client.post("/api/v1/projects/test/render",headers={**self.headers,"Idempotency-Key":"mask-export-intent"},json={
                "referenceChoice":"original","exportMode":"selected_mask_composite_v1","requireTrackedMask":True})
        self.assertEqual(response.status_code,200,response.text)
        settings=submit.call_args.args[2]
        self.assertEqual(settings["exportMode"],"selected_mask_composite_v1")
        self.assertEqual(settings["_verifiedMaskPath"],str(mask))
        self.assertEqual(settings["_verifiedMaskSha256"],server.file_hash(mask))
        self.assertEqual(settings["_videoSha256"],server.file_hash(Path(server.get_project("test")["video_path"])))

    def test_current_original_artifact_is_authoritative_when_legacy_route_is_empty(self):
        self.install_mask()
        _,prepared_path,approval=self.approve_prepared("original")
        # This is the state produced by approval restore in the affected
        # installed companion: the immutable artifact is approved but the old
        # guide_choice column was never populated.
        with server.db() as conn: conn.execute("UPDATE projects SET guide_choice=NULL WHERE id='test'")
        with patch.object(server,"put_job",return_value="render") as submit:
            response=self.client.post("/api/v1/projects/test/render",headers={**self.headers,"Idempotency-Key":"prepared-original-without-legacy-route"},json={"referenceChoice":"original","requireTrackedMask":True})
        self.assertEqual(response.status_code,200,response.text)
        settings=submit.call_args.args[2]
        self.assertEqual(settings["_referencePath"],str(prepared_path))
        self.assertEqual(settings["_referenceApprovalSnapshot"]["artifactId"],"prepared-original")

    def test_unapproved_route_is_rejected_before_job_creation(self):
        self.install_mask()
        self.approve_prepared("original")
        with patch.object(server,"put_job") as submit:
            response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json={"referenceChoice":"guide"})
        self.assertEqual(response.status_code,409,response.text)
        submit.assert_not_called()

    def test_qwen_render_snapshots_the_approved_guide_not_the_original(self):
        self.install_mask()
        p=server.get_project("test")
        guide=self.root/"approved-guide.png"
        guide.write_bytes(Path(p["reference_path"]).read_bytes())
        guide.with_suffix(".json").write_text(json.dumps({"job_id":"qwen-job","media_revision":p["media_revision"]}),encoding="utf-8")
        with server.db() as conn: conn.execute("UPDATE projects SET guide_path=? WHERE id='test'",(str(guide),))
        p=server.get_project("test")
        p,prepared_path,approval=self.approve_prepared("guide")
        with patch.object(server,"put_job",return_value="render") as submit:
            response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json={"referenceChoice":"guide","requireTrackedMask":True})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(submit.call_args.args[2]["_referencePath"],str(prepared_path))
        self.assertEqual(submit.call_args.args[2]["_referenceApprovalSnapshot"]["artifactId"],"prepared-guide")

    def checklist_body(self):
        self.install_mask()
        self.approve_prepared()
        p=server.get_project("test")
        import hashlib,json
        attachment={"videoRevision":server.video_revision(p),"maskSha256":p["mask_sha256"],"startFrame":0,"endFrame":8}
        attachment_sha=hashlib.sha256(json.dumps(attachment,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        return {"referenceChoice":"original","requireChecklist":True,"requireTrackedMask":True,"autoUpscale":False,
                "creationChecklist":{"mediaRevision":p["media_revision"],"maskSha256":p["mask_sha256"],"maskAttachmentSha256":attachment_sha,"referenceSha256":p["approved_reference_sha256"],"clipChoice":"full","referenceChoice":"original","faceChoice":"none","finishChoice":"none"}}

    def test_mask_attach_returns_clip_scoped_identity_and_rejects_stale_revision(self):
        self.install_mask();p=server.get_project("test")
        body={"mediaRevision":p["media_revision"],"maskSha256":p["mask_sha256"],"startFrame":2,"endFrame":7}
        response=self.client.post("/api/v1/projects/test/mask/attach",headers=self.headers,json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["frameCount"],6)
        self.assertEqual(response.json()["startFrame"],2)
        body["startFrame"]=3
        self.assertNotEqual(response.json()["attachmentSha256"],self.client.post("/api/v1/projects/test/mask/attach",headers=self.headers,json=body).json()["attachmentSha256"])
        body["mediaRevision"]="stale"
        self.assertEqual(self.client.post("/api/v1/projects/test/mask/attach",headers=self.headers,json=body).status_code,409)

    def test_checklist_requires_explicit_optional_choices(self):
        body=self.checklist_body()
        body["creationChecklist"]["finishChoice"]=""
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,422,response.text)

    def test_none_choices_pass_server_validation(self):
        body=self.checklist_body()
        with patch.object(server,"put_job",return_value="render") as enqueue:
            response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,200,response.text)
        settings=enqueue.call_args.args[2]
        self.assertFalse(settings["autoUpscale"])
        self.assertEqual(settings["creationChecklist"]["finishChoice"],"none")
        self.assertEqual(settings["creationChecklist"]["faceChoice"],"none")

    def test_auto_faceforge_choice_is_snapshotted_with_render(self):
        body=self.checklist_body();body["faceModel"]="A_J.safetensors";body["autoUpscale"]=True
        body["creationChecklist"]["faceChoice"]="auto";body["creationChecklist"]["finishChoice"]="upscale"
        with patch.object(server,"put_job",return_value="render") as enqueue:
            response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,200,response.text)
        settings=enqueue.call_args.args[2]
        self.assertEqual(settings["faceModel"],"A_J.safetensors")
        self.assertEqual(settings["creationChecklist"]["faceChoice"],"auto")

    def test_faceforge_can_be_chosen_without_upscaling(self):
        body=self.checklist_body();body["sourceFace"]=True;body["autoUpscale"]=False
        body["creationChecklist"]["faceChoice"]="auto";body["creationChecklist"]["finishChoice"]="none"
        with patch.object(server,"put_job",return_value="render") as enqueue:
            response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(enqueue.call_args.args[2]["sourceFace"])
        self.assertFalse(enqueue.call_args.args[2]["autoUpscale"])

    def test_face_scan_and_finish_are_bound_to_the_selected_raw_artifact(self):
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        response_body={"ok":True,"people":[{"slotId":0,"frameNumber":4,"confidence":0.93,"cropBase64":"AA==","embedding":[1.0]*512}]}
        class Reply:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self): return json.dumps(response_body).encode()
        with patch("urllib.request.urlopen",return_value=Reply()):
            scan=server._perform_face_targets("test",raw["id"],raw["sha256"],server.TOKEN)
        self.assertEqual(scan["rawArtifactId"],raw["id"])
        self.assertEqual(scan["people"][0]["timestampSeconds"],4/24)
        self.assertNotIn("embedding",scan["people"][0])
        self.assertTrue(scan["people"][0]["candidateId"])
        restored=self.client.get(f"/api/v1/projects/test/face-scans/{scan['scanId']}",headers=self.headers)
        self.assertEqual(restored.status_code,200,restored.text)
        self.assertEqual(restored.json()["people"][0]["slotId"],0)
        with patch.object(server,"put_job",return_value="finish-one") as enqueue:
            finish=self.client.post(f"/api/v1/projects/test/finish?rawArtifactId={raw['id']}&rawSha256={raw['sha256']}&scanId={scan['scanId']}&targetSlot=0&faceModel=A_J.safetensors",headers=self.headers)
        self.assertEqual(finish.status_code,200,finish.text)
        settings=enqueue.call_args.args[2]
        self.assertEqual(settings["_sourceArtifactId"],raw["id"])
        self.assertEqual(settings["_sourceSha256"],raw["sha256"])
        self.assertEqual(settings["targetSlot"],0)

    def test_face_finish_rejects_scan_from_another_render(self):
        raw_one=server.register_output_artifact("test","render-one","raw",self.video)
        raw_two=server.register_output_artifact("test","render-two","raw",self.video)
        with server.db() as conn:
            conn.execute("INSERT INTO face_scans(id,project_id,raw_artifact_id,raw_sha256,people_json,created) VALUES('scan-one','test',?,?,?,1)",(raw_one["id"],raw_one["sha256"],json.dumps([{"slotId":0}])))
        response=self.client.post(f"/api/v1/projects/test/finish?rawArtifactId={raw_two['id']}&rawSha256={raw_two['sha256']}&scanId=scan-one&targetSlot=0&faceModel=A_J.safetensors",headers=self.headers)
        self.assertEqual(response.status_code,409,response.text)

    def test_face_finish_rejects_changed_descriptor_or_candidate(self):
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        descriptor=self.install_face_scan(raw)
        route=f"/api/v1/projects/test/finish?rawArtifactId={raw['id']}&rawSha256={raw['sha256']}&scanId=scan-one&targetSlot=0&sourceFace=true"
        mismatch=self.client.post(route+"&candidateId=wrong",headers=self.headers)
        self.assertEqual(mismatch.status_code,409,mismatch.text)
        descriptor.write_text("{}",encoding="utf-8")
        changed=self.client.post(route+"&candidateId=candidate-one",headers=self.headers)
        self.assertEqual(changed.status_code,409,changed.text)

    def test_face_only_and_upscale_from_face_are_independent(self):
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        face_video=self.root/"face.mp4";face_video.write_bytes(self.video.read_bytes())
        face=server.register_output_artifact("test","face-one","face",face_video,raw["id"])
        self.install_face_scan(raw)
        base=f"/api/v1/projects/test/finish?rawArtifactId={raw['id']}&rawSha256={raw['sha256']}"
        with patch.object(server,"put_job",return_value="face-job") as enqueue:
            response=self.client.post(base+"&scanId=scan-one&targetSlot=0&sourceFace=true&upscale=false",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(enqueue.call_args.args[2]["_upscale"])
        with patch.object(server,"put_job",return_value="upscale-job") as enqueue:
            response=self.client.post(base+f"&inputArtifactId={face['id']}&upscale=true",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        settings=enqueue.call_args.args[2]
        self.assertEqual(settings["_sourcePath"],str(face_video))
        self.assertEqual(settings["_rawPath"],str(self.video))
        self.assertEqual(settings["_sourceArtifactId"],raw["id"])
        self.assertTrue(settings["_upscale"])

    def test_face_only_worker_saves_face_without_launching_upscale(self):
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        descriptor=self.install_face_scan(raw)
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('face-job','test','finish','running',0,'starting','test','{}')")
        class Reply:
            def __init__(self,payload): self.payload=payload
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self): return json.dumps(self.payload).encode()
        def fake_urlopen(request,timeout):
            return Reply({"jobId":"bridge-job"} if not isinstance(request,str) else {"state":"done","resultPath":str(self.video)})
        args={"_sourcePath":str(self.video),"_sourceSha256":raw["sha256"],"_sourceArtifactId":raw["id"],"_rawPath":str(self.video),"_faceReferencePath":str(self.reference),"_upscale":False,"_candidateId":"candidate-one","_scanDescriptorPath":str(descriptor),"_scanDescriptorSha256":server.file_hash(descriptor)}
        with patch.object(server,"black_video_fraction",return_value=0),patch.object(server,"media_info",return_value={"frames":9,"width":64,"height":36,"fps":24.0,"has_audio":False,"duration":9/24}),patch("urllib.request.urlopen",side_effect=fake_urlopen),patch.object(server.subprocess,"Popen") as upscale:
            server.run_face_and_upscale("face-job","test",None,True,0,args)
        upscale.assert_not_called()
        saved=server.resolve_latest_output_artifact("test","face","face-job")
        self.assertEqual(saved["source_artifact_id"],raw["id"])

    def test_faceforge_output_is_validated_before_it_becomes_a_result(self):
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        descriptor=self.install_face_scan(raw)
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('invalid-face-job','test','finish','running',0,'starting','test','{}')")
        class Reply:
            def __init__(self,payload): self.payload=payload
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self): return json.dumps(self.payload).encode()
        def fake_urlopen(request,timeout):
            return Reply({"jobId":"bridge-job"} if not isinstance(request,str) else {"state":"done","resultPath":str(self.video)})
        source_info={"frames":10,"width":832,"height":468,"fps":24.0,"has_audio":False,"duration":10/24}
        bad_face_info={**source_info,"frames":9,"duration":9/24}
        args={"_sourcePath":str(self.video),"_sourceSha256":raw["sha256"],"_sourceArtifactId":raw["id"],"_rawPath":str(self.video),"_faceReferencePath":str(self.reference),"_upscale":False,"_candidateId":"candidate-one","_scanDescriptorPath":str(descriptor),"_scanDescriptorSha256":server.file_hash(descriptor)}
        with patch.object(server,"black_video_fraction",return_value=0),patch.object(server,"media_info",side_effect=[source_info,bad_face_info]),patch("urllib.request.urlopen",side_effect=fake_urlopen):
            with self.assertRaisesRegex(RuntimeError,"failed validation"):
                server.run_face_and_upscale("invalid-face-job","test",None,True,0,args)
        with self.assertRaises(HTTPException): server.resolve_latest_output_artifact("test","face","invalid-face-job")

    def test_reused_output_path_marks_replaced_historical_artifact_unavailable(self):
        shared=self.root/"same-name.mp4"
        shared.write_bytes(b"old-render-bytes")
        old=server.register_output_artifact("test","old-job","raw",shared)
        shared.write_bytes(b"new-render-bytes")
        server.register_output_artifact("test","new-job","raw",shared)
        rows=server.project_output_artifacts("test")
        old_row=next(item for item in rows if item["id"]==old["id"])
        new_row=next(item for item in rows if item["job_id"]=="new-job")
        self.assertFalse(old_row["integrityOk"])
        self.assertIn("replaced",old_row["integrityMessage"])
        self.assertTrue(new_row["integrityOk"])
        with self.assertRaises(HTTPException) as rejected:
            server.resolve_output_artifact(old["id"])
        self.assertEqual(rejected.exception.status_code,409)
        self.assertEqual(server.resolve_output_artifact(new_row["id"])["sha256"],new_row["sha256"])
        server._artifact_hash_cache.clear()
        with patch.object(server,"file_hash",wraps=server.file_hash) as hash_file:
            server.project_output_artifacts("test")
            server.project_output_artifacts("test")
        self.assertEqual(hash_file.call_count,1)

    def test_failed_upscale_retry_uses_completed_face_without_repeating_swap(self):
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        face_video=self.root/"face.mp4";face_video.write_bytes(self.video.read_bytes())
        face=server.register_output_artifact("test","failed-finish","face",face_video,raw["id"])
        settings={"sourceFace":True,"faceModel":None,"targetSlot":0,"_sourceArtifactId":raw["id"],"_sourcePath":str(self.video),"_sourceSha256":raw["sha256"],"_rawPath":str(self.video),"_upscale":True}
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('failed-finish','test','finish','failed',0,'upscaling','failed',?)",(json.dumps(settings),))
        with patch.object(server,"put_job",return_value="retry-upscale") as enqueue:
            response=self.client.post("/api/v1/jobs/failed-finish/retry",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        retry_settings=enqueue.call_args.args[2]
        self.assertFalse(retry_settings["sourceFace"])
        self.assertIsNone(retry_settings["faceModel"])
        self.assertEqual(retry_settings["_inputArtifactId"],face["id"])
        self.assertEqual(retry_settings["_sourcePath"],str(face_video))
        self.assertTrue(retry_settings["_upscale"])

    def test_stale_track_retry_is_blocked_with_step_three_recovery(self):
        settings={"_mediaRevision":server.derived_dir("test").name,"_maskPointsSnapshot":self.points,
                  "startFrame":0,"endFrame":8}
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('stale-track','test','track','failed',1,'failed','failed',?)",(json.dumps(settings),))
            current=[*self.points,{"frame":4,"x":0.7,"y":0.5,"label":0}]
            conn.execute("UPDATE projects SET mask_points=? WHERE id='test'",(json.dumps(current),))

        listed=self.client.get("/api/v1/jobs",headers=self.headers)
        self.assertEqual(listed.status_code,200,listed.text)
        job=next(item for item in listed.json() if item["id"]=="stale-track")
        self.assertFalse(job["retryAllowed"])
        self.assertIn("Step 3",job["retryBlockedReason"])
        self.assertIn("Include/Exclude",job["retryBlockedReason"])

        retry=self.client.post("/api/v1/jobs/stale-track/retry",headers=self.headers)
        self.assertEqual(retry.status_code,409,retry.text)
        self.assertIn("Step 3",retry.json()["error"]["message"])
        with server.db() as conn:
            attempts=conn.execute("SELECT COUNT(*) FROM jobs WHERE project_id='test' AND kind='track'").fetchone()[0]
        self.assertEqual(attempts,1)

    def test_result_manifest_identifies_upscale_input_face_artifact(self):
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('finish-one','test','finish','complete',0,'complete','done',?)",(json.dumps({"sourceFace":True,"_inputArtifactId":raw["id"]}),))
        face=server.register_output_artifact("test","finish-one","face",self.video,raw["id"])
        upscaled=server.register_output_artifact("test","finish-one","upscaled",self.video,raw["id"])
        items={item["id"]:item for item in server.project_output_artifacts("test")}
        self.assertEqual(items[upscaled["id"]]["inputArtifactId"],face["id"])

    def test_repeated_face_finish_returns_existing_active_job_but_allows_new_attempt_after_failure(self):
        raw=server.register_output_artifact("test","render-one","raw",self.video)
        self.install_face_scan(raw)
        route=f"/api/v1/projects/test/finish?rawArtifactId={raw['id']}&rawSha256={raw['sha256']}&scanId=scan-one&targetSlot=0&faceModel=A_J.safetensors"
        class FakeLoop:
            def is_running(self): return True
            def call_soon_threadsafe(self,*args): pass
        with patch.object(server,"_queue_loop",FakeLoop()):
            first=self.client.post(route,headers={**self.headers,"Idempotency-Key":"attempt-one"})
            self.assertEqual(first.status_code,200,first.text)
            second=self.client.post(route,headers={**self.headers,"Idempotency-Key":"attempt-two"})
            self.assertEqual(second.status_code,200,second.text)
            self.assertEqual(second.json()["jobId"],first.json()["jobId"])
            changed=self.client.post(route+"&upscale=false",headers={**self.headers,"Idempotency-Key":"attempt-one"})
            self.assertEqual(changed.status_code,409,changed.text)
            conflict=self.client.post(route.replace("faceModel=A_J.safetensors","sourceFace=true"),headers={**self.headers,"Idempotency-Key":"different-face"})
            self.assertEqual(conflict.status_code,409,conflict.text)
            self.assertIn("already queued",conflict.text)
            with server.db() as conn:
                conn.execute("UPDATE jobs SET status='failed' WHERE id=?",(first.json()["jobId"],))
            retry=self.client.post(route,headers={**self.headers,"Idempotency-Key":"attempt-three"})
        self.assertEqual(retry.status_code,200,retry.text)
        self.assertNotEqual(retry.json()["jobId"],first.json()["jobId"])

    def test_render_rejects_mask_attached_to_different_trim(self):
        body=self.checklist_body();body["creationChecklist"]["maskAttachmentSha256"]="wrong-clip"
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn("Send the reviewed mask",response.text)

    def test_result_preview_manifest_contains_start_middle_end_timestamps(self):
        self.install_mask()
        with server.db() as conn: conn.execute("UPDATE projects SET raw_path=? WHERE id='test'",(str(self.video),))
        response=self.client.get("/api/v1/projects/test/result-previews/raw",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        frames=response.json()["frames"]
        self.assertEqual(len(frames),3)
        self.assertEqual(frames[0]["timestampSeconds"],0)
        self.assertEqual([frame["index"] for frame in frames],[0,4,8])
        self.assertEqual(frames[-1]["index"],8)
        image=self.client.get(frames[2]["url"],headers=self.headers)
        self.assertEqual(image.status_code,200)
        self.assertEqual(image.headers["content-type"],"image/jpeg")

    def test_missing_checklist_cannot_bypass_review(self):
        self.install_mask()
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json={"referenceChoice":"original","requireChecklist":True})
        self.assertEqual(response.status_code,409,response.text)

    def test_changed_mask_rejects_old_approval(self):
        body=self.checklist_body();body["creationChecklist"]["maskSha256"]="old-mask"
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,409,response.text)
        self.assertIn("mask changed",response.text)

    def test_changed_media_rejects_old_approval(self):
        body=self.checklist_body();body["creationChecklist"]["mediaRevision"]="old-media"
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,409,response.text)

    def test_changed_reference_rejects_old_approval(self):
        body=self.checklist_body();body["creationChecklist"]["referenceSha256"]="old-reference"
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,409,response.text)

    def test_upscale_cannot_run_when_none_was_chosen(self):
        body=self.checklist_body();body["autoUpscale"]=True
        response=self.client.post("/api/v1/projects/test/render",headers=self.headers,json=body)
        self.assertEqual(response.status_code,409,response.text)

    def test_successful_render_enqueues_finishing_on_pc(self):
        raw_artifact=server.register_output_artifact("test","render","raw",self.video)
        with server.db() as conn:
            conn.execute("UPDATE projects SET raw_path=? WHERE id='test'",(str(self.video),))
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('render','test','render','queued',0,'queued','test',?)",(json.dumps({"autoUpscale":True}),))
        with patch.object(server,"run_wan"),patch.object(server,"put_job",return_value="finish") as enqueue:
            asyncio.run(server.execute_job("render"))
        self.assertEqual(enqueue.call_count,1)
        self.assertEqual(enqueue.call_args.args[:2],("test","finish"))
        self.assertEqual(enqueue.call_args.args[2]["_renderJobId"],"render")
        self.assertEqual(enqueue.call_args.args[2]["_sourceArtifactId"],raw_artifact["id"])
        with server.db() as conn:status=conn.execute("SELECT status FROM jobs WHERE id='render'").fetchone()[0]
        self.assertEqual(status,"complete")

    def test_completed_orchestrated_render_queues_face_scan_without_android(self):
        raw=server.register_output_artifact("test","render","raw",self.video)
        settings={"sourceFace":True,"autoUpscale":False,"orchestratedFinishing":True}
        with server.db() as conn:
            conn.execute("UPDATE projects SET raw_path=? WHERE id='test'",(str(self.video),))
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('render','test','render','queued',0,'queued','test',?)",(json.dumps(settings),))
        with patch.object(server,"run_wan"),patch.object(server,"put_job",return_value="scan") as enqueue:
            asyncio.run(server.execute_job("render"))
        self.assertEqual(enqueue.call_args.args[:2],("test","face_scan"))
        self.assertEqual(enqueue.call_args.args[2]["_sourceArtifactId"],raw["id"])
        self.assertEqual(enqueue.call_args.args[3],"auto-face-scan-render")

    def test_face_scan_job_records_its_result_for_recovery(self):
        raw=server.register_output_artifact("test","render","raw",self.video)
        settings={"_sourceArtifactId":raw["id"],"_sourceSha256":raw["sha256"]}
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('scan','test','face_scan','queued',0,'queued','test',?)",(json.dumps(settings),))
        with patch.object(server,"_perform_face_targets",return_value={"scanId":"scan-result","people":[{"slotId":0}]}) as detect:
            asyncio.run(server.execute_job("scan"))
        detect.assert_called_once()
        with server.db() as conn: row=conn.execute("SELECT status,settings FROM jobs WHERE id='scan'").fetchone()
        self.assertEqual(row["status"],"complete")
        self.assertEqual(json.loads(row["settings"])["_faceScanId"],"scan-result")

    def test_interrupted_face_scan_recovers_finished_bridge_result_without_resubmission(self):
        raw=server.register_output_artifact("test","render","raw",self.video)
        settings={"_sourceArtifactId":raw["id"],"_sourceSha256":raw["sha256"]}
        bridge_id="20261029_010101_abcdef12";private=self.root/"private-scans";private.mkdir()
        (private/(bridge_id+".json")).write_text(json.dumps({"ok":True,"people":[{"slotId":0,"frameNumber":0,"confidence":.95,"cropBase64":"AA==","embedding":[1.0]*512}],"unambiguousTargetSlot":0}),encoding="utf-8")
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('scan','test','face_scan','interrupted',0,'interrupted','test',?)",(json.dumps(settings),))
        class Reply:
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self): return json.dumps({"state":"done"}).encode()
        with patch.object(server,"FACEFORGE_PRIVATE_SCANS",private),patch.object(server,"lookup_bridge_face_scan",return_value={"ok":True,"jobId":bridge_id,"state":"done"}),patch("urllib.request.urlopen",return_value=Reply()):
            self.assertEqual(server.reconcile_interrupted_job("scan"),"complete")
        with server.db() as conn:
            row=conn.execute("SELECT status,settings FROM jobs WHERE id='scan'").fetchone()
            scan=conn.execute("SELECT * FROM face_scans WHERE job_id='scan'").fetchone()
        self.assertEqual(row["status"],"complete");self.assertEqual(json.loads(row["settings"])["_faceScanId"],scan["id"])
        self.assertFalse((private/(bridge_id+".json")).exists())

    def test_manual_face_detection_returns_queued_job_without_running_inference(self):
        raw=server.register_output_artifact("test","render","raw",self.video)
        with patch.object(server,"put_job",return_value="scan-job") as enqueue,patch.object(server,"_perform_face_targets") as detect:
            response=self.client.post(f"/api/v1/projects/test/face-target-jobs?rawArtifactId={raw['id']}&rawSha256={raw['sha256']}",headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["jobId"],"scan-job")
        self.assertEqual(enqueue.call_args.args[1],"face_scan")
        detect.assert_not_called()

    def test_only_unambiguous_saved_scan_queues_automatic_faceforge(self):
        raw=server.register_output_artifact("test","render","raw",self.video)
        descriptor=self.install_face_scan(raw)
        data=json.loads(descriptor.read_text(encoding="utf-8"));data.update(unambiguousCandidateId="candidate-one",unambiguousTargetSlot=0)
        descriptor.write_text(json.dumps(data),encoding="utf-8")
        with server.db() as conn:
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('render','test','render','complete',0,'complete','done',?)",(json.dumps({"sourceFace":True,"autoUpscale":False,"orchestratedFinishing":True}),))
            conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,stage,message,settings) VALUES('scan-job','test','face_scan','complete',0,'complete','done',?)",(json.dumps({"_renderJobId":"render","_faceScanId":"scan-one"}),))
            conn.execute("UPDATE face_scans SET job_id='scan-job',descriptor_sha256=? WHERE id='scan-one'",(server.file_hash(descriptor),))
        with patch.object(server,"put_job",return_value="face-job") as enqueue:
            self.assertEqual(server.queue_unambiguous_face_finish("scan-job"),"face-job")
        settings=enqueue.call_args.args[2]
        self.assertEqual(settings["_candidateId"],"candidate-one")
        self.assertFalse(settings["_upscale"])
        self.assertEqual(enqueue.call_args.args[3],"auto-face-finish-scan-job")
        data["unambiguousCandidateId"]="";descriptor.write_text(json.dumps(data),encoding="utf-8")
        with server.db() as conn: conn.execute("UPDATE face_scans SET descriptor_sha256=? WHERE id='scan-one'",(server.file_hash(descriptor),))
        with patch.object(server,"put_job") as enqueue:
            self.assertIsNone(server.queue_unambiguous_face_finish("scan-job"))
        enqueue.assert_not_called()

if __name__=="__main__":unittest.main()
