"""The detector: reads the cameras, runs the plugin's models on each frame and publishes what it sees.

One process serves every camera: the models are loaded once and take the cameras' newest frames in turn,
so a second camera costs frame rate, not memory. Each camera has its own reader thread (camera.py), frame
buffer for snapshots and clips (media.py), live view (live_view.py) and person tracker (tracker.py).
Cameras come from CAMERAS_FILE (a JSON list, config/cameras.example.json); without that file there is one
camera, set by SOURCE / CAMERA_ID / CAMERA_LOCATION as before.
"""
import os
import json
import math
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import cv2
import numpy as np
import redis

import plugin_source
from camera import Camera
from classifier import Classifier
from faces import FaceIdentifier
from live_view import LiveView
from media import MediaListener, MediaRecorder
from person_crops import cut, upper_body_box
from falls import MAX_CANDIDATES, FallWatch, pad_cut
from posture import Stillness, is_lying
from plugin_config import (DetectionConfig, PluginError, build_config, check_main_model, model_paths, model_specs,
                           test_mode_names)
from tracker import Tracker

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
PLUGINS_DIR = os.getenv("PLUGINS_DIR", "../plugins")
MODELS_DIR = os.getenv("MODELS_DIR", "../models")
# Optional: use a different main model file than the plugin names
MODEL_OVERRIDE = os.getenv("MODEL_PATH") or None
# "engine" on the Jetson: use each model's TensorRT build (construction_ppe.engine) when it exists
USE_ENGINE = os.getenv("MODEL_FORMAT", "pt").lower() == "engine"
# several cameras: a JSON list, see config/cameras.example.json. Without the file, the one camera below.
CAMERAS_FILE = os.getenv("CAMERAS_FILE", "/config/cameras.json")
SOURCE = os.getenv("SOURCE", "0")
CAMERA_SIZE = os.getenv("CAMERA_SIZE", "1920x1080")
CAMERA_DECODE = os.getenv("CAMERA_DECODE", "half")   # see camera.py
CAMERA_CONTROLS = os.getenv("CAMERA_CONTROLS") or "power_line_frequency=1"
# Frames a second asked of a USB camera. A sharp 1080p picture is a large JPEG, and in the 30 mode this camera
# sends nearly half of them cut off (17 good ones a second on the Jetson); its 60 mode gets ~40 through, at the
# price of a darker picture in dim light (jetson/README.md).
CAMERA_FPS = int(os.getenv("CAMERA_FPS") or 30)   # 50 Hz mains
CAMERA_ID = os.getenv("CAMERA_ID", "cam_01")
CAMERA_LOCATION = os.getenv("CAMERA_LOCATION") or None  # shown in the dashboard, e.g. "North gate"
PLUGIN_ID = plugin_source.FIXED_ID   # main() replaces it with the live plugin (a rule drive's, or the base one)
STREAM_KEY = "detections"
# detections waiting for the rule engine; older ones are dropped (about a minute at 30 frames a second in all)
STREAM_MAXLEN = 2000
MEDIA_DIR = os.getenv("MEDIA_DIR", "../media")
TEST_MODE = os.getenv("TEST_MODE", "false").lower() == "true"
CAMERA_ID_FORMAT = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
LOG_EVERY_S = 10.0

# Synthetic detections for test mode — simulates what the construction PPE model would produce
_WORKER = {"class_name": "Person", "confidence": 0.91, "bbox": [300.0, 120.0, 400.0, 400.0]}
SYNTHETIC_SCENARIOS = [
    [_WORKER,
     {"class_name": "Hardhat", "confidence": 0.88, "bbox": [325.0, 120.0, 375.0, 160.0]},
     {"class_name": "Safety Vest", "confidence": 0.84, "bbox": [310.0, 180.0, 390.0, 280.0]}],
    [_WORKER,
     {"class_name": "NO-Hardhat", "confidence": 0.82, "bbox": [325.0, 120.0, 375.0, 160.0]},
     {"class_name": "Safety Vest", "confidence": 0.84, "bbox": [310.0, 180.0, 390.0, 280.0]}],
    [_WORKER,
     {"class_name": "machinery", "confidence": 0.86, "bbox": [420.0, 150.0, 620.0, 400.0]}],
    [{"class_name": "Person", "confidence": 0.89, "bbox": [60.0, 200.0, 140.0, 420.0]}],  # in excavation zone
    [_WORKER, {"class_name": "Hardhat", "confidence": 0.88, "bbox": [325.0, 120.0, 375.0, 160.0]},
     {"class_name": "Safety Vest", "confidence": 0.84, "bbox": [310.0, 180.0, 390.0, 280.0]},
     {"class_name": "smoking", "confidence": 0.93, "bbox": [278.0, 98.0, 422.0, 242.0]}],  # head and upper body
    [],  # empty frame — no detections
]


