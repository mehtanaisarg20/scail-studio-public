"""Pixel-safe compositing primitives for selected-person SCAIL outputs.

This module deliberately knows nothing about project state or video containers.
The caller must provide frames already transformed to the same delivery canvas.
"""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter
import cv2
from pathlib import Path


def make_inward_alpha(target_mask: np.ndarray, protected_mask: np.ndarray | None = None,
                      feather_px: int = 2) -> np.ndarray:
    """Return uint8 alpha that feathers only inward from a binary target mask.

    Protected pixels always have zero alpha. Feathering is clipped to the
    original target mask, so it can never enlarge the replacement boundary.
    """
    target = np.asarray(target_mask, dtype=bool)
    if target.ndim != 2:
        raise ValueError("Target mask must be a 2D mask")
    protected = np.zeros_like(target) if protected_mask is None else np.asarray(protected_mask, dtype=bool)
    if protected.shape != target.shape:
        raise ValueError("Protected mask must match target mask dimensions")
    allowed = target & ~protected
    # A tracked person may be outside the frame. Such frames must pass through
    # unchanged instead of failing the whole video during compositing.
    if not allowed.any():
        return np.zeros(target.shape, dtype=np.uint8)
    if feather_px <= 0:
        return allowed.astype(np.uint8) * 255
    # Blur inward from the binary boundary, then clamp to allowed pixels.
    image = Image.fromarray(allowed.astype(np.uint8) * 255)
    blurred = np.asarray(image.filter(ImageFilter.GaussianBlur(radius=float(feather_px))), dtype=np.uint8)
    return np.where(allowed, blurred, 0).astype(np.uint8)


def composite_selected_person(original: np.ndarray, generated: np.ndarray,
                              target_mask: np.ndarray,
                              protected_mask: np.ndarray | None = None,
                              feather_px: int = 2) -> np.ndarray:
    """Composite a generated frame while preserving all pixels outside target.

    `original` and `generated` are RGB uint8 arrays with identical dimensions.
    Protected people override target and feathering unconditionally.
    """
    source = np.asarray(original)
    replacement = np.asarray(generated)
    target = np.asarray(target_mask, dtype=bool)
    if source.ndim != 3 or source.shape[2] != 3 or source.dtype != np.uint8:
        raise ValueError("Original frame must be an RGB uint8 image")
    if replacement.shape != source.shape or replacement.dtype != np.uint8:
        raise ValueError("Generated frame must match the original RGB uint8 dimensions")
    if target.shape != source.shape[:2]:
        raise ValueError("Target mask must match frame dimensions")
    protected = np.zeros_like(target) if protected_mask is None else np.asarray(protected_mask, dtype=bool)
    if protected.shape != target.shape:
        raise ValueError("Protected mask must match frame dimensions")
    alpha = make_inward_alpha(target, protected, feather_px).astype(np.float32)[..., None] / 255.0
    result = np.rint(source.astype(np.float32) * (1.0 - alpha) + replacement.astype(np.float32) * alpha)
    # Explicit assignment guarantees bit-exact preservation outside the
    # approved alpha and for every protected pixel.
    immutable = (alpha[..., 0] == 0.0) | protected
    result[immutable] = source[immutable]
    return np.clip(result, 0, 255).astype(np.uint8)


