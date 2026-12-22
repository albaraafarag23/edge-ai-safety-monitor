"""Checks for the per-frame work of main.py and classifier.py, with stand-in models (no GPU, no model files).

    python test_detector.py      (needs numpy, OpenCV, Pillow and redis, e.g. the yoloenv or the cv_pipeline image;
                                  with ultralytics installed it also compares prepare() with Ultralytics' own)
"""
import random
from types import SimpleNamespace

import numpy as np

import main
from classifier import prepare
from plugin_config import FallSpec, ModelConfig
from tracker import iou

ok = bad = 0


def check(name, cond):
    global ok, bad
    ok += bool(cond)
    bad += not cond
    print(("PASS " if cond else "FAIL ") + name)


class Rows(list):
    """Stands in for a result tensor: rows with .tolist()."""
    def tolist(self):
        return list(self)


def boxes(*rows):
    return SimpleNamespace(data=Rows(rows))


# ---------- detect ----------
cfg = ModelConfig("m.pt", 640, [0, 1], {"Person": 0.5, "Hardhat": 0.25}, max_width={"Person": 0.6})
found = main.detect({0: "Person", 1: "Hardhat", 2: "Mask"}, cfg, boxes(
    [10, 20, 110, 220, 0.9, 0], [10, 20, 50, 60, 0.3, 1], [0, 0, 50, 60, 0.4, 0], [0, 0, 900, 500, 0.9, 0],
    [0, 0, 9, 9, 0.99, 2]), scale=2.0, frame_width=960)
check("detect: classes, thresholds and max_width decide what is kept", [d["class_name"] for d in found] == ["Person", "Hardhat"])
check("detect: boxes are in camera pixels", found[0]["bbox"] == [20.0, 40.0, 220.0, 440.0])

# ---------- spread ----------
for every in ([1, 4, 6, 4], [1, 4], [1], [1, 3, 3, 3], [2, 4, 6, 4], [1, 1, 5]):
    starts = main.spread(every)
    due = [sum(f % n == s for n, s in zip(every, starts) if n > 1) for f in range(120)]
    together = [sum(f % n == 0 for n in every if n > 1) for f in range(120)]
    check(f"spread {every}: valid starts, never more at once than before",
          all(0 <= s < n for s, n in zip(starts, every)) and max(due) <= max(together) and sum(due) == sum(together))
starts = main.spread([1, 4, 6, 4])
check("spread: the construction plugin's three extra models never share a frame",
      max(sum(f % n == s for n, s in zip([4, 6, 4], starts[1:])) for f in range(120)) == 1)


# ---------- classify_people ----------
class FakeClassifier:
    names = {0: "not_smoking", 1: "smoking"}

    def __init__(self, p=0.9):
        self.calls, self.p = [], p

    def __call__(self, crops, imgsz):
        self.calls.append([c.shape for c in crops])
        return [[1 - self.p, self.p] for _ in crops]


image = np.zeros((540, 960, 3), np.uint8)
smoking = ModelConfig("s.pt", 320, [0, 1], {"smoking": 0.5}, crop_from="Person", crop=384)
people = [{"class_name": "Person", "bbox": [100.0 * i, 100.0, 100.0 * i + 80, 200.0 + 20 * i],
           "attributes": {"track_id": i}} for i in range(1, 12)]
tiny = {"class_name": "Person", "bbox": [0.0, 0.0, 20.0, 60.0]}
fake = FakeClassifier()
out = main.classify_people(fake, smoking, image, [*people, tiny, {"class_name": "Hardhat", "bbox": [0, 0, 500, 500]}], 2.0)
check("classify_people: everyone in one call, at most MAX_PEOPLE", len(fake.calls) == 1 and len(fake.calls[0]) == main.MAX_PEOPLE)
check("classify_people: tallest first, and who they are is kept", [d["attributes"]["track_id"] for d in out] == list(range(11, 3, -1)))
check("classify_people: under the threshold nothing is reported",
      main.classify_people(FakeClassifier(0.4), smoking, image, people, 2.0) == [])

# ---------- fall_check ----------
fall = ModelConfig("d.pt", 640, [0], {"lying": 0.25}, fall=FallSpec("person_down", "v.pt"))
verifier = FakeClassifier(0.95)
verifier.names = {0: "other", 1: "lying"}
unit = SimpleNamespace(falls={})
result = SimpleNamespace(boxes=boxes([100, 300, 300, 380, 0.5, 0], [5, 5, 9, 9, 0.9, 0]))   # the second is too small
for k in range(4):
    down = main.fall_check(unit, fall, verifier, image, result, 2.0, 100 + k * 0.2)
check("fall_check: the confirmed box is reported, the one too small to judge isn't",
      [d["bbox"] for d in down] == [[200, 600, 600, 760]] and verifier.calls[0] == [verifier.calls[0][0]])
check("fall_check: without its verifier nobody is reported down",
      not any(main.fall_check(SimpleNamespace(falls={}), fall, None, image, result, 2.0, 100 + k) for k in range(4)))

# ---------- iou, prepare ----------
check("iou: same box, apart, half", iou([0, 0, 10, 10], [0, 0, 10, 10]) == 1 and iou([0, 0, 1, 1], [5, 5, 6, 6]) == 0
      and abs(iou([0, 0, 10, 10], [0, 0, 10, 5]) - 0.5) < 1e-9 and iou([0, 0, 0, 0], [0, 0, 0, 0]) == 0)
try:
    from PIL import Image
    from ultralytics.data.augment import classify_transforms
except ImportError:
    print("(ultralytics not installed: prepare() not compared with it)")
else:
    rng, same = random.Random(0), True
    for _ in range(60):
        size = rng.choice([224, 320])
        img = np.random.default_rng(rng.random().__hash__() % 2**32).integers(
            0, 256, (rng.randint(16, 700), rng.randint(16, 700), 3), np.uint8)
        theirs = classify_transforms(size)(Image.fromarray(img[:, :, ::-1])).numpy()
        same &= np.array_equal(np.rint(theirs * 255).astype(np.uint8), prepare(img, size).transpose(2, 0, 1))
    check("prepare: exactly the pixels Ultralytics makes, any crop shape", same)

print(f"{ok}/{ok + bad} passed")
raise SystemExit(bad > 0)
