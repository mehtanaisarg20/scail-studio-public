"""Actionable, user-safe recovery guidance for SCAIL Studio errors."""
from __future__ import annotations


def recovery_for(message: str) -> dict[str, object]:
    text = str(message or "").strip()
    lower = text.casefold()

    if "person selection changed after submission" in lower:
        return {
            "recoveryCode": "trimmed_mask_reuse",
            "recoveryTitle": "Your reviewed mask was rejected for a trimmed render",
            "recoverySteps": [
                "Confirm the app is connected to the updated PC companion; this build reuses the verified mask for trimmed clips.",
                "Open Jobs and retry this failed render once. The saved video, trim, points, and verified mask are already attached to that job.",
                "If the retry says the mask file is missing or does not cover the clip, open Create → Step 3, review the blue mask, tap Send mask to render, then submit a new render.",
                "If the error returns, stop retrying. Keep the job ID and open Jobs → Technical traceback for support.",
            ],
            "recoveryAction": "Retry the failed render after the companion update",
        }
    if (("exclude" in lower and "inside the selected mask" in lower)
            or ("include" in lower and "outside the selected mask" in lower)):
        return {
            "recoveryCode": "mask_correction_polarity",
            "recoveryTitle": "SAM3 did not honor a correction",
            "recoverySteps": [
                "Use the named source frame and point number; the preview overlay is saved for inspection.",
                "An Exclude point is intentionally placed on the person or area to leave unchanged, even if it appears blue in the failed preview. Do not move or remove it just because it is inside blue.",
                "Retry the preview with the same correction on that frame. If SAM3 still leaves the excluded area blue, add or refine an Exclude point on that area; for an Include error, refine the point on the person to replace.",
                "This result means SAM3 did not honor the correction. It blocks attaching/building the full mask until the preview honors the requested polarity.",
            ],
            "recoveryAction": "Retry the correction preview",
        }
    if any(phrase in lower for phrase in ("tracked person mask changed", "verified editor mask is missing", "mask does not align", "mask could not be aligned", "mask does not cover", "different clip range", "covers source frames", "selected clip changed after the mask was sent", "send the reviewed mask to this clip again")):
        return {
            "recoveryCode": "mask_attachment_invalid",
            "recoveryTitle": "Rebuild and attach the person mask for this clip",
            "recoverySteps": [
                "Open Create → Step 3 and confirm the selected video and trim range are the ones you want.",
                "Tap Build person mask. Wait for tracking to finish, then inspect the blue overlay on the selected frames.",
                "If the blue area is wrong, correct the Include/Exclude points and build again.",
                "Tap Send mask to render and wait for “Mask attached ✓”. Return to Review and submit a new render.",
            ],
            "recoveryAction": "Rebuild and send the mask in Step 3",
        }
    if any(phrase in lower for phrase in ("face selection belongs", "this result changed after face detection", "selected face track is not present", "selected face is missing or ambiguous", "saved face scan changed", "face detection does not match")):
        return {
            "recoveryCode": "face_scan_stale",
            "recoveryTitle": "Face selection belongs to an older scan or render",
            "recoverySteps": [
                "Open Results and select the card for the exact raw video you want to edit.",
                "Tap Detect faces in this render. Wait for the scan to finish, then inspect the face thumbnails and frame labels.",
                "Select the intended person on that card. The selection locks as soon as FaceForge is submitted.",
                "Apply FaceForge. If the scan becomes stale again, refresh Results and scan that raw video again; do not reuse a scan from another card.",
            ],
            "recoveryAction": "Rescan faces on the selected raw result",
        }
    if any(phrase in lower for phrase in ("faceforge bridge is offline", "faceforge is offline", "faceforge bridge", "faceforge did not return", "saved face identity disappeared")):
        return {
            "recoveryCode": "faceforge_unavailable",
            "recoveryTitle": "FaceForge could not accept this stage",
            "recoverySteps": [
                "On the PC, start or update the FaceForge Bridge and wait until its status reports ready.",
                "Return to Results and refresh. Confirm the desired saved identity is listed.",
                "If face selection was involved, scan the exact raw result again and choose a visible candidate.",
                "Retry only the failed FaceForge stage. A completed raw render remains available.",
            ],
            "recoveryAction": "Reconnect FaceForge, then retry the failed stage",
        }
    if any(phrase in lower for phrase in ("reference mask", "image reference mask", "could not find the person mask", "could not extract the image reference mask")):
        return {
            "recoveryCode": "reference_mask_invalid",
            "recoveryTitle": "The prepared appearance reference has no usable person mask",
            "recoverySteps": [
                "Open Create → Step 4 and inspect the prepared reference and its mask overlay at full size.",
                "If the mask is empty or covers the background, correct the subject selection or choose Preserve full photo, then prepare again.",
                "Approve the exact prepared image/mask pair and verify it is shown on Review.",
                "Retry the render once. If the same mask error returns, keep the job ID and PC diagnostic log; do not repeat the same settings.",
            ],
            "recoveryAction": "Review and re-approve the prepared reference",
        }
    if any(phrase in lower for phrase in ("qwen worker returned without saving", "false-success record", "qwen guide belongs to older media", "qwen guide")):
        return {
            "recoveryCode": "qwen_guide_unavailable",
            "recoveryTitle": "The Qwen guide is missing or belongs to old media",
            "recoverySteps": [
                "Open Create → Step 4 and choose Prepare with Qwen for the current video/reference.",
                "Wait until the guide is ready, switch to Qwen result, and inspect it at full size.",
                "Approve the visible guide. If it does not show the intended replacement, choose Use original photo or regenerate before rendering.",
                "Return to Review and confirm the approved guide thumbnail and selected route match.",
            ],
            "recoveryAction": "Prepare and review the current guide in Step 4",
        }
    if any(phrase in lower for phrase in ("almost entirely black", "mostly black", "black frames")):
        return {
            "recoveryCode": "render_black_output",
            "recoveryTitle": "The generated video was rejected because it was nearly black",
            "recoverySteps": [
                "Keep the rejected attempt; it was not promoted as a valid result.",
                "Check that the reviewed reference and blue driving mask both contain the intended person.",
                "Retry once with the Original Quality preset, cache Off, and acceleration LoRA None.",
                "If that also fails, stop repeated runs and use the job ID and PC diagnostic log to investigate the worker/model error.",
            ],
            "recoveryAction": "Review inputs and retry once with Original Quality",
        }
    if any(phrase in lower for phrase in ("did not return a complete", "produced", "requested frames", "source frames", "temporal grid", "frame count", "frames at")):
        return {
            "recoveryCode": "render_frame_contract",
            "recoveryTitle": "The generated clip did not match the requested frame count",
            "recoverySteps": [
                "Do not use this partial file as the final result; the app rejected it before promotion.",
                "Refresh Jobs and retry the failed render once so the companion can apply the current temporal-padding fix.",
                "If it fails again, record the expected and returned frame counts from the error and keep the job ID.",
                "Avoid changing trim points until the frame-count mismatch is diagnosed; changing the trim would hide the cause.",
            ],
            "recoveryAction": "Retry once, then report the expected/actual frame counts",
        }
    if any(phrase in lower for phrase in ("pc restarted", "companion restarted", "worker stopped after the companion", "previous worker stopped", "interrupted")):
        return {
            "recoveryCode": "job_interrupted",
            "recoveryTitle": "The PC or worker stopped during this job",
            "recoverySteps": [
                "Reconnect to the PC and open Jobs. Wait for the companion to reconcile the worker state.",
                "If the job is still interrupted, tap Check PC worker once and wait for a terminal status.",
                "If an output was recovered, open Results and inspect it before continuing.",
                "If the job is marked failed, retry only the missing stage after its input is confirmed available.",
            ],
            "recoveryAction": "Reconnect and reconcile this job in Jobs",
        }
    if any(phrase in lower for phrase in ("out of memory", "ram allocator", "cuda out of memory", "vae_wan", "wanvae", "'vae'", "has no attribute '_generation_lock'")):
        return {
            "recoveryCode": "worker_runtime_failure",
            "recoveryTitle": "The PC worker failed before completing the model stage",
            "recoverySteps": [
                "Do not repeatedly retry while another model or GPU job is using the PC.",
                "Wait for the PC to become idle, then verify the companion and Wan2GP worker versions are current.",
                "Retry once from Jobs. If the same startup or memory error returns, stop and include the job ID and saved PC traceback in support.",
            ],
            "recoveryAction": "Check PC worker health, then retry once",
        }
    if "upload" in lower and any(phrase in lower for phrase in ("incomplete", "missing chunks", "chunk")):
        return {
            "recoveryCode": "upload_incomplete",
            "recoveryTitle": "The media upload did not finish cleanly",
            "recoverySteps": [
                "Reconnect the app to the same PC and return to Step 1.",
                "Choose the affected photo or video again and tap Load reference and video.",
                "Wait for both previews and filenames to appear before continuing.",
                "If the upload repeatedly stops, check the phone connection and available PC storage, then retry once.",
            ],
            "recoveryAction": "Retry the media upload in Step 1",
        }
    if any(phrase in lower for phrase in ("upload both inputs first", "upload a driving video first", "reference or source video is missing")):
        return {
            "recoveryCode": "missing_media",
            "recoveryTitle": "The required photo or video is missing",
            "recoverySteps": [
                "Open Create → Step 1 and check that both the appearance photo and driving video show a preview.",
                "Upload whichever input is missing and wait for the saved filename and preview.",
                "Recheck the selected clip and mask if the video changed.",
                "Continue only after Review shows both current inputs.",
            ],
            "recoveryAction": "Upload the missing media in Step 1",
        }
    if "expired" in lower or "http 410" in lower:
        return {
            "recoveryCode": "media_expired",
            "recoveryTitle": "This PC copy expired under the three-hour storage policy",
            "recoverySteps": [
                "Save any still-available result to the phone before its countdown ends.",
                "For expired input media, return to Step 1 and upload the photo/video again.",
                "Rebuild and send the mask, then re-approve the prepared reference if the app marks either stale.",
                "Use the new result card for playback and download; older expired cards remain history only.",
            ],
            "recoveryAction": "Upload the expired media again",
        }
    if "pairing token" in lower or "unauthorized" in lower or "http 401" in lower:
        return {
            "recoveryCode": "authentication",
            "recoveryTitle": "The app is not paired with this PC",
            "recoverySteps": [
                "Open Connect and confirm the companion URL is the PC’s current private HTTPS or local Wi-Fi address.",
                "Re-enter the current pairing token from the PC, then tap Save and connect.",
                "Wait for the header to say PC connected and retry the failed action once.",
            ],
            "recoveryAction": "Check Connect settings and pair again",
        }
    if any(phrase in lower for phrase in ("some required details are missing", "invalid_input", "http 422", "field required", "input should be", "choose either one saved faceforge identity")):
        return {
            "recoveryCode": "invalid_request",
            "recoveryTitle": "This step needs a valid choice before it can continue",
            "recoverySteps": [
                "Read the field or choice named in the error details; the app has not started this action.",
                "Return to that step and select or approve the missing item. Choose only one FaceForge identity route if that message is shown.",
                "Check Review shows the intended media, mask, reference, and finishing choices.",
                "Submit once. If the same validation error returns, keep the request ID and invalid-field details.",
            ],
            "recoveryAction": "Correct the named choice, then submit once",
        }
    if any(phrase in lower for phrase in ("timeout", "connection refused", "unknownhost", "could not connect", "pc unavailable", "http 503", "queue is not ready")):
        return {
            "recoveryCode": "pc_unavailable",
            "recoveryTitle": "The PC companion is unavailable or its queue is starting",
            "recoverySteps": [
                "Confirm the PC is awake and connected to the same Tailscale network or local Wi-Fi.",
                "Open Connect, verify the address, then reconnect and wait for PC connected.",
                "Open Jobs and refresh once. If an earlier job is queued/running, wait for it before submitting another.",
                "Retry the action once. If it still fails, include the request ID shown with the error.",
            ],
            "recoveryAction": "Reconnect to the PC and refresh Jobs",
        }
    if "http 413" in lower or "2 gib" in lower or "2 gibibytes" in lower:
        return {
            "recoveryCode": "upload_too_large",
            "recoveryTitle": "The selected file exceeds the upload limit",
            "recoverySteps": [
                "Choose a smaller or shorter source file; uploads are limited to 2 GiB.",
                "If needed, trim or compress a copy on your phone, then upload it in Step 1.",
                "Confirm the new duration and preview before rebuilding the mask.",
            ],
            "recoveryAction": "Choose a smaller media file",
        }
    return {
        "recoveryCode": "unknown_error",
        "recoveryTitle": "This action failed; preserve the details before retrying",
        "recoverySteps": [
            "Check that the app says PC connected, then open Jobs and refresh once.",
            "If a job was created, open its card and read the full error and stage before retrying.",
            "Retry only once after following any stage-specific instruction. Do not change inputs just to clear the message.",
            "If it happens again, send support the request/job ID and the exact error text. The PC keeps the technical traceback; do not send the pairing token or media files.",
        ],
        "recoveryAction": "Refresh Jobs and retain the request ID",
    }