SYNTHETIC_FRAME_SIZE = [640, 480]
SYNTHETIC_FPS = 2
SCENARIO_SECONDS = 5  # long enough for rules with min_duration_s (PPE needs 3 s)

# Person classifiers (crop_from): people shorter than this in the frame the model sees are skipped (same
# limit as the training crops), and at most this many people per frame are classified, tallest first.
MIN_PERSON_PX = 48
MAX_PEOPLE = 8


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def camera_settings() -> list[dict]:
    """The cameras to run: [{"id", "source", "location", "size", "decode", "controls"}, ...]."""
    default = {"id": CAMERA_ID, "source": SOURCE, "location": CAMERA_LOCATION, "size": CAMERA_SIZE,
               "decode": CAMERA_DECODE, "controls": CAMERA_CONTROLS, "fps": CAMERA_FPS}
    if not os.path.isfile(CAMERAS_FILE):
        cameras = [default]
    else:
        try:
            with open(CAMERAS_FILE) as f:
                entries = json.load(f)
        except (OSError, ValueError) as e:
            raise SystemExit(f"[CV] {CAMERAS_FILE} can't be read: {e}") from e
        if not isinstance(entries, list) or not all(isinstance(c, dict) for c in entries):
            raise SystemExit(f"[CV] {CAMERAS_FILE} must be a list of cameras, see config/cameras.example.json")
        cameras = [{**default, "location": None, **c} for c in entries if c.get("enabled", True)]
        missing = [c.get("id") for c in entries if c.get("enabled", True) and "source" not in c]
        if missing and not TEST_MODE:
            raise SystemExit(f"[CV] {CAMERAS_FILE}: no \"source\" for camera(s) {missing}")
    ids = [str(c.get("id", "")) for c in cameras]
    bad = [i for i in ids if not CAMERA_ID_FORMAT.match(i)]
    if not cameras or bad or len(set(ids)) != len(ids):
        raise SystemExit(f"[CV] Camera ids must be unique, 1-40 letters, digits, - or _ (got {ids})")
    return cameras


def detection_message(camera_id: str, frame_id: int, detections: list[dict], model_name: str, frame_size) -> dict:
    """Detection output, as defined in docs/contracts.md."""
    return {
        "timestamp": utc_now(),
        "camera_id": camera_id,
        "frame_id": frame_id,
        "plugin_id": PLUGIN_ID,
        "model": model_name,
        "frame_size": list(frame_size),
        "detections": [
            {"detection_id": f"det_{i:03d}", "class_name": d["class_name"], "confidence": d["confidence"],
             "bbox": d["bbox"], "attributes": d.get("attributes", {})}
            for i, d in enumerate(detections, 1)
        ],
    }


_redis_down_since: float | None = None


def publish(r: redis.Redis, message: dict):
    # one stream entry per frame; the whole message is JSON in the "data" field
    global _redis_down_since
    try:
        r.xadd(STREAM_KEY, {"data": json.dumps(message)}, maxlen=STREAM_MAXLEN, approximate=True)
    except (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError) as e:
        # A Redis restart must not stop detection (reopening the camera and loading the models takes
        # a while on the Jetson). Detections are live data, so the ones made meanwhile are dropped;
        # redis-py reconnects on the next frame.
        if _redis_down_since is None:
            _redis_down_since = time.monotonic()
            print(f"[CV] Redis unreachable ({e}); detection continues, results dropped until it is back", flush=True)
        return
    if _redis_down_since is not None:
        print(f"[CV] Redis is back after {time.monotonic() - _redis_down_since:.0f} s", flush=True)
        _redis_down_since = None


