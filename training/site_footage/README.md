# Site footage, 6 December 2026: labels, fine-tune, system test, presentation video

Run from the repo root with the `yoloenv` Python. Data goes to `data/site_footage_2026-12-06/` and results to
`outputs/` (both git-ignored). iPhone clips are 4K HDR (HLG), so they are tone-mapped to 1080p SDR first.
ffmpeg needs `zscale` + `tonemap` (the static build from `pip install imageio-ffmpeg` has them; point `FFMPEG=` at it).

    # 1. 1080p SDR copies (originals untouched)
    ls ~/Desktop/videos/*.MOV | xargs -P4 -I{} training/site_footage/proxy.sh {} data/site_footage_2026-12-06
    # 2. people tracked (yolo11m-pose, 10 fps) + PPE drafts (current model), a frame every 0.5 s
    python training/site_footage/pass1.py
    # 3. per-person hard hat / vest decision (track vote; box from the frame, a nearby frame, or keypoints)
    python training/site_footage/pass2.py
    # 4. numbered crop sheets for checking by eye -> corrections_test.json / corrections_train.json
    python training/site_footage/review_sheets.py
    # 5. final YOLO set (split by scene; IMG_1101 and IMG_1070 left out; val = IMG_1073)
    REVIEW_DIR=training/site_footage python training/site_footage/build_dataset.py
    # 6. fine-tune: public CSS train + site train x3; val = CSS valid + site val
    python training/train.py data/site_mix_2026-12-06/data.yaml --name site_ft_s_960 \
        --model models/construction_ppe.pt --epochs 25 --imgsz 960 --batch 8 --patience 10
    python training/eval.py <weights> data/site_footage_2026-12-06/yolo/data.yaml --imgsz 960 --name <name>
    # 7. whole system offline (same detector functions + RuleEngine; zone rules off: placeholder polygons)
    cd cv_pipeline && python ../training/site_footage/replay.py ../data/site_footage_2026-12-06/proxy/IMG_1077.mp4 out.json [--model ...]
    # 8. presentation video (Instrument Serif + Inter Tight TTFs in outputs/presentation_video/fonts/)
    python training/site_footage/render.py training/site_footage/edit.json outputs/presentation_video/video_noaudio.mp4
    python training/site_footage/audio.py outputs/presentation_video/video_noaudio.mp4 outputs/presentation_video/SiteSentry_graduation_video.mp4

`data/site_mix_2026-12-06/data.yaml`: train = `data/construction-site-safety/train/images` + a txt list of the site
train images repeated 3 times; val = CSS `valid/images` + site `images/val`; test = site `images/test`.

## Results (2026-12-06)
Site test: 139 frames from scenes never trained on, 315 people checked by hand. `models/construction_ppe.pt` vs
`outputs/runs/site_ft_s_960/weights/best.pt` (epoch 2, picked on validation), imgsz 960:

| class | n | recall before -> after | mAP50 before -> after |
|---|---|---|---|
| NO-Hardhat | 70 | 0.39 -> 0.59 | 0.45 -> 0.65 |
| NO-Safety Vest | 94 | 0.62 -> 0.65 | 0.69 -> 0.74 |
| Hardhat | 245 | 0.81 -> 0.94 | 0.90 -> 0.96 |
| Safety Vest | 218 | 0.82 -> 0.93 | 0.82 -> 0.89 |
| Person | 315 | 0.84 -> 0.94 | 0.91 -> 0.97 |

Machinery test boxes were not hand-checked (loose old-model drafts), so machinery is left out of these numbers.
Public CSS test: mAP50 0.848 -> 0.829 (small drops on vests, cones, vehicles; hard hats, people, machinery unchanged).

Whole-system replay: false alarms on clips where nobody breaks a rule 12 -> 3; IMG_1099 (helmets carried) missed ->
caught. Still wrong with the new model: "no hard hat" twice at the excavator, "no vest" on IMG_1099 and on the man
lying in IMG_1082, person down on the foundations (IMG_1100, person-down model), vaping in the stairwell (smoking
model), near-machinery in IMG_1073 and IMG_1105.
