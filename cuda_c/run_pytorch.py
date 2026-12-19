"""PyTorch baseline for the CUDA C comparison: same images, same settings, same output format as yolo_cuda.

    python run_pytorch.py <best.pt> <image_list.txt> <out_dir> [--passes 3] [--warmup 10] [--fp32]

Writes <out_dir>/preds/<stem>.txt (cls conf x1 y1 x2 y2) and <out_dir>/timing.json. Times per image come from
Ultralytics' own split (preprocess / inference / postprocess, GPU-synchronised); JPEG decoding (cv2.imread) is
timed separately, as in yolo_cuda.
"""
import argparse, json, os, platform, statistics, time

import cv2
import torch
from ultralytics import YOLO, __version__ as ul_version

ap = argparse.ArgumentParser()
ap.add_argument("weights"); ap.add_argument("images"); ap.add_argument("out")
ap.add_argument("--passes", type=int, default=3); ap.add_argument("--warmup", type=int, default=10)
ap.add_argument("--fp32", action="store_true")
a = ap.parse_args()

paths = [l.strip() for l in open(a.images) if l.strip()]
os.makedirs(os.path.join(a.out, "preds"), exist_ok=True)
model = YOLO(a.weights)
kw = dict(imgsz=640, conf=0.001, iou=0.7, max_det=300, half=not a.fp32, device=0, verbose=False)

rec = {k: [] for k in ("decode_jpeg_cpu", "preprocess", "inference", "postprocess", "total_pre_infer_post")}
for r in range(a.warmup + a.passes * len(paths)):
    measured = r >= a.warmup
    i = (r - a.warmup) % len(paths) if measured else r % len(paths)
    t = time.perf_counter()
    img = cv2.imread(paths[i])
    dec = (time.perf_counter() - t) * 1000
    res = model.predict(img, **kw)[0]
    if not measured:
        continue
    s = res.speed
    rec["decode_jpeg_cpu"].append(dec)
    rec["preprocess"].append(s["preprocess"]); rec["inference"].append(s["inference"])
    rec["postprocess"].append(s["postprocess"])
    rec["total_pre_infer_post"].append(s["preprocess"] + s["inference"] + s["postprocess"])
    if r - a.warmup < len(paths):
        stem = os.path.splitext(os.path.basename(paths[i]))[0]
        b = res.boxes
        with open(os.path.join(a.out, "preds", stem + ".txt"), "w") as f:
            for c, p, (x1, y1, x2, y2) in zip(b.cls.tolist(), b.conf.tolist(), b.xyxy.tolist()):
                f.write(f"{int(c)} {p:.6f} {x1:.2f} {y1:.2f} {x2:.2f} {y2:.2f}\n")

out = {"implementation": f"Python + PyTorch {torch.__version__} (Ultralytics {ul_version}), "
                         f"{'FP32' if a.fp32 else 'FP16'}",
       "gpu": torch.cuda.get_device_name(0), "cuda_runtime": torch.version.cuda, "weights": a.weights,
       "images": len(paths), "passes": a.passes, "warmup": a.warmup, "unit": "ms per image",
       "python": platform.python_version()}
for k, v in rec.items():
    out[k] = {"mean": round(statistics.mean(v), 3), "median": round(statistics.median(v), 3)}
json.dump(out, open(os.path.join(a.out, "timing.json"), "w"), indent=1)
t = out["total_pre_infer_post"]["mean"]
print(f"{len(paths)} images x {a.passes} passes on {out['gpu']}: pre {out['preprocess']['mean']:.2f}  "
      f"infer {out['inference']['mean']:.2f}  post {out['postprocess']['mean']:.2f}  = {t:.2f} ms/image "
      f"({1000 / t:.0f} FPS); jpeg decode {out['decode_jpeg_cpu']['mean']:.2f}")