def composite_video(source_path, generated_path, mask_path, output_path, *, start_frame,
                   frame_count, fps, width, height, crop_x, crop_y, crop_w, crop_h,
                   feather_px=2, cancel_check=None, progress=None):
    """Stream a lossless selected-mask composite; mask's blue semantic color is target.

    The caller encodes this FFV1 intermediate into the final delivery container.
    Source frames are decoded sequentially to avoid approximate keyframe seeks.
    """
    source=cv2.VideoCapture(str(source_path)); generated=cv2.VideoCapture(str(generated_path)); mask=cv2.VideoCapture(str(mask_path))
    output_path=Path(output_path)
    writer=cv2.VideoWriter(str(output_path),cv2.VideoWriter_fourcc(*"FFV1"),float(fps),(int(width),int(height)))
    try:
        if not source.isOpened() or not generated.isOpened() or not mask.isOpened() or not writer.isOpened():
            raise RuntimeError("Could not open source, generated video, mask, or composite encoder")
        source_w=int(source.get(cv2.CAP_PROP_FRAME_WIDTH)); source_h=int(source.get(cv2.CAP_PROP_FRAME_HEIGHT))
        generated_w=int(generated.get(cv2.CAP_PROP_FRAME_WIDTH)); generated_h=int(generated.get(cv2.CAP_PROP_FRAME_HEIGHT))
        mask_w=int(mask.get(cv2.CAP_PROP_FRAME_WIDTH)); mask_h=int(mask.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if (generated_w,generated_h)!=(mask_w,mask_h):
            raise ValueError("Generated frames and the reviewed mask do not share the same model canvas")
        if min(int(crop_x),int(crop_y),int(crop_w),int(crop_h))<0 or crop_w<=0 or crop_h<=0 or crop_x+crop_w>generated_w or crop_y+crop_h>generated_h:
            raise ValueError("The recorded output crop is outside the generated and mask canvas")
        # Sequential decode avoids imprecise keyframe seeking in variable-rate media.
        for _ in range(int(start_frame)):
            if cancel_check and cancel_check(): raise RuntimeError("Render cancelled during selected-mask compositing")
            if not source.grab(): raise RuntimeError(f"Source ended before selected frame {start_frame+1}")
        sx=max(0,(source_w-int(source_h*width/height))//2); sw=min(source_w,int(source_h*width/height)); sh=min(source_h,int(sw*height/width)); sy=max(0,(source_h-sh)//2)
        if sw<=0 or sh<=0 or sx+sw>source_w or sy+sh>source_h:
            raise ValueError("The source-to-delivery crop is invalid for the recorded output geometry")
        for index in range(int(frame_count)):
            if cancel_check and cancel_check(): raise RuntimeError("Render cancelled during selected-mask compositing")
            ok_s,src=source.read(); ok_g,gen=generated.read(); ok_m,m=mask.read()
            if not (ok_s and ok_g and ok_m): raise RuntimeError(f"Composite inputs ended early at frame {index+1}/{frame_count}")
            gen=gen[int(crop_y):int(crop_y+crop_h),int(crop_x):int(crop_x+crop_w)]
            m=m[int(crop_y):int(crop_y+crop_h),int(crop_x):int(crop_x+crop_w)]
            if gen.shape[:2]!=(int(crop_h),int(crop_w)) or m.shape[:2]!=(int(crop_h),int(crop_w)):
                raise RuntimeError("Generated frame or reviewed mask crop does not match the recorded delivery geometry")
            src=cv2.resize(src[sy:sy+sh,sx:sx+sw],(int(width),int(height)),interpolation=cv2.INTER_AREA)
            gen=cv2.resize(gen,(int(width),int(height)),interpolation=cv2.INTER_LINEAR)
            # SAM3 writes the target as pure blue in RGB; OpenCV decodes BGR.
            target=(m[:,:,0].astype(np.int16)>m[:,:,2].astype(np.int16)+40)&(m[:,:,0]>100)
            target=cv2.resize(target.astype(np.uint8),(int(width),int(height)),interpolation=cv2.INTER_NEAREST).astype(bool)
            rgb_src=cv2.cvtColor(src,cv2.COLOR_BGR2RGB); rgb_gen=cv2.cvtColor(gen,cv2.COLOR_BGR2RGB)
            rgb_out=composite_selected_person(rgb_src,rgb_gen,target,feather_px=feather_px)
            writer.write(cv2.cvtColor(rgb_out,cv2.COLOR_RGB2BGR))
            if progress: progress(index+1,int(frame_count))
    finally:
        source.release(); generated.release(); mask.release(); writer.release()