def synthetic_frame(camera_id: str, frame_id: int):
    """Plain test image so test mode also produces snapshots and clips."""
    w, h = SYNTHETIC_FRAME_SIZE
    img = np.full((h, w, 3), 60, np.uint8)
    # bottom-left, so it doesn't sit under the dashboard's live-view overlay at the top
    cv2.putText(img, "SYNTHETIC TEST FRAME", (20, h - 45), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (200, 200, 200), 2)
    cv2.putText(img, f"{camera_id}  frame {frame_id}  {utc_now()}", (20, h - 18), cv2.FONT_HERSHEY_SIMPLEX,
                0.5, (200, 200, 200), 1)
    return img


def log_config(cfg: DetectionConfig):
    for w in cfg.warnings:
        print(f"[CV] WARNING: {w}", flush=True)
    for m in cfg.models:
        print(f"[CV] Plugin '{cfg.plugin_id}': {os.path.basename(m.model_path)} detects {m.thresholds}", flush=True)


@dataclass
class Unit:
    """One camera and everything that belongs to it."""
    camera_id: str
    live: LiveView
    recorder: MediaRecorder
    camera: Camera | None = None        # None in test mode
    tracker: Tracker = field(default_factory=Tracker)
    stillness: dict = field(default_factory=dict)   # model path -> Stillness: people down, how long without moving
    falls: dict = field(default_factory=dict)       # fall detector model path -> FallWatch (falls.py)
    frame_id: int = 0
    seen: int = 0                       # the camera's frame counter at the last frame processed
    last: dict = field(default_factory=dict)   # model path -> its latest detections, reused on frames it skips
    logged: tuple = (0.0, None)         # when and what was last logged


def log_detections(unit: Unit, detections: list[dict]):
    """What a camera sees, logged when it changes and at most every LOG_EVERY_S (not once per frame)."""
    seen = tuple(sorted({(d.get("attributes") or {}).get("person_name") or d["class_name"] for d in detections}))
    now = time.monotonic()
    if seen != unit.logged[1] and now - unit.logged[0] >= 1 or (seen and now - unit.logged[0] >= LOG_EVERY_S):
        unit.logged = (now, seen)
        print(f"[CV] {unit.camera_id}: {', '.join(seen) or 'nothing'}", flush=True)


def run_test_mode(r: redis.Redis, plugin: dict, units: list[Unit]):
    # No model in test mode: treat the plugin's own classes as the models' classes
    cfg = build_config(plugin, test_mode_names(plugin))
    log_config(cfg)
    for unit in units:
        unit.live.set_model("synthetic")
        unit.live.set_frame_size(*SYNTHETIC_FRAME_SIZE)
    print(f"[CV] TEST MODE — synthetic detections at {SYNTHETIC_FPS} fps on {[u.camera_id for u in units]}, "
          f"each scene held for {SCENARIO_SECONDS} s", flush=True)
    per_scene = SYNTHETIC_FPS * SCENARIO_SECONDS

    while True:
        for n, unit in enumerate(units):
            # each camera starts at a different scene, so they don't all show the same thing
            scene = unit.frame_id // per_scene + n * 2
            detections = [o for o in SYNTHETIC_SCENARIOS[scene % len(SYNTHETIC_SCENARIOS)]
                          if cfg.keep(o["class_name"], o["confidence"])]
            unit.frame_id += 1
            message = detection_message(unit.camera_id, unit.frame_id, detections, "synthetic", SYNTHETIC_FRAME_SIZE)
            unit.recorder.add(unit.frame_id, synthetic_frame(unit.camera_id, unit.frame_id), message["detections"])
            publish(r, message)
            unit.live.frame_processed()
            log_detections(unit, detections)
        time.sleep(1 / SYNTHETIC_FPS)


def detect(names, cfg_model, boxes, scale: float = 1.0, frame_width: int = 0) -> list[dict]:
    """scale maps boxes from the frame the model saw back to camera pixels (see camera.py). frame_width (of the
    frame the model saw) lets a class's max_width drop boxes too wide to be real."""
    found = []
    for x1, y1, x2, y2, conf, cls in boxes.data.tolist():   # one copy from the GPU for all boxes
        name = names[int(cls)]
        width = (x2 - x1) / frame_width if frame_width else 0.0
        if cfg_model.keep(name, conf, width):
            found.append({"class_name": name, "confidence": round(conf, 3),
                          "bbox": [round(v * scale, 1) for v in (x1, y1, x2, y2)]})
    return found


