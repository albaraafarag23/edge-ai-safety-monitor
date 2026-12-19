# CUDA C detection vs PyTorch (Jetson and laptop)

The supervisor asked for one last comparison: run the dataset on the Jetson with **CUDA C**, not PyTorch.
`yolo_cuda.cu` is a C++/CUDA program that runs the trained detector over a folder of images, with every per-image
step on the GPU:

| Step | Where it runs | Code |
|---|---|---|
| Read + decode the JPEG | CPU | stb_image (`stb_impl.cpp`) |
| Resize/pad to 640x640, RGB, /255, HWC→CHW | GPU | our CUDA C `letterbox_kernel` |
| The YOLO11n network (FP16) | GPU | TensorRT 10.3 (NVIDIA's CUDA C++ inference library) |
| Best class per anchor, confidence filter, box corners | GPU | our CUDA C `decode_kernel` |
| Sort candidates by score | GPU | CUDA Thrust |
| Pairwise overlap (IoU) between candidates, 64x64 tiles | GPU | our CUDA C `nms_mask_kernel` |
| Greedy keep/suppress (NMS), stop at 300 boxes | GPU | our CUDA C `nms_sweep_kernel` |
| Boxes back to image pixels | GPU | our CUDA C `gather_kernel` |

Only the final ≤300 boxes are copied back to the CPU. Settings match Ultralytics predict (confidence 0.001, IoU 0.7,
max 300 boxes, one class per box) so the two implementations can be scored the same way.

## What was compared (2026-12-19)

- Model: the YOLO11n trained in the training-time benchmark (`outputs/bench_train/runs/detect/bench_runs/laptop_full/
  weights/best.pt`, 100 epochs, 640), copied to `models/bench_yolo11n.pt`; the **same weights** on both machines.
- Data: Construction Site Safety **test split, 82 images (760 labelled objects)**, all 640x640.
- Timing: 10 warm-up images, then 3 passes over the 82 images (246 timed images); FP16 in both implementations;
  on the Jetson the live detector (`app-cv_pipeline-1`) was paused during each run and restarted after.
- Accuracy: `score.py` scores both outputs with the Ultralytics matching rules and `ap_per_class`.
  Check: the CUDA C output scores mAP50 0.739, Ultralytics' own `model.val(split='test')` gives 0.737.

## Results

Milliseconds per image (mean), preprocess + network + postprocess (JPEG decoding listed separately):

| Machine | Implementation | Pre | Network | Post | **Total** | **FPS** | mAP50 | mAP50-95 |
|---|---|---|---|---|---|---|---|---|
| Jetson Orin Nano (25 W) | Python + PyTorch 2.10 | 1.79 | 30.50 | 4.53 | **36.83** | **27** | 0.739 | 0.441 |
| Jetson Orin Nano (25 W) | **CUDA C + TensorRT** | 0.75 | 5.59 | 0.54 | **6.88** | **145** | 0.739 | 0.441 |
| Laptop RTX 4060 | Python + PyTorch 2.11 | 1.10 | 5.51 | 0.92 | **7.54** | **133** | 0.739 | 0.441 |
| Laptop RTX 4060 | **CUDA C + TensorRT** | 0.20 | 1.23 | 0.16 | **1.59** | **628** | 0.740 | 0.442 |

- Jetson: CUDA C is **5.4x faster** than PyTorch (36.8 → 6.9 ms). Laptop: **4.7x** (7.5 → 1.6 ms).
- With CUDA C, the Jetson (6.9 ms) is slightly faster than the laptop running PyTorch (7.5 ms).
- Accuracy is the same (mAP50 0.739-0.740 in all four runs): the speed-up costs no accuracy.
- Where the time went on the Jetson: network 30.5 → 5.6 ms (TensorRT), pre 1.8 → 0.75 ms and post 4.5 → 0.54 ms
  (our kernels; the post step is 8x faster because the box filtering stays on the GPU).
- JPEG decoding is on the CPU in both and not in the totals: stb_image 8.2 ms on the Jetson vs OpenCV's libjpeg-turbo
  4.1 ms. In the live system the camera frames are decoded separately, so this does not affect the detector.

Raw numbers: `results/<machine>/out_<impl>/timing.json`, `results/accuracy.json`, predictions in `.../preds/`.

## Reproduce

```sh
# laptop: export the model once
~/yoloenv/bin/python -c "from ultralytics import YOLO; YOLO('models/bench_yolo11n.pt').export(format='onnx', imgsz=640, opset=17, simplify=True)"
# Jetson (~/sitesentry/cudac): build, make the engine (~7 min), run
./build.sh
./yolo_cuda build models/bench_yolo11n.onnx models/bench_yolo11n_jetson.engine
./yolo_cuda run models/bench_yolo11n_jetson.engine test_list.txt out_cuda_c
docker run --rm --runtime nvidia --ipc host -v $HOME/sitesentry:$HOME/sitesentry -w $HOME/sitesentry/cudac \
  ultralytics/ultralytics:latest-jetson-jetpack6 python3 run_pytorch.py models/bench_yolo11n.pt test_list.txt out_pytorch
# laptop: TensorRT 10.3 from pip (python3 -m venv ~/trtenv && ~/trtenv/bin/pip install tensorrt-cu12==10.3.0),
# headers from github.com/NVIDIA/TensorRT v10.3.0 include/ + onnx-tensorrt release/10.3-GA NvOnnxParser.h
# in third_party/trt_include; build command in build.sh; then the same build/run commands and
~/yoloenv/bin/python run_pytorch.py models/bench_yolo11n.pt test_list_laptop.txt results/laptop/out_pytorch
# score
~/yoloenv/bin/python score.py ../data/construction-site-safety/test/images ../data/construction-site-safety/test/labels results/*/out_*/preds
```
