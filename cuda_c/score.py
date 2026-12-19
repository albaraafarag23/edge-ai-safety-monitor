"""Score prediction folders against YOLO labels, the same way Ultralytics validation does.

    python score.py <images_dir> <labels_dir> <preds_dir> [<preds_dir> ...] [--json out.json]

Each preds_dir holds <stem>.txt files with "cls conf x1 y1 x2 y2" in pixels (from yolo_cuda or run_pytorch.py).
Matching per IoU threshold 0.50:0.95 follows ultralytics BaseValidator.match_predictions; AP comes from
ultralytics.utils.metrics.ap_per_class, so the numbers are comparable with model.val().
"""
import argparse, glob, json, os

import numpy as np
from PIL import Image
from ultralytics.utils.metrics import ap_per_class

IOUV = np.linspace(0.5, 0.95, 10)


def box_iou(a, b):
    lt = np.maximum(a[:, None, :2], b[None, :, :2])
    rb = np.minimum(a[:, None, 2:], b[None, :, 2:])
    inter = np.clip(rb - lt, 0, None).prod(2)
    area_a = (a[:, 2:] - a[:, :2]).prod(1)
    area_b = (b[:, 2:] - b[:, :2]).prod(1)
    return inter / (area_a[:, None] + area_b[None, :] - inter + 1e-9)


def match(pred_cls, true_cls, iou):
    correct = np.zeros((len(pred_cls), len(IOUV)), dtype=bool)
    iou = iou * (true_cls[:, None] == pred_cls[None, :])
    for i, t in enumerate(IOUV):
        m = np.array(np.nonzero(iou >= t)).T  # (label, pred)
        if m.shape[0]:
            if m.shape[0] > 1:
                m = m[iou[m[:, 0], m[:, 1]].argsort()[::-1]]
                m = m[np.unique(m[:, 1], return_index=True)[1]]
                m = m[np.unique(m[:, 0], return_index=True)[1]]
            correct[m[:, 1], i] = True
    return correct


def load_labels(lbl_path, w, h):
    if not os.path.exists(lbl_path) or os.path.getsize(lbl_path) == 0:
        return np.zeros(0, int), np.zeros((0, 4))
    a = np.loadtxt(lbl_path, ndmin=2)
    c, xywh = a[:, 0].astype(int), a[:, 1:5] * [w, h, w, h]
    xyxy = np.concatenate([xywh[:, :2] - xywh[:, 2:] / 2, xywh[:, :2] + xywh[:, 2:] / 2], 1)
    return c, xyxy


def score(images_dir, labels_dir, preds_dir):
    stats = {"tp": [], "conf": [], "pred_cls": [], "target_cls": []}
    for img in sorted(glob.glob(os.path.join(images_dir, "*"))):
        stem = os.path.splitext(os.path.basename(img))[0]
        w, h = Image.open(img).size
        tcls, tbox = load_labels(os.path.join(labels_dir, stem + ".txt"), w, h)
        pf = os.path.join(preds_dir, stem + ".txt")
        p = np.loadtxt(pf, ndmin=2) if os.path.exists(pf) and os.path.getsize(pf) else np.zeros((0, 6))
        pcls, conf, pbox = p[:, 0].astype(int), p[:, 1], p[:, 2:6]
        tp = match(pcls, tcls, box_iou(tbox, pbox)) if len(tcls) and len(pcls) else \
            np.zeros((len(pcls), len(IOUV)), dtype=bool)
        stats["tp"].append(tp); stats["conf"].append(conf)
        stats["pred_cls"].append(pcls); stats["target_cls"].append(tcls)
    s = {k: np.concatenate(v) for k, v in stats.items()}
    r = ap_per_class(s["tp"], s["conf"], s["pred_cls"], s["target_cls"])
    p, rc, ap = r[2], r[3], r[5]
    return {"precision": round(float(p.mean()), 4), "recall": round(float(rc.mean()), 4),
            "mAP50": round(float(ap[:, 0].mean()), 4), "mAP50_95": round(float(ap.mean()), 4),
            "predictions": int(len(s["conf"])), "labels": int(len(s["target_cls"]))}


if __name__ == "__main__":
    ap_ = argparse.ArgumentParser()
    ap_.add_argument("images"); ap_.add_argument("labels"); ap_.add_argument("preds", nargs="+")
    ap_.add_argument("--json")
    a = ap_.parse_args()
    out = {}
    for d in a.preds:
        out[d] = score(a.images, a.labels, d)
        print(f"{d}: {out[d]}")
    if a.json:
        json.dump(out, open(a.json, "w"), indent=1)