def classify_people(classifier, cfg_model, frame, detections: list[dict], scale: float = 1.0) -> list[dict]:
    """Classifier with crop_from (e.g. the smoking-act model): classify each person's head and upper body,
    and report that region as a box of each class over its threshold (e.g. "smoking")."""
    h, w = frame.shape[:2]
    # the person's attributes (who they are) go onto what is found on them, e.g. the "smoking" box
    people = [([v / scale for v in d["bbox"]], d.get("attributes") or {})
              for d in detections if d["class_name"] == cfg_model.crop_from]
    people = [p for p in people if p[0][3] - p[0][1] >= MIN_PERSON_PX]
    people = sorted(people, key=lambda p: p[0][3] - p[0][1], reverse=True)[:MAX_PEOPLE]
    regions = [upper_body_box(box) for box, _ in people]
    scores = classifier([cut(frame, region, cfg_model.crop) for region in regions], cfg_model.imgsz)
    found = []
    for region, (_, attributes), probs in zip(regions, people, scores):
        x1, y1, x2, y2 = max(region[0], 0), max(region[1], 0), min(region[2], w), min(region[3], h)
        found += [{"class_name": classifier.names[i], "confidence": round(p, 3),
                   "bbox": [round(v * scale, 1) for v in (x1, y1, x2, y2)], "attributes": dict(attributes)}
                  for i, p in enumerate(probs) if cfg_model.keep(classifier.names[i], p)]
    return found


def postures(model_result, cfg_model, scale: float = 1.0) -> list[dict]:
    """Pose model ("pose": true): one "lying" box per person lying down, with how long they've been still."""
    if "lying" not in cfg_model.thresholds or model_result.keypoints is None:
        return []
    kps = model_result.keypoints.data.tolist()   # people x 17 x [x, y, confidence]
    return [{"class_name": "lying", "confidence": round(b[4], 3), "bbox": [round(v * scale, 1) for v in b[:4]]}
            for b, kp in zip(model_result.boxes.data.tolist(), kps)
            if b[4] >= cfg_model.thresholds["lying"] and is_lying(b[:4], kp)]


def fall_check(unit: Unit, cfg_model, verifier, image, result, scale: float, now: float) -> list[dict]:
    """Fall detector ("fall" in the plugin): each box it finds is cut out and shown to the lying check; FallWatch
    follows them over time and reports the people down (falls.py). Boxes are in camera pixels, like the rest."""
    watch = unit.falls.setdefault(cfg_model.model_path, FallWatch())
    spec = cfg_model.fall
    boxes = [b[:4] for b in sorted(result.boxes.data.tolist(), key=lambda b: -b[4])[:MAX_CANDIDATES]]
    lying = [False] * len(boxes)
    yes = next((i for i, n in verifier.names.items() if n == spec.verified_class), None) if verifier else None
    if yes is not None:
        patches = {i: p for i, p in enumerate(pad_cut(image, box) for box in boxes) if p is not None}
        for i, probs in zip(patches, verifier(list(patches.values()), spec.verifier_imgsz)):
            lying[i] = probs[yes] >= spec.verify_at
    candidates = [([v * scale for v in box], down) for box, down in zip(boxes, lying)]
    report = next(iter(cfg_model.thresholds))
    return [{"class_name": report, "confidence": d["share"], "bbox": [round(v, 1) for v in d["bbox"]],
             "attributes": {"fell": d["fell"], "down_s": d["down_s"], "checks": d["checks"]}}
            for d in watch.update(now, candidates)]


def add_stillness(unit: Unit, model_path: str, detections: list[dict], at: float):
    """Models with "still": true (and pose models): how long each box has stayed put, as attributes.still_s
    (the "Sleeping on site" rule waits for minutes of it)."""
    stillness = unit.stillness.setdefault(model_path, Stillness())
    for d, s in zip(detections, stillness.update([d["bbox"] for d in detections], at)):
        d["attributes"] = {**(d.get("attributes") or {}), "still_s": round(s)}


def identify_people(faces: FaceIdentifier, unit: Unit, frame, detections: list[dict], subject: str):
    """Follows each person across frames and adds who they are (attributes) once face recognition knows."""
    people = [d for d in detections if d["class_name"] == subject]
    now = time.time()
    ids, gone = unit.tracker.update([d["bbox"] for d in people], now)
    faces.forget(unit.camera_id, gone)
    for d, track_id in zip(people, ids):
        faces.observe(unit.camera_id, track_id, frame, d["bbox"], now)
        d["attributes"] = {"track_id": track_id, **faces.identity(unit.camera_id, track_id)}


