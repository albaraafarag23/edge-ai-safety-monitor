"""Runs a crop classifier (the smoking-act model, the lying check) on several crops at once.

Ultralytics' own predict() takes them one by one, prepares each through several CPU conversions and builds a result
object for each. Here the crops are resized together and, with a .pt model, go through the network as one batch.
A TensorRT build has a fixed batch of 1, so there the crops still take turns, but skip the slow preparation.

The resize is Pillow's bilinear one, exactly what Ultralytics uses in training and validation: a faster resize that
differed by a single brightness level moved some scores by 0.2 (measured on the smoking test crops, 2026-12-22).
"""
import cv2
import numpy as np
from PIL import Image


def prepare(crop, size: int) -> np.ndarray:
    """BGR crop -> size x size RGB: the shorter side resized to `size`, then the middle cut out (the same pixels as
    ultralytics.data.augment.classify_transforms)."""
    image = Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))
    w, h = image.size
    if min(w, h) != size:
        w, h = (size, int(size * h / w)) if w <= h else (int(size * w / h), size)
        image = image.resize((w, h), Image.BILINEAR)
    left, top = round((w - size) / 2), round((h - size) / 2)
    return np.asarray(image)[top:top + size, left:left + size]


class Classifier:
    def __init__(self, path: str):
        from ultralytics import YOLO
        self.model = YOLO(path, task="classify")
        self.names = self.model.names
        self.batch = 1 if str(path).endswith(".engine") else 16

    def __call__(self, crops: list, imgsz) -> list[list[float]]:
        """For each BGR crop, the probability of every class (in the order of `names`)."""
        import torch
        if not crops:
            return []
        size = imgsz if isinstance(imgsz, int) else imgsz[0]
        pixels = np.stack([prepare(c, size) for c in crops]).transpose(0, 3, 1, 2)
        images = torch.from_numpy(np.ascontiguousarray(pixels)).float().div_(255)
        found = []
        for start in range(0, len(crops), self.batch):
            results = self.model.predict(images[start:start + self.batch], imgsz=imgsz, verbose=False)
            found += torch.stack([r.probs.data for r in results]).tolist()   # one copy from the GPU for all
        return found
