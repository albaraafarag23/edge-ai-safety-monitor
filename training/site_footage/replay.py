"""Offline replay of the live detector + rule engine on video files: the detector's own code (cv_pipeline/main.py
Models), fed every frame of the clip. Rules that need a zone polygon run without zones ("zone" rules are left out:
their polygons are placeholders until the camera is mounted).

    python training/site_footage/replay.py <out folder> <video> [<video> ...] [--model models/x.pt] [--plugin construction_safety]
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "cv_pipeline"), str(ROOT / "event_engine")]
os.environ.setdefault("TEST_MODE", "false")

import cv2  # noqa: E402

import main as detector  # noqa: E402
from plugin_config import load_plugin  # noqa: E402
from rules import RuleEngine  # noqa: E402

T0 = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)


def replay(models, plugin: dict, video: Path) -> dict:
    rules = [r for r in plugin["rules"] if r["type"] != "zone"]
    engine = RuleEngine({plugin["plugin_id"]: {**plugin, "rules": rules}}, site_tz="Africa/Cairo")
    unit = detector.Unit(video.stem, live=None, recorder=None)
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    frames, incidents = [], []
    while True:
        ok, full = cap.read()
        if not ok:
            break
        h, w = full.shape[:2]
        image = cv2.resize(full, (w // 2, h // 2), interpolation=cv2.INTER_AREA)   # as the camera's half-size decode
        n, now = unit.frame_id, unit.frame_id / fps
        unit.frame_id += 1
        detections = models.run(unit, image, 2.0, now)
        event = {"timestamp": (T0 + timedelta(seconds=now)).isoformat(), "camera_id": "cam_01", "frame_id": n,
                 "plugin_id": plugin["plugin_id"], "frame_size": [w, h], "detections": detections}
        incidents += [{"frame": n, "t": round(now, 2), "rule": i["metadata"]["rule_id"], "severity": i["severity"]}
                      for i in engine.process(event)]
        frames.append({"n": n, "t": round(now, 3), "dets": detections})
    return {"video": str(video), "fps": fps, "model": models.name, "frames": frames, "incidents": incidents}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("videos", type=Path, nargs="+")
    ap.add_argument("--model", default=None, help="use this main model instead of the plugin's")
    ap.add_argument("--plugin", default="construction_safety")
    args = ap.parse_args()
    plugin = load_plugin(str(ROOT / "plugins"), args.plugin)
    models = detector.Models(plugin, str(ROOT / "models"), args.model)
    args.out.mkdir(parents=True, exist_ok=True)
    for video in args.videos:
        result = replay(models, plugin, video)
        (args.out / f"{video.stem}.json").write_text(json.dumps(result))
        print(video.name, len(result["frames"]), "frames", [(i["rule"], i["t"]) for i in result["incidents"]], flush=True)


if __name__ == "__main__":
    main()