def spread(every: list[int]) -> list[int]:
    """Which frame each model starts on, given how often each runs (1 = every frame), so that models that skip
    frames take turns: three extra models on the same frame made every 4th frame 4 times slower than the rest,
    and camera frames were missed meanwhile. Greedy: each model takes the start that meets the least others."""
    period = math.lcm(*every)
    load, starts = [0] * period, []
    for n in every:
        # the busiest frame it would land on, then how busy its frames are in all; the earliest start wins ties
        start = min(range(n), key=lambda s: (max(load[s::n]), sum(load[s::n])))
        starts.append(start)
        for i in range(start, period, n):
            load[i] += n > 1
    return starts


class Models:
    """The plugin's models, loaded, and what they make of one frame. Used by the live loop and by the offline
    replay (training/site_footage/replay.py), so both see exactly the same detections."""

    def __init__(self, plugin: dict, models_dir: str, model_override: str | None = None, engine: bool = False):
        from ultralytics import YOLO

        check_main_model(plugin, models_dir, model_override, engine)
        paths = model_paths(plugin, models_dir, model_override, engine)
        self.loaded = {p: Classifier(p) if spec.get("crop_from") else
                       YOLO(p, task="pose" if spec.get("pose") else "detect")
                       for p, spec in zip(paths, model_specs(plugin)) if os.path.exists(p)}   # extra models are optional
        self.cfg = build_config(plugin, [self.loaded[p].names if p in self.loaded else None for p in paths],
                                models_dir, model_override, engine)
        log_config(self.cfg)
        self.verifiers = {}   # fall detector model path -> its lying check
        for m in self.cfg.models:
            if m.fall:
                if os.path.exists(m.fall.verifier_path):
                    self.verifiers[m.model_path] = Classifier(m.fall.verifier_path)
                else:
                    print(f"[CV] Warning: {os.path.basename(m.model_path)}'s lying check {m.fall.verifier_path} is "
                          f"missing: nobody will be reported down", flush=True)
        # e.g. "construction_ppe.engine+smoking.engine" when an extra model runs too
        self.name = "+".join(os.path.basename(m.model_path) for m in self.cfg.models)
        # the people face recognition names: the class person classifiers crop, else the plugin's person class
        self.subject = next((m.crop_from for m in self.cfg.models if m.crop_from), None) or next(
            (name for name in self.cfg.models[0].thresholds if name.lower() == "person"), None)
        self.starts = spread([m.every_n_frames for m in self.cfg.models])
        self.internal = {c for m in self.cfg.models for c in m.internal}

    def run(self, unit: "Unit", image, scale: float, at: float, identify=None, prof: "Profile | None" = None) -> list[dict]:
        """Everything the plugin's models find in `image` (unit.frame_id says which models are due). `at`: the
        frame's time. identify(people) is called with the main model's detections, to say who they are."""
        t = time.perf_counter()
        detections = []
        for m, start in zip(self.cfg.models, self.starts):   # main model first, the extra models use what it found
            if (unit.frame_id - 1) % m.every_n_frames == start:
                model = self.loaded[m.model_path]
                name = os.path.splitext(os.path.basename(m.model_path))[0]
                if m.crop_from:
                    found = classify_people(model, m, image, detections, scale)
                else:
                    result = model.predict(image, conf=m.min_confidence, classes=m.class_ids, imgsz=m.imgsz,
                                           verbose=False)[0]
                    if m.fall:
                        found = fall_check(unit, m, self.verifiers.get(m.model_path), image, result, scale, at)
                    elif m.pose:
                        found = postures(result, m, scale)
                    else:
                        found = detect(model.names, m, result.boxes, scale, image.shape[1])
                    if m.pose or m.still or m.fall:
                        add_stillness(unit, m.model_path, found, at)
                    if prof:
                        prof.speed(name, result.speed)
                unit.last[m.model_path] = found
                if prof:
                    t = prof.add(name, t)
                if identify and m is self.cfg.models[0]:
                    identify(found)
                    if prof:
                        t = prof.add("faces", t)
            detections += unit.last.get(m.model_path, [])
        for m in self.cfg.models:   # where the upright people are, every frame: a fall seen happening (falls.py)
            if m.fall:
                unit.falls.setdefault(m.model_path, FallWatch()).note_people(
                    at, [d["bbox"] for d in detections if d["class_name"] == m.fall.upright_class])
        return [d for d in detections if d["class_name"] not in self.internal]


