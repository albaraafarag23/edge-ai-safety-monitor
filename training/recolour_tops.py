"""More clothing colours for "no vest": copies of photos with the tops of people WITHOUT a vest recoloured.

Why: on the site footage of 2026-12-06 the detector took a plain pink sweatshirt for a safety vest, because nearly
everybody without a vest in the training photos wears dark or grey. Labels don't change: a sweatshirt of any colour
is not a vest. People wearing a vest are never touched. Only for training photos, or for a separate stress test.

    python training/recolour_tops.py <images folder or txt list> <out folder> [--seed 0]

Writes <out>/images and <out>/labels (photos are only read, never changed).
"""
import argparse
import random
from pathlib import Path

import cv2
import numpy as np
from ultralytics import YOLO

NO_VEST, VEST = 4, 7   # class ids of the construction set
MIN_SIDE = 14          # px: smaller tops carry no colour worth learning


def boxes_of(label: Path, w: int, h: int):
    for line in label.read_text().splitlines():
        v = line.split()
        if len(v) == 5:
            c, x, y, bw, bh = int(v[0]), *map(float, v[1:])
            yield c, [int((x - bw / 2) * w), int((y - bh / 2) * h), int((x + bw / 2) * w), int((y + bh / 2) * h)]


def recolour(img, mask, rng):
    """Paints the masked cloth one random colour and keeps its folds and shadows."""
    colour = np.uint8([[[rng.randrange(180), rng.randrange(70, 256), rng.randrange(90, 246)]]])
    target = cv2.cvtColor(cv2.cvtColor(colour, cv2.COLOR_HSV2BGR), cv2.COLOR_BGR2LAB)[0, 0].astype(np.float32)
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    light = lab[..., 0]
    folds = light - np.median(light[mask > 0.5])
    new = np.stack([target[0] + folds * rng.uniform(0.7, 1.2), np.full_like(light, target[1]),
                    np.full_like(light, target[2])], -1)
    out = lab * (1 - mask[..., None]) + new * mask[..., None]
    return cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    files = (sorted(set(map(Path, args.src.read_text().split("\n"))) - {Path("")}) if args.src.suffix == ".txt"
             else sorted(p for p in args.src.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png")))
    for d in ("images", "labels"):
        (args.out / d).mkdir(parents=True)
    segment, rng, tops, saved = YOLO("yolo11s-seg.pt"), random.Random(args.seed), 0, 0
    for f in files:
        # ".../images/..." -> ".../labels/...", as Ultralytics finds them
        label = Path("/labels/".join(str(f).rsplit("/images/", 1))).with_suffix(".txt")
        if not label.exists() or not any(line.startswith(f"{NO_VEST} ") for line in label.read_text().splitlines()):
            continue
        img = cv2.imread(str(f))
        h, w = img.shape[:2]
        found = list(boxes_of(label, w, h))
        people = segment.predict(img, classes=[0], conf=0.3, imgsz=640, retina_masks=True, verbose=False)[0].masks
        if people is None:
            continue
        silhouettes, painted = people.data.cpu().numpy() > 0.5, 0
        vests = np.zeros((h, w), bool)
        for c, (x1, y1, x2, y2) in found:
            if c == VEST:
                vests[max(0, y1):y2, max(0, x1):x2] = True
        for c, (x1, y1, x2, y2) in found:
            x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
            if c != NO_VEST or min(x2 - x1, y2 - y1) < MIN_SIDE:
                continue
            inside = [s[y1:y2, x1:x2].mean() for s in silhouettes]
            best = int(np.argmax(inside))
            if inside[best] < 0.35:
                continue
            top = np.zeros((h, w), bool)
            top[y1:y2, x1:x2] = silhouettes[best][y1:y2, x1:x2]
            top &= ~vests
            if top.sum() < 100:
                continue
            soft = cv2.GaussianBlur(top.astype(np.float32), (0, 0), max(1.0, (x2 - x1) / 60)) * top
            img, painted = recolour(img, soft, rng), painted + 1
        if painted:
            name = f"recol_{f.stem}"
            cv2.imwrite(str(args.out / "images" / f"{name}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 93])
            (args.out / "labels" / f"{name}.txt").write_text(label.read_text())
            tops, saved = tops + painted, saved + 1
    print(f"{saved} photos, {tops} tops recoloured, in {args.out}")


if __name__ == "__main__":
    main()
