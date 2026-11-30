"""The app exposes a concrete recovery recipe for historical and API failures."""
import unittest

from troubleshooting import recovery_for


class TroubleshootingRecoveryTests(unittest.TestCase):
    def test_person_selection_error_explains_companion_fix_and_safe_retry(self):
        result=recovery_for("The person selection changed after submission. Rebuild the mask, then render again.")
        self.assertEqual(result["recoveryCode"],"trimmed_mask_reuse")
        self.assertIn("retry this failed render once", " ".join(result["recoverySteps"]).lower())
        self.assertNotIn("change your points", " ".join(result["recoverySteps"]).lower())

    def test_trimmed_verified_mask_error_has_rebuild_send_steps(self):
        result=recovery_for("Mask does not align with control video: mask 81 frames; control 63")
        self.assertEqual(result["recoveryCode"],"mask_attachment_invalid")
        self.assertTrue(any("send mask" in step.lower() for step in result["recoverySteps"]))

    def test_exclude_anchor_error_says_inside_blue_means_retry_not_reposition(self):
        result=recovery_for("SAM3 did not honor a correction. Exclude correction at source frame 8, point 15 (x=0.3304, y=0.7195) is still inside the selected mask: SAM3 did not honor this Exclude. The point belongs on the area/person to leave unchanged, even when that area is blue in the failed preview. Keep it there and retry the preview; if the area remains blue, add or refine an Exclude correction there. Do not move it outside the area to exclude.")
        self.assertEqual(result["recoveryCode"],"mask_correction_polarity")
        steps=" ".join(result["recoverySteps"]).lower()
        self.assertIn("do not move or remove it",steps)
        self.assertIn("still leaves the excluded area blue",steps)
        self.assertIn("preview with the same correction on that frame",steps)
        self.assertIn("blocks attaching/building the full mask",steps)

    def test_each_historical_worker_failure_family_has_an_action(self):
        samples={
            "reference_mask_invalid":"SCAIL-2 could not extract the image reference mask",
            "render_black_output":"Wan2GP returned an almost entirely black video",
            "render_frame_contract":"Wan2GP did not return a complete 63-frame video",
            "qwen_guide_unavailable":"Qwen worker returned without saving an approved-guide candidate",
            "worker_runtime_failure":"module 'wgp' has no attribute '_GENERATION_LOCK'",
            "job_interrupted":"The PC restarted while preparing this mask",
            "media_expired":"Media expired; upload again",
            "face_scan_stale":"This result changed after face detection. Scan the selected render again.",
        }
        for expected,message in samples.items():
            with self.subTest(expected=expected):
                self.assertEqual(recovery_for(message)["recoveryCode"],expected)
                self.assertTrue(recovery_for(message)["recoverySteps"])

    def test_unknown_error_still_has_safe_diagnostic_steps(self):
        result=recovery_for("Opaque worker failure 111")
        self.assertEqual(result["recoveryCode"],"unknown_error")
        self.assertTrue(any("request/job ID" in step for step in result["recoverySteps"]))

    def test_common_http_validation_and_upload_size_errors_have_specific_guidance(self):
        self.assertEqual(recovery_for("Some required details are missing or invalid HTTP 422")["recoveryCode"],"invalid_request")
        self.assertEqual(recovery_for("Request rejected HTTP 413")["recoveryCode"],"upload_too_large")


if __name__=="__main__":
    unittest.main()