class Profile:
    """CV_PROFILE=1: every 10 s, how many frames the cameras delivered and the detector handled, and the average
    milliseconds of each stage per handled frame. Off by default (costs almost nothing either way)."""
    def __init__(self, units: list[Unit]):
        self.on = os.getenv("CV_PROFILE", "") not in ("", "0", "false")
        self.units, self.ms, self.handled = units, {}, 0
        self.start, self.seen = time.monotonic(), {}

    def add(self, stage: str, since: float) -> float:
        now = time.perf_counter()
        if self.on:
            self.ms[stage] = self.ms.get(stage, 0.0) + (now - since) * 1000
        return now

    def speed(self, name: str, speed: dict):
        """Ultralytics' own split of a predict call: preprocess, inference, postprocess (ms)."""
        if self.on:
            for k, v in speed.items():
                key = f"{name}.{k[:3]}"
                self.ms[key] = self.ms.get(key, 0.0) + (v or 0.0)

    def frame(self):
        if not self.on:
            return
        self.handled += 1
        now = time.monotonic()
        if now - self.start < 10:
            return
        dt = now - self.start
        arrived = {u.camera_id: (u.camera.count - self.seen.get(u.camera_id, 0)) / dt for u in self.units}
        self.seen = {u.camera_id: u.camera.count for u in self.units}
        stages = "  ".join(f"{k} {v / self.handled:.1f}" for k, v in self.ms.items())
        stages += "  | waited in camera " + ", ".join(f"{u.camera.wait_ms:.0f}" for u in self.units)
        stages += "  picture age at publish " + ", ".join(f"{u.live.age_ms:.0f}" for u in self.units)
        print(f"[CV] profile: camera {', '.join(f'{k} {v:.1f}' for k, v in arrived.items())} fps, "
              f"handled {self.handled / dt:.1f} fps | ms/frame: {stages}", flush=True)
        self.ms, self.handled, self.start = {}, 0, now


def run_live_mode(r: redis.Redis, plugin: dict, units: list[Unit], settings: list[dict], faces: FaceIdentifier):
    models = Models(plugin, MODELS_DIR, MODEL_OVERRIDE, USE_ENGINE)
    new_frame = threading.Event()   # set by any camera: one loop waits on all of them
    for unit, c in zip(units, settings):
        unit.camera = Camera(c["source"], c["size"], fps=int(c.get("fps") or CAMERA_FPS), decode=c["decode"],
                             controls=c["controls"] or "", wake=new_frame)
        unit.live.set_model(models.name)
    print(f"[CV] LIVE MODE — cameras={[(u.camera_id, u.camera.name) for u in units]}  "
          f"models={[m.model_path for m in models.cfg.models]}", flush=True)

    prof = Profile(units)
    while units:
        new_frame.clear()
        busy = False
        for unit in list(units):
            frame = unit.camera.poll(unit.seen)
            if frame is None:
                if unit.camera.ended:
                    print(f"[CV] {unit.camera_id}: the video has ended", flush=True)
                    units.remove(unit)
                continue
            busy = True
            unit.seen = frame.n
            unit.frame_id += 1
            unit.live.set_frame_size(*unit.camera.frame_size)
            identify = models.subject and (
                lambda found, unit=unit, frame=frame: identify_people(faces, unit, frame, found, models.subject))
            detections = models.run(unit, frame.image, frame.scale, frame.at or time.time(), identify, prof)

            t = time.perf_counter()
            message = detection_message(unit.camera_id, unit.frame_id, detections, models.name, unit.camera.frame_size)
            unit.recorder.add(unit.frame_id, frame.image, message["detections"], 1 / frame.scale, frame.at)
            t = prof.add("recorder", t)
            publish(r, message)
            unit.live.frame_processed()
            log_detections(unit, detections)
            prof.add("publish", t)
            prof.frame()
        if not busy:
            new_frame.wait(timeout=1)


