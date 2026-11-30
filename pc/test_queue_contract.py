import asyncio
import inspect
import json
import threading
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from fastapi import HTTPException
import pc.server as server

from pc.server import RenderRequest, SamplingStepTracker, execute_job, format_duration, friendly_job_error, job_task_details, prevent_system_sleep, resolve_scail_sampling, retry_allowed, run_qwen, run_tracking, run_wan, sampling_progress, scail2_legal_model_frames, select_complete_video_candidate, spec_path_for, wan_generation_stage


class QueueDispatchContractTests(unittest.TestCase):
    def test_qwen_rotation_roundtrip_preserves_pixels_and_validates_request(self):
        from PIL import Image
        from pydantic import ValidationError
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/"source.png"
            rotated=Path(temp)/"rotated.png"
            restored=Path(temp)/"restored.png"
            image=Image.new("RGB",(5,3))
            image.putpixel((0,0),(255,0,0))
            image.putpixel((4,2),(0,255,0))
            image.save(source)
            for angle in (90,180,270):
                server.rotate_qwen_image(source,rotated,angle)
                server.rotate_qwen_image(rotated,restored,(-angle)%360)
                with Image.open(restored) as result:
                    self.assertEqual(result.size,image.size)
                    self.assertEqual(result.tobytes(),image.tobytes())
            self.assertEqual(server.PrepareRequest(rotationDegrees=90).rotationDegrees,90)
            with self.assertRaises(ValidationError): server.PrepareRequest(rotationDegrees=45)

    def test_transparent_qwen_reference_is_cropped_and_composited_without_hidden_rgb(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/"source.png"
            output=Path(temp)/"prepared.png"
            image=Image.new("RGBA",(40,40),(255,0,0,0))
            for y in range(10,30):
                for x in range(14,26): image.putpixel((x,y),(20,80,140,255))
            image.save(source)
            prepared=server.prepare_qwen_identity_reference(source,output)
            self.assertEqual(prepared,output)
            with Image.open(output) as result:
                self.assertEqual(result.mode,"RGB")
                self.assertGreater(result.width,12)
                self.assertTrue(all(r>200 and g>200 and b>200 for r,g,b in [result.getpixel((0,0))]))
                self.assertFalse(any(r>200 and g<50 and b<50 for r,g,b in result.getdata()))

    def test_qwen_default_prompt_uses_explicit_ordered_image_roles(self):
        source=(Path(server.WANGP)/"reference_studio"/"bridge.py").read_text(encoding="utf-8")
        self.assertIn("<image1> is the source-scene canvas",source)
        self.assertIn("<image2> supplies the replacement character\\'s complete appearance",source)
        self.assertIn("<image3> is the pose guide",source)
        self.assertIn("Do not paste a static cutout",source)
        self.assertIn("leave the source person unchanged",source)
        self.assertIn("Realistic, photoreal.",source)

    def test_custom_qwen_cues_append_to_replacement_instructions_and_keep_input_roles(self):
        import importlib.util
        bridge_path=Path(server.WANGP)/"reference_studio"/"bridge.py"
        spec=importlib.util.spec_from_file_location("scailstudio_qwen_bridge_test",bridge_path)
        bridge=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        cues="adult woman with curly dark hair, black shirt and blue jeans"
        prompt=bridge.scail_reference_prompt(cues)
        self.assertIn("Replace the visible person in <image1>",prompt)
        self.assertIn("<image2> supplies the replacement character",prompt)
        self.assertIn("Do not paste a static cutout",prompt)
        self.assertIn("Appearance details supplied by the user: "+cues,prompt)
        self.assertIn("Realistic, photoreal.",prompt)

    def test_qwen_regeneration_ignores_stale_saved_prompt_but_accepts_explicit_prompt(self):
        request=server.PrepareRequest(frame=0,seed=42018)
        saved="Replace the woman in <image1> with the man in <image2>."
        settings=server.effective_qwen_settings(request,{"settings":{"qwenPrompt":saved}})
        self.assertIsNone(settings["prompt"])
        self.assertEqual(settings["frame"],0)
        self.assertEqual(settings["seed"],42018)
        explicit=server.effective_qwen_settings(server.PrepareRequest(prompt="New prompt"),{"settings":{"qwenPrompt":saved}})
        self.assertEqual(explicit["prompt"],"New prompt")

    def test_recommended_fast_defaults_do_not_enable_unverified_acceleration(self):
        request = RenderRequest(referenceChoice="original")
        self.assertEqual((request.steps, request.cfg, request.shift), (None, None, None))
        self.assertEqual((request.cache, request.lora), ("off", "none"))
        resolved = resolve_scail_sampling({"preset": "fast_480p"}, [])
        self.assertEqual((resolved["steps"], resolved["cfg"], resolved["shift"]), (8, 1.0, 1.0))
        self.assertEqual((resolved["lora_name"], resolved["cache"], resolved["cache_multiplier"]), ("", "", 0.0))

    def test_wan_cli_payload_drops_companion_only_snapshot_fields(self):
        source={"model_type":"scail2_14B","image_refs":["approved.png"],"video_guide":"control.mp4",
                "_referencePath":"approved.png","_verifiedMaskPath":"editor-mask.mkv","_sourceMediaRevision":"r1",
                "_approvedReferenceSha256":"hash","referenceFit":"preserve","_clientRequestHash":"intent",
                "custom_settings":{"scail2_reference_fit":"preserve"}}
        payload=server.wan_cli_payload(source)
        self.assertEqual(payload["image_refs"],["approved.png"])
        self.assertEqual(payload["custom_settings"],{"scail2_reference_fit":"preserve"})
        self.assertFalse(any(key.startswith("_") for key in payload))
        self.assertNotIn("referenceFit",payload)

    def test_reference_editor_points_stay_normalized_for_sam3_relative_coordinates(self):
        import torch
        points=[{"x":0.23,"y":0.71,"label":1},{"x":0.82,"y":0.18,"label":0}]
        coords,labels=server.sam3_reference_point_payload(points,torch)
        self.assertEqual(coords.dtype,torch.float32)
        self.assertEqual(labels.dtype,torch.int32)
        self.assertEqual(coords.shape,(2,2))
        self.assertAlmostEqual(coords[0,0].item(),0.23,places=6)
        self.assertAlmostEqual(coords[0,1].item(),0.71,places=6)
        self.assertAlmostEqual(coords[1,0].item(),0.82,places=6)
        self.assertAlmostEqual(coords[1,1].item(),0.18,places=6)
        self.assertEqual(labels.tolist(),[1,0])

    def test_isolated_worker_environment_carries_the_approved_reference_pair_identity(self):
        import os,sys
        from types import SimpleNamespace
        class StopBeforeWorker(Exception): pass
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); attempt=root/"job"
            reference=root/"reference.png"; reference.write_bytes(b"image")
            ref_mask=root/"reference-mask.png"; ref_mask.write_bytes(b"mask")
            driving_mask=root/"driving-mask.mkv"; driving_mask.write_bytes(b"drive")
            editor_mask=root/"editor-mask.mkv"; editor_mask.write_bytes(b"editor")
            control=root/"control.mp4"; control.write_bytes(b"control")
            source=root/"source.mp4"; source.write_bytes(b"source")
            settings={"model_type":"scail2_14B","image_refs":[str(reference),str(ref_mask)],
                "video_guide":str(control),"video_mask":str(driving_mask),"prompt":"approved scene",
                "_referencePath":str(reference),"_referenceMaskPath":str(ref_mask),
                "_preparedReferenceId":"prepared-abc","_preparedReferenceMaskSha256":server.file_hash(ref_mask),
                "_verifiedMaskPath":str(editor_mask),"_preparedReferenceSha256":server.file_hash(reference),
                "_sourceMediaRevision":"media-r2","referenceChoice":"original","referenceFit":"preserve",
                "num_inference_steps":8,
                "custom_settings":{"scail2_studio_prepared_reference_pair":True,
                    "scail2_studio_reference_transform":{"mode":"preserve","targetWidth":832,"targetHeight":480}}}
            captured={}
            def stop(command,**kwargs):
                captured.update(kwargs)
                raise StopBeforeWorker()
            with patch.object(server,"LOGS",root), patch.dict(sys.modules,{"local_setup":SimpleNamespace(environment=lambda:dict(os.environ))}), patch("pc.server.subprocess.Popen",side_effect=stop):
                with self.assertRaises(StopBeforeWorker): server.run_scail_isolated("job",settings)
            env=captured["env"]
            self.assertEqual(env["SCAIL_STUDIO_REFERENCE_MASK"],str(ref_mask))
            self.assertEqual(env["SCAIL_STUDIO_REFERENCE_MASK_SHA256"],server.file_hash(ref_mask))
            self.assertEqual(env["SCAIL_STUDIO_REFERENCE_ARTIFACT_ID"],"prepared-abc")
            self.assertEqual(env["SCAIL_STUDIO_PREPARED_REFERENCE_PAIR"],"1")
            self.assertEqual(json.loads(env["SCAIL_STUDIO_REFERENCE_TRANSFORM"]),
                {"mode":"preserve","targetWidth":832,"targetHeight":480})

    def test_thread_workers_are_synchronous_callables(self):
        # execute_job dispatches these via asyncio.to_thread; async functions
        # would return dormant coroutine objects and falsely complete stages.
        for worker in (run_qwen, run_tracking, run_wan):
            self.assertFalse(inspect.iscoroutinefunction(worker), worker.__name__)

    def test_dispatcher_remains_async(self):
        self.assertTrue(inspect.iscoroutinefunction(execute_job))

    def test_mask_tracking_heartbeat_does_not_inflate_progress(self):
        with patch("pc.server.event") as emit:
            reporter=server.ProgressHeartbeat("mask-job",interval=0.01)
            reporter.update("loading-model",0.11,"Loading SAM3")
            reporter.start()
            time.sleep(0.04)
            reporter.close()
        heartbeats=[call.args for call in emit.call_args_list if "Still working" in call.args[3]]
        self.assertTrue(heartbeats)
        self.assertTrue(all(call[1]=="loading-model" and call[2]==0.11 for call in heartbeats))

    def test_window_step_progress_does_not_use_nested_gradio_percentage(self):
        message = "Sliding Window 1/2 · 25%|██▌| 2/8 [00:40<02:00, 900s/it]"
        self.assertAlmostEqual(sampling_progress(message, 36), 0.8575)

    def test_progress_reaches_sampling_end_after_final_window_step(self):
        message = "Sliding Window 2/2 · 100%|████| 8/8 [00:10<00:00, 1s/it]"
        self.assertAlmostEqual(sampling_progress(message, 100), 0.98)

    def test_nested_stage_percentage_does_not_fake_sampling_progress(self):
        self.assertAlmostEqual(sampling_progress("Sliding Window 1/2 - Denoising | 12m 00s", 20), .84)

    def test_missing_step_counter_uses_elapsed_eta_as_an_estimate(self):
        self.assertAlmostEqual(sampling_progress("inference · Denoising | 2m 06s / 10m 08s", 0), .84 + .14 * (126 / 608))

    def test_sampling_tracker_reports_exact_step_and_measured_remaining_eta(self):
        tracker = SamplingStepTracker()
        gen = {"progress_args": [(1, 8), "Denoising", 8], "window_no": 1, "total_windows": 2}
        self.assertIn("Window 1/2 · Step 1/8", tracker.update(gen, "Denoising", now=10.0))
        gen["progress_args"] = [(2, 8), "Denoising", 8]
        detail = tracker.update(gen, "Denoising", now=22.0)
        self.assertIn("avg 12s/step", detail)
        self.assertIn("~2m 48s remaining", detail)
        self.assertIn("Window 1/2 · Step 2/8", detail)

    def test_sampling_tracker_does_not_count_duplicate_progress_as_a_step(self):
        tracker = SamplingStepTracker()
        gen = {"progress_args": [(1, 8), "Denoising", 8], "window_no": 1, "total_windows": 1}
        tracker.update(gen, "Denoising", now=10.0)
        tracker.update(gen, "Denoising", now=20.0)
        gen["progress_args"] = [(2, 8), "Denoising", 8]
        detail = tracker.update(gen, "Denoising", now=22.0)
        self.assertIn("avg 12s/step", detail)
        self.assertIn("~1m 12s remaining", detail)

    def test_scaill_temporal_input_rounds_up_and_keeps_legal_lengths(self):
        self.assertEqual(scail2_legal_model_frames(63), 65)
        self.assertEqual(scail2_legal_model_frames(81), 81)
        self.assertEqual(scail2_legal_model_frames(64), 65)

    def test_wan_generation_stage_exposes_current_operation(self):
        self.assertEqual(wan_generation_stage("encoding_text", "Encoding Image Features", {}), "encoding_image_features")
        self.assertEqual(wan_generation_stage("inference", "Denoising | 2/8 [00:12]", {"progress_args":[(2,8)]}), "sampling")
        self.assertEqual(wan_generation_stage("inference", "VAE Decoding", {}), "decoding")

    def test_job_details_identify_model_settings_and_actual_input_names(self):
        details, inputs=job_task_details("render", {"steps":8,"resolution":"832x480","lora":"rank128","cache":"tea_15","seed":42,"startFrame":0,"endFrame":62},
            {"name":"Dance test","reference_path":r"G:\\data\\woman.jpg","video_path":r"G:\\data\\dance.mp4","frames":81})
        self.assertIn("SCAIL-2 14B INT8", details)
        self.assertIn("8 steps", details)
        self.assertIn("63 source frames", details)
        self.assertIn("woman.jpg", inputs)
        self.assertIn("dance.mp4", inputs)
        _, short_inputs=job_task_details("render", {"steps":8,"startFrame":0,"endFrame":8},
            {"name":"Short QA","reference_path":"photo.jpg","video_path":"clip.mp4","frames":9,"fps":24})
        self.assertIn("9 frames / 0.38 s", short_inputs)

    def test_mask_job_details_show_real_frame_workload(self):
        details,_=job_task_details("track",{}, {"frames":113,"width":832,"height":480,"mask_points":[{},{}]})
        self.assertIn("113 frames selected of 113 total",details)
        self.assertIn("832×480",details)
        self.assertIn("2 correction points",details)

    def test_track_endpoint_snapshots_the_selected_trim_for_sam3(self):
        from starlette.requests import Request
        project={"video_path":r"G:\source.mp4","frames":2000,"mask_points":[
            {"frame":920,"x":.5,"y":.4,"label":1}],"video_revision":"revision"}
        scope={"type":"http","headers":[(b"idempotency-key",b"trim-test"),(b"x-scail-video-revision",b"revision")],"method":"POST","path":"/track-mask"}
        request=Request(scope)
        with (
            patch.object(server,"authenticate"),
            patch.object(server,"get_project",return_value=project),
            patch.object(server,"file_hash",return_value="video-hash"),
            patch.object(server,"derived_dir",return_value=Path(r"G:\derived")),
            patch.object(server,"mask_preview_correction_issue",return_value=None),
            patch.object(server,"current_mask_preview_review",return_value={"reviewState":"ready"}),
            patch.object(server,"put_job",return_value="job-1") as submit,
        ):
            result=server.track_mask("project",request,server.TrackMaskRequest(startFrame=900,endFrame=1049),"token","revision")
        settings=submit.call_args.args[2]
        self.assertEqual((settings["startFrame"],settings["endFrame"],settings["_trackFrameCount"]),(900,1049,150))
        self.assertIn("f900-1049.mp4",settings["_trackControlPath"])
        self.assertEqual(result,{"jobId":"job-1","startFrame":900,"endFrame":1049,"frameCount":150,"sourceFrames":2000})

    def test_deliberate_retries_are_allowed_after_failures(self):
        self.assertTrue(retry_allowed("failed", 1))
        self.assertTrue(retry_allowed("failed", 2))
        self.assertTrue(retry_allowed("canceled", 8))
        self.assertTrue(retry_allowed("canceled", 1))
        self.assertFalse(retry_allowed("complete", 0))

    def test_black_matching_candidate_is_not_selected(self):
        candidates=[{"path":"black.mp4","frames":81,"width":832,"height":480,"modified":2,"blackFrameFraction":1.0,"contentValid":False}]
        with self.assertRaisesRegex(RuntimeError,"almost entirely black"):
            select_complete_video_candidate(candidates,81,832,480)

    def test_frame_mismatch_error_is_actionable_without_long_path(self):
        message=friendly_job_error(r"Wan2GP did not return a complete 63-frame 832x480 video; candidates: G:\\long\\path\\clip.mp4 (61f 832x480)")
        self.assertIn("61 of 63", message)
        self.assertIn("incomplete video was not promoted", message)
        self.assertNotIn("G:\\long", message)

    def test_frame_mismatch_reports_best_sliding_window_candidate(self):
        message=friendly_job_error(
            r"Wan2GP's best candidate had 265 of 269 frames at 832x480; "
            r"no complete 269-frame 832x480 video was returned; candidates: "
            r"G:\\logs\\first-window.mp4 (81f 832x480), "
            r"G:\\logs\\last-window.mp4 (265f 832x480)"
        )
        self.assertIn("265 of 269",message)
        self.assertIn("4 missing",message)
        self.assertNotIn("81 of 269",message)
        self.assertIn("incomplete video was not promoted",message)

    def test_put_job_collapses_duplicate_queue_taps_and_allows_deliberate_retries(self):
        loop=asyncio.new_event_loop()
        thread=threading.Thread(target=loop.run_forever,daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                queue=asyncio.Queue()
                with unittest.mock.patch.object(server,"DB",Path(temp)/"test.sqlite3"), \
                     unittest.mock.patch.object(server,"_queue",queue), \
                     unittest.mock.patch.object(server,"_queue_loop",loop):
                    server.init_db()
                    with server.db() as conn:
                        conn.execute("INSERT INTO projects(id,name,created) VALUES(?,?,?)",("project","test",1.0))
                    settings={"steps":8,"seed":123}
                    first=server.put_job("project","render",settings)
                    duplicate=server.put_job("project","render",settings)
                    asyncio.run_coroutine_threadsafe(asyncio.sleep(.05),loop).result()
                    async def get_queue_size(): return queue.qsize()
                    queued=asyncio.run_coroutine_threadsafe(get_queue_size(),loop).result()
                    self.assertEqual(first,duplicate)
                    self.assertEqual(queued,1)
                    with server.db() as conn: conn.execute("UPDATE jobs SET status='failed' WHERE id=?",(first,))
                    second=server.put_job("project","render",settings)
                    with server.db() as conn: conn.execute("UPDATE jobs SET status='failed' WHERE id=?",(second,))
                    third=server.put_job("project","render",settings)
                    self.assertNotEqual(third,second)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=3)
            loop.close()

    def test_job_origin_is_snapshotted_for_jobs_ui(self):
        loop=asyncio.new_event_loop();queue=asyncio.Queue()
        thread=threading.Thread(target=loop.run_forever,daemon=True);thread.start()
        origin_token=server._request_client_origin.set("hermes")
        try:
            with tempfile.TemporaryDirectory() as temp, \
                 unittest.mock.patch.object(server,"DB",Path(temp)/"jobs.sqlite3"), \
                 unittest.mock.patch.object(server,"_queue",queue), \
                 unittest.mock.patch.object(server,"_queue_loop",loop):
                server.init_db()
                with server.db() as conn: conn.execute("INSERT INTO projects(id,name,created) VALUES('project','test',1)")
                job_id=server.put_job("project","track",{"startFrame":0,"endFrame":0})
                with server.db() as conn: row=conn.execute("SELECT * FROM jobs WHERE id=?",(job_id,)).fetchone()
                public=server.public_job(row)
                self.assertEqual(public["clientOrigin"],"hermes")
                self.assertEqual(public["clientOriginLabel"],"Hermes workflow")
        finally:
            server._request_client_origin.reset(origin_token)
            loop.call_soon_threadsafe(loop.stop);thread.join(timeout=3);loop.close()

    def test_idempotency_key_rejects_changed_intent(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with patch.object(server,"DB",root/"test.sqlite3"),patch.object(server,"DATA",root):
                server.init_db()
                with server.db() as conn: conn.execute("INSERT INTO projects(id,name,created) VALUES('project','test',1)")
                loop=asyncio.new_event_loop();queue=asyncio.Queue();thread=threading.Thread(target=loop.run_forever,daemon=True);thread.start()
                old_loop,old_queue=server._queue_loop,server._queue
                server._queue_loop,server._queue=loop,queue
                try:
                    first=server.put_job("project","render",{"_clientRequestHash":"intent-a"},"stable-key")
                    self.assertEqual(server.put_job("project","render",{"_clientRequestHash":"intent-a"},"stable-key"),first)
                    with self.assertRaisesRegex(HTTPException,"different render settings"):
                        server.put_job("project","render",{"_clientRequestHash":"intent-b"},"stable-key")
                    scan={"_sourceArtifactId":"raw", "_sourceSha256":"sha", "_clientRequestHash":"scan-intent"}
                    original=server.put_job("project","face_scan",scan,"scan-key-a")
                    self.assertEqual(server.put_job("project","face_scan",scan,"scan-key-b"),original)
                    with server.db() as conn: conn.execute("UPDATE jobs SET status='complete' WHERE id=?",(original,))
                    self.assertEqual(server.put_job("project","face_scan",scan,"scan-key-b"),original)
                    with self.assertRaises(HTTPException):
                        server.put_job("project","face_scan",{**scan,"_clientRequestHash":"different"},"scan-key-b")
                finally:
                    server._queue_loop,server._queue=old_loop,old_queue
                    loop.call_soon_threadsafe(loop.stop);thread.join(timeout=3);loop.close()

    def test_tracking_validation_uses_queued_source_snapshot_after_project_trim_changes(self):
        # Tracking validates against its immutable queued source/range, even
        # when the mutable project control is later changed to a render trim.
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with unittest.mock.patch.object(server,"DB",root/"test.sqlite3"), unittest.mock.patch.object(server,"DATA",root), unittest.mock.patch.object(server,"derived_dir",side_effect=server.project_dir):
                server.init_db()
                control=root/"projects/project/control/control-832x480.mp4"
                control.parent.mkdir(parents=True)
                server._run([str(server.FFMPEG),"-y","-v","error","-f","lavfi","-i","color=blue:s=32x32:r=24","-frames:v","81",str(control)])
                mask=root/"mask.mkv"
                server._run([str(server.FFMPEG),"-y","-v","error","-i",str(control),"-c:v","ffv1",str(mask)])
                trimmed=control.with_name("trim63.mp4")
                server._run([str(server.FFMPEG),"-y","-v","error","-i",str(control),"-frames:v","63",str(trimmed)])
                with server.db() as conn:
                    conn.execute("INSERT INTO projects(id,name,created,control_path,mask_path) VALUES(?,?,?,?,?)",("project","test",0,str(trimmed),str(mask)))
                    track_args={"startFrame":0,"endFrame":80,"_videoPath":str(control),"_trackControlPath":str(control),"_trackFrameCount":81}
                    conn.execute("INSERT INTO jobs(id,project_id,kind,status,created,settings,stage,message) VALUES('track','project','track','queued',0,?,'queued','test')",(json.dumps(track_args),))
                with unittest.mock.patch.object(server,"run_tracking"):
                    asyncio.run(server.execute_job("track"))
                with server.db() as conn:
                    row=conn.execute("SELECT status,error FROM jobs WHERE id='track'").fetchone()
                self.assertEqual(row["status"],"complete",row["error"])
                with server.db() as conn:
                    reference=root/"reference.png"
                    server._run([str(server.FFMPEG),"-y","-v","error","-f","lavfi","-i","color=red:s=32x32","-frames:v","1",str(reference)])
                    conn.execute("UPDATE projects SET video_path=?,reference_path=?,mask_points=? WHERE id='project'",(str(control),str(reference),'[{"frame":0,"x":0.5,"y":0.5,"label":1}]'))
                current=server.get_project("project")
                from PIL import Image,ImageDraw
                prepared_dir=Path(temp)/"prepared-reference";prepared_dir.mkdir()
                prepared_image=prepared_dir/"image.png";prepared_mask=prepared_dir/"mask.png"
                with Image.open(reference) as image:image.convert("RGB").resize((832,480)).save(prepared_image)
                mask_image=Image.new("RGB",(832,480),(0,0,0));ImageDraw.Draw(mask_image).rectangle((200,50,600,430),fill=(0,0,255));mask_image.save(prepared_mask)
                artifact_id="prepared-reference"
                reference_revision=server.reference_revision(current,"original")
                approval={"choice":"original","artifactId":artifact_id,"imageSha256":server.file_hash(prepared_image),"maskSha256":server.file_hash(prepared_mask),"sourceRevision":reference_revision}
                with server.db() as conn:
                    conn.execute("INSERT INTO prepared_references(id,project_id,status,route,source_revision,source_path,source_sha256,preparation_version,fit_mode,width,height,image_path,image_sha256,mask_path,mask_sha256,transform_json,approved,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (artifact_id,"project","ready","original",reference_revision,str(reference),server.file_hash(reference),1,"preserve",832,480,str(prepared_image),approval["imageSha256"],str(prepared_mask),approval["maskSha256"],"{}",1,1.0))
                    conn.execute("UPDATE projects SET guide_choice='original',settings=? WHERE id='project'",(__import__("json").dumps({"referenceApproval":approval}),))
                from starlette.requests import Request
                with unittest.mock.patch.object(server,"put_job",return_value="render") as submit:
                    server.render("project",RenderRequest(referenceChoice="original",endFrame=62),Request({"type":"http","headers":[]}),server.TOKEN)
                self.assertEqual(server.get_project("project")["mask_path"],str(mask))
                self.assertEqual(submit.call_args.args[2]["_modelFrames"],65)
                self.assertIn("_controlPath",submit.call_args.args[2])

    def test_system_awake_request_is_reverted_after_job_scope(self):
        setter = Mock(return_value=1)
        with prevent_system_sleep(setter) as engaged:
            self.assertTrue(engaged)
        self.assertEqual([call.args[0] for call in setter.call_args_list], [0x80000001, 0x80000000])

    def test_system_awake_request_is_reverted_when_job_raises(self):
        setter = Mock(return_value=1)
        with self.assertRaisesRegex(RuntimeError, "worker error"):
            with prevent_system_sleep(setter):
                raise RuntimeError("worker error")
        self.assertEqual([call.args[0] for call in setter.call_args_list], [0x80000001, 0x80000000])

    def test_generation_output_selection_rejects_first_partial_window(self):
        candidates = [
            {"path": "first-window.mp4", "frames": 81, "width": 832, "height": 480, "modified": 10},
            {"path": "full-clip.mp4", "frames": 113, "width": 832, "height": 480, "modified": 12},
        ]
        selected = select_complete_video_candidate(candidates, 113, 832, 480)
        self.assertEqual(selected["path"], "full-clip.mp4")

    def test_generation_output_selection_fails_if_only_partial_window_exists(self):
        candidates = [{"path": "first-window.mp4", "frames": 81, "width": 832, "height": 480, "modified": 10}]
        with self.assertRaisesRegex(RuntimeError, "complete 113-frame"):
            select_complete_video_candidate(candidates, 113, 832, 480)

    def test_generation_output_error_reports_most_complete_window_snapshot(self):
        candidates = [
            {"path":"first-window.mp4", "frames":81, "width":832, "height":480, "modified":10},
            {"path":"second-snapshot.mp4", "frames":153, "width":832, "height":480, "modified":11},
            {"path":"last-snapshot.mp4", "frames":265, "width":832, "height":480, "modified":12},
        ]
        with self.assertRaises(RuntimeError) as raised:
            select_complete_video_candidate(candidates, 269, 832, 480)
        message=friendly_job_error(str(raised.exception))
        self.assertIn("265 of 269",message)
        self.assertNotIn("81 of 269",message)

    def test_fast_without_cache_keeps_requested_lightx2v_lora(self):
        resolved = resolve_scail_sampling(
            {"preset": "fast_no_cache", "steps": 8, "cfg": 1, "shift": 1, "cache": "off", "lora": "rank128", "loraStrength": 1},
            ["lightx2v_I2V_14B_480p_cfg_step_distill_rank128_bf16.safetensors"],
        )
        self.assertEqual(resolved["steps"], 8)
        self.assertEqual(resolved["lora_name"], "lightx2v_I2V_14B_480p_cfg_step_distill_rank128_bf16.safetensors")
        self.assertEqual(resolved["cache"], "")
        self.assertEqual(resolved["cache_multiplier"], 0)

    def test_medium_preset_defaults_to_12_steps_rank128_and_teacache_15(self):
        resolved = resolve_scail_sampling(
            {"preset": "medium_480p"},
            ["lightx2v_I2V_14B_480p_cfg_step_distill_rank128_bf16.safetensors"],
        )
        self.assertEqual((resolved["steps"], resolved["cfg"], resolved["shift"]), (12, 1.0, 1.0))
        self.assertEqual(resolved["lora_name"], "lightx2v_I2V_14B_480p_cfg_step_distill_rank128_bf16.safetensors")
        self.assertEqual((resolved["cache"], resolved["cache_multiplier"]), ("tea", 1.5))

    def test_original_quality_disables_acceleration_adapter_and_cache(self):
        resolved = resolve_scail_sampling(
            {"preset": "original_quality", "steps": 40, "cfg": 5, "shift": 3, "cache": "tea_175", "lora": "rank128"},
            ["lightx2v_I2V_14B_480p_cfg_step_distill_rank128_bf16.safetensors"],
        )
        self.assertEqual(resolved["steps"], 40)
        self.assertEqual(resolved["lora_name"], "")
        self.assertEqual(resolved["cache"], "")

    def test_scail_reference_mask_failure_is_short_and_actionable(self):
        message = friendly_job_error("SCAIL-2 could not extract the image reference mask. Check Image Ref Keyword content.\nTraceback (most recent call last):\n" + "x" * 2000)
        self.assertIn("approved appearance reference", message)
        self.assertIn("Review the prepared reference in Step 4", message)
        self.assertNotIn("Traceback", message)

    def test_empty_success_error_stays_empty(self):
        self.assertEqual(friendly_job_error(""), "")

    def test_per_result_spec_path_prefers_sidecar_and_keeps_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            raw = Path(temp) / "clip.mp4"
            legacy = Path(temp) / "SPEC.txt"
            legacy.write_text("legacy")
            self.assertEqual(spec_path_for(raw), legacy)
            sidecar = Path(temp) / "clip__SPEC.txt"
            sidecar.write_text("per result")
            self.assertEqual(spec_path_for(raw), sidecar)

    def test_user_facing_delivery_names_are_safe_and_outputs_share_one_folder(self):
        self.assertEqual(server.safe_delivery_name("My / Video: Test?"), "My Video Test")
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(server, "DELIVERY_ROOT", Path(temp)):
                first = server.new_delivery_folder("SCAIL project")
                second = server.new_delivery_folder("SCAIL project")
                self.assertEqual(first, second)
                self.assertTrue(first.is_dir())
                raw = first / "SCAIL project - Raw - 832x468 - 8 steps - 38 frames.mp4"
                self.assertEqual(server.metadata_path_for(raw), raw.with_suffix(".json"))
                self.assertEqual(server.spec_path_for(raw), raw.with_name(f"{raw.stem}__SPEC.txt"))

    def test_trim_render_requires_a_fresh_explicit_confirmation(self):
        with tempfile.TemporaryDirectory() as temp:
            mask = Path(temp) / "mask.mkv"
            mask.write_bytes(b"tracked-mask")
            mask_sha = server.file_hash(mask)
            media_revision = "test-revision"
            attachment = {"videoRevision": server.video_revision({}), "maskSha256": mask_sha, "startFrame": 0, "endFrame": 37}
            attachment_sha = server.hashlib.sha256(server.json.dumps(attachment, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            checklist = server.CreationChecklist(mediaRevision=media_revision, maskSha256=mask_sha,
                maskAttachmentSha256=attachment_sha, referenceSha256="reference-sha", clipChoice="trim",
                referenceChoice="original", faceChoice="none", finishChoice="none")
            payload = RenderRequest(referenceChoice="original", requireChecklist=True, creationChecklist=checklist)
            project = {"mask_ready": True, "mask_path": str(mask), "media_revision": media_revision,
                "approved_reference_sha256": "reference-sha", "guide_choice": "original",
                "prepared_reference":{"approved":True,"route":"original","image_sha256":"reference-sha"}}
            with self.assertRaises(HTTPException) as raised:
                server.validate_creation_checklist(payload, project, 0, 37, 113)
            self.assertEqual(raised.exception.status_code, 409)
            checklist.partialTrimConfirmed = True
            server.validate_creation_checklist(payload, project, 0, 37, 113)

    def test_spec_duration_is_human_readable(self):
        self.assertEqual(format_duration(458.969), "7m 39s")
        self.assertEqual(format_duration(4000), "1h 6m 40s")


if __name__ == "__main__":
    unittest.main()
