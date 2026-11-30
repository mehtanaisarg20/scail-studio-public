import unittest
import tempfile
from pathlib import Path

import numpy as np
import cv2

from person_composite import composite_selected_person, make_inward_alpha


class PersonCompositeTests(unittest.TestCase):
    @staticmethod
    def _write_video(path, frames, fps=5):
        height, width = frames[0].shape[:2]
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"FFV1"), fps, (width, height))
        if not writer.isOpened():
            raise unittest.SkipTest("OpenCV FFV1 encoder is unavailable")
        for frame in frames:
            writer.write(frame)
        writer.release()

    def test_pixels_outside_target_are_bit_exact_original(self):
        original = np.full((12, 14, 3), 37, dtype=np.uint8)
        generated = np.full_like(original, 220)
        target = np.zeros((12, 14), dtype=bool)
        target[3:9, 4:10] = True
        result = composite_selected_person(original, generated, target, feather_px=2)
        np.testing.assert_array_equal(result[~target], original[~target])
        self.assertTrue(np.any(result[target] != original[target]))

    def test_protected_person_overrides_target_and_feather(self):
        original = np.full((12, 14, 3), 37, dtype=np.uint8)
        generated = np.full_like(original, 220)
        target = np.zeros((12, 14), dtype=bool)
        target[2:10, 2:12] = True
        protected = np.zeros_like(target)
        protected[4:8, 7:11] = True
        result = composite_selected_person(original, generated, target, protected, feather_px=3)
        np.testing.assert_array_equal(result[protected], original[protected])

    def test_feather_never_expands_target(self):
        target = np.zeros((9, 9), dtype=bool)
        target[3:6, 3:6] = True
        alpha = make_inward_alpha(target, feather_px=4)
        self.assertTrue(np.all(alpha[~target] == 0))

    def test_rejects_stale_or_mismatched_masks_and_frames(self):
        frame = np.zeros((4, 5, 3), dtype=np.uint8)
        with self.assertRaises(ValueError):
            composite_selected_person(frame, frame, np.zeros((3, 5), dtype=bool))
        with self.assertRaises(ValueError):
            composite_selected_person(frame, frame, np.ones((4, 5), dtype=bool), np.zeros((2, 5), dtype=bool))
        np.testing.assert_array_equal(
            composite_selected_person(frame, np.full_like(frame, 255), np.zeros((4, 5), dtype=bool)),
            frame,
        )

    def test_video_trim_and_blue_mask_are_frame_aligned_losslessly(self):
        from person_composite import composite_video
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = [np.full((12, 16, 3), 20 + i * 20, np.uint8) for i in range(5)]
            generated = [np.full((12, 16, 3), 220, np.uint8) for _ in range(2)]
            masks = []
            for index in range(2):
                mask = np.zeros((12, 16, 3), np.uint8)
                if index == 0:
                    mask[3:9, 4:12] = (255, 0, 0)  # blue in RGB; OpenCV video frames are BGR
                masks.append(mask)
            self._write_video(root / "source.mkv", original)
            self._write_video(root / "generated.mkv", generated)
            self._write_video(root / "mask.mkv", masks)
            composite_video(root / "source.mkv", root / "generated.mkv", root / "mask.mkv", root / "out.mkv",
                start_frame=2, frame_count=2, fps=5, width=16, height=12,
                crop_x=0, crop_y=0, crop_w=16, crop_h=12, feather_px=0)
            result = cv2.VideoCapture(str(root / "out.mkv"))
            try:
                ok0, first = result.read()
                ok1, second = result.read()
                self.assertTrue(ok0 and ok1)
                self.assertFalse(result.read()[0])
            finally:
                result.release()
            first_target = np.zeros((12, 16), bool); first_target[3:9, 4:12] = True
            expected_first = original[2].copy(); expected_first[first_target] = generated[0][first_target]
            np.testing.assert_array_equal(first, expected_first)
            np.testing.assert_array_equal(second, original[3])  # empty frame mask passes source through

    def test_video_export_cancellation_stops_before_writing_frames(self):
        from person_composite import composite_video
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            blank = np.zeros((8, 8, 3), np.uint8)
            for name in ("source.mkv", "generated.mkv", "mask.mkv"):
                self._write_video(root / name, [blank, blank])
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                composite_video(root / "source.mkv", root / "generated.mkv", root / "mask.mkv", root / "out.mkv",
                    start_frame=0, frame_count=2, fps=5, width=8, height=8,
                    crop_x=0, crop_y=0, crop_w=8, crop_h=8, cancel_check=lambda: True)


if __name__ == "__main__":
    unittest.main()