def live_plugin(r) -> str:
    """The plugin to run (plugin_source.py). In drive mode the loader's word in Redis decides; if Redis can't be
    asked right now, the base plugin runs (no rules) and the watcher below corrects it."""
    try:
        return plugin_source.active_id(r.get(plugin_source.STATUS_KEY))
    except redis.exceptions.RedisError:
        return plugin_source.active_id(None)


def follow_plugin(r, running: str):
    """Ends the process when another plugin should run (a rule drive went in or came out): Docker starts the
    detector again, and it loads that plugin and its models. Simple, and nothing of the old plugin stays loaded."""
    def watch():
        while True:
            time.sleep(1)
            try:
                wanted = plugin_source.active_id(r.get(plugin_source.STATUS_KEY))
            except redis.exceptions.RedisError:
                continue   # no word is not a change
            if wanted != running:
                print(f"[CV] The live plugin is now '{wanted}' (was '{running}'): restarting to load it", flush=True)
                os._exit(0)
    if plugin_source.SOURCE == "drive":
        threading.Thread(target=watch, daemon=True, name="plugin-watch").start()


def relist_cameras(r, detector_id: str, camera_ids: list[str]) -> list[str]:
    """The console lists the cameras in the Redis set "cameras". A camera taken out of the configuration (e.g. a
    test webcam) would otherwise stay listed as offline for good, and two listed cameras put the console on
    1-a-second stills. So drop the ones this detector listed last time and no longer has; other detectors sharing
    this Redis (DETECTOR_ID) keep theirs. A configured camera that is unplugged stays listed (offline).
    Returns the cameras dropped. `r` must decode responses."""
    mine = f"cameras:detector:{detector_id}"
    current = set(camera_ids)
    gone = set(r.smembers(mine)) - current
    with r.pipeline() as pipe:
        if gone:
            pipe.srem("cameras", *gone)
        pipe.delete(mine)
        pipe.sadd(mine, *current)
        pipe.sadd("cameras", *current)
        pipe.execute()
    return sorted(gone)


def main():
    global PLUGIN_ID, MODELS_DIR
    r = redis.from_url(REDIS_URL, decode_responses=True)
    PLUGIN_ID = live_plugin(r)
    plugin = plugin_source.load(PLUGIN_ID)
    if plugin is None:
        if plugin_source.from_drive(PLUGIN_ID):   # the drive came out between the loader's word and this read
            print(f"[CV] Plugin '{PLUGIN_ID}' is not in the slot any more, starting again", flush=True)
            time.sleep(2)
            raise SystemExit(0)
        raise SystemExit(f"[CV] Plugin '{PLUGIN_ID}' not found in {plugin_source.PLUGINS_DIR}")
    MODELS_DIR = plugin_source.models_dir(PLUGIN_ID, MODELS_DIR)
    print(f"[CV] Plugin: {plugin.get('name', PLUGIN_ID)} ({PLUGIN_ID})"
          + (" from a rule drive" if plugin_source.from_drive(PLUGIN_ID) else ""), flush=True)
    follow_plugin(r, PLUGIN_ID)
    settings = camera_settings()
    gone = relist_cameras(r, os.getenv("DETECTOR_ID") or settings[0]["id"], [c["id"] for c in settings])
    if gone:
        print(f"[CV] No longer listed (not in the camera settings any more): {', '.join(gone)}", flush=True)

    units = []
    for c in settings:
        live = LiveView(REDIS_URL, c["id"], PLUGIN_ID, "test" if TEST_MODE else "live", c.get("location"))
        units.append(Unit(c["id"], live, MediaRecorder(MEDIA_DIR, c["id"], live_view=live)))
    MediaListener(REDIS_URL, {u.camera_id: u.recorder for u in units}, MEDIA_DIR,
                  os.getenv("DETECTOR_ID") or units[0].camera_id).start()
    # in test mode too: the console's People page still learns how each enrolled photo did
    faces = FaceIdentifier(REDIS_URL)
    print(f"[CV] Face recognition: {faces.status}", flush=True)

    try:
        if TEST_MODE:
            run_test_mode(r, plugin, units)
        else:
            run_live_mode(r, plugin, units, settings, faces)
    except PluginError as e:
        raise SystemExit(f"[CV] Invalid plugin: {e}")


if __name__ == "__main__":
    main()
