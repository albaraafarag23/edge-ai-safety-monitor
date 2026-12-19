// yolo_cuda.cu: YOLO11 detection over a folder of images, written in CUDA C/C++.
//
// The whole per-image pipeline runs on the GPU in our own CUDA kernels; only the neural network
// itself is executed by TensorRT (NVIDIA's C++ inference library):
//
//   JPEG file --(CPU: stb_image decode)--> RGB bytes
//     --> letterbox_kernel   resize + pad to 640x640, RGB float CHW, /255         (our CUDA C)
//     --> TensorRT engine    YOLO11 network, FP16                                  (TensorRT C++)
//     --> decode_kernel      best class per anchor, confidence filter, xywh->xyxy  (our CUDA C)
//     --> thrust sort        candidates by score, descending                       (CUDA Thrust)
//     --> nms_mask_kernel    pairwise IoU between candidates, 64x64 tiles          (our CUDA C)
//     --> nms_sweep_kernel   greedy keep/suppress, stops at max_det                (our CUDA C)
//     --> gather_kernel      kept boxes back to original image pixels             (our CUDA C)
//
// Settings match Ultralytics predict: conf 0.001, IoU 0.7, max_det 300, one class per box.
//
// Usage:
//   yolo_cuda build <model.onnx> <model.engine> [--fp32]
//   yolo_cuda run   <model.engine> <image_list.txt> <out_dir> [--passes 3] [--warmup 10]
//
// "run" writes <out_dir>/preds/<image stem>.txt (cls conf x1 y1 x2 y2 in pixels) and <out_dir>/timing.json.

#include <NvInfer.h>
#include <NvOnnxParser.h>
#include <cuda_runtime.h>
#include <thrust/device_ptr.h>
#include <thrust/execution_policy.h>
#include <thrust/functional.h>
#include <thrust/sequence.h>
#include <thrust/sort.h>

#include "stb_image.h"  // implementation compiled by g++ in stb_impl.cpp (NEON/SSE code)

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <memory>
#include <numeric>
#include <string>
#include <sys/stat.h>
#include <vector>

#define CK(x)                                                                                    \
    do {                                                                                         \
        cudaError_t e_ = (x);                                                                    \
        if (e_ != cudaSuccess) {                                                                 \
            fprintf(stderr, "CUDA error %s at %s:%d\n", cudaGetErrorString(e_), __FILE__, __LINE__); \
            exit(1);                                                                             \
        }                                                                                        \
    } while (0)

static const float CONF_THR = 0.001f;
static const float IOU_THR = 0.7f;
static const int MAX_DET = 300;
static const float PAD_VALUE = 114.f / 255.f;

struct Det {
    float x1, y1, x2, y2, score;
    int cls;
};

class Logger : public nvinfer1::ILogger {
    void log(Severity s, const char* msg) noexcept override {
        if (s <= Severity::kWARNING) fprintf(stderr, "[TensorRT] %s\n", msg);
    }
} gLogger;

// ---------------------------------------------------------------- kernels

// One thread per output pixel. Bilinear resize (OpenCV INTER_LINEAR pixel-centre convention) into the
// letterboxed area, grey (114) padding around it. Output is planar RGB float in [0,1], as the model expects.
__global__ void letterbox_kernel(const unsigned char* __restrict__ src, int sw, int sh, float* __restrict__ dst,
                                 int dw, int dh, int nw, int nh, int left, int top) {
    int x = blockIdx.x * blockDim.x + threadIdx.x;
    int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= dw || y >= dh) return;
    float rgb[3] = {PAD_VALUE, PAD_VALUE, PAD_VALUE};
    int ux = x - left, uy = y - top;
    if (ux >= 0 && ux < nw && uy >= 0 && uy < nh) {
        float fx = fmaxf((ux + 0.5f) * ((float)sw / nw) - 0.5f, 0.f);
        float fy = fmaxf((uy + 0.5f) * ((float)sh / nh) - 0.5f, 0.f);
        int x0 = min((int)fx, sw - 1), y0 = min((int)fy, sh - 1);
        int x1 = min(x0 + 1, sw - 1), y1 = min(y0 + 1, sh - 1);
        float ax = fx - x0, ay = fy - y0;
        for (int c = 0; c < 3; c++) {
            float p00 = src[(y0 * sw + x0) * 3 + c], p01 = src[(y0 * sw + x1) * 3 + c];
            float p10 = src[(y1 * sw + x0) * 3 + c], p11 = src[(y1 * sw + x1) * 3 + c];
            float top_ = p00 + ax * (p01 - p00), bot = p10 + ax * (p11 - p10);
            rgb[c] = (top_ + ay * (bot - top_)) / 255.f;
        }
    }
    int plane = dw * dh;
    dst[y * dw + x] = rgb[0];
    dst[plane + y * dw + x] = rgb[1];
    dst[2 * plane + y * dw + x] = rgb[2];
}

// One thread per anchor. The network output is [4 + nc, na]: cx, cy, w, h, then one score per class.
__global__ void decode_kernel(const float* __restrict__ out, int na, int nc, float conf, Det* cand,
                              float* scores, int* count, int maxc) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= na) return;
    float best = out[4 * na + i];
    int bc = 0;
    for (int c = 1; c < nc; c++) {
        float v = out[(4 + c) * na + i];
        if (v > best) { best = v; bc = c; }
    }
    if (best <= conf) return;
    int k = atomicAdd(count, 1);
    if (k >= maxc) return;
    float cx = out[i], cy = out[na + i], w = out[2 * na + i], h = out[3 * na + i];
    cand[k] = {cx - w * 0.5f, cy - h * 0.5f, cx + w * 0.5f, cy + h * 0.5f, best, bc};
    scores[k] = best;
}

__device__ inline float iou(const Det& a, const Det& b) {
    float iw = fmaxf(fminf(a.x2, b.x2) - fmaxf(a.x1, b.x1), 0.f);
    float ih = fmaxf(fminf(a.y2, b.y2) - fmaxf(a.y1, b.y1), 0.f);
    float inter = iw * ih;
    float ua = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter;
    return inter / ua;
}

// Grid of 64x64 tiles over the score-sorted candidates. Bit j of mask[i][col] is set when candidate
// col*64+j (lower score) overlaps candidate i of the same class by more than the IoU threshold.
__global__ void nms_mask_kernel(const Det* __restrict__ cand, const int* __restrict__ order, int n, float thr,
                                unsigned long long* mask, int col_blocks) {
    int row = blockIdx.y, col = blockIdx.x;
    if (col < row) return;  // only lower-scored boxes can be suppressed
    int rows = min(n - row * 64, 64), cols = min(n - col * 64, 64);
    __shared__ Det tile[64];
    int t = threadIdx.x;
    if (t < cols) tile[t] = cand[order[col * 64 + t]];
    __syncthreads();
    if (t >= rows) return;
    int i = row * 64 + t;
    Det me = cand[order[i]];
    unsigned long long bits = 0;
    for (int j = (row == col) ? t + 1 : 0; j < cols; j++)
        if (tile[j].cls == me.cls && iou(me, tile[j]) > thr) bits |= 1ULL << j;
    mask[(size_t)i * col_blocks + col] = bits;
}

// One block walks the sorted candidates in order (greedy NMS): a box survives unless an earlier
// survivor removed it; each survivor ORs its row of the mask into the shared "removed" bitset.
__global__ void nms_sweep_kernel(const unsigned long long* __restrict__ mask, int n, int col_blocks, int max_det,
                                 int* keep, int* nkeep) {
    extern __shared__ unsigned long long removed[];
    __shared__ int cnt;
    for (int w = threadIdx.x; w < col_blocks; w += blockDim.x) removed[w] = 0;
    if (threadIdx.x == 0) cnt = 0;
    __syncthreads();
    for (int i = 0; i < n; i++) {
        bool gone = (removed[i >> 6] >> (i & 63)) & 1ULL;
        __syncthreads();
        if (!gone) {
            for (int w = (i >> 6) + threadIdx.x; w < col_blocks; w += blockDim.x)
                removed[w] |= mask[(size_t)i * col_blocks + w];
            if (threadIdx.x == 0) keep[cnt++] = i;
        }
        __syncthreads();
        if (cnt >= max_det) break;
    }
    if (threadIdx.x == 0) *nkeep = cnt;
}

// Kept boxes: undo the letterbox (subtract padding, divide by scale) and clip to the image.
__global__ void gather_kernel(const Det* __restrict__ cand, const int* __restrict__ order,
                              const int* __restrict__ keep, const int* __restrict__ nkeep, Det* out, float gain,
                              float padx, float pady, int w, int h) {
    int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k >= *nkeep) return;
    Det d = cand[order[keep[k]]];
    d.x1 = fminf(fmaxf((d.x1 - padx) / gain, 0.f), (float)w);
    d.x2 = fminf(fmaxf((d.x2 - padx) / gain, 0.f), (float)w);
    d.y1 = fminf(fmaxf((d.y1 - pady) / gain, 0.f), (float)h);
    d.y2 = fminf(fmaxf((d.y2 - pady) / gain, 0.f), (float)h);
    out[k] = d;
}

// ---------------------------------------------------------------- helpers

static std::vector<char> read_file(const std::string& p) {
    std::ifstream f(p, std::ios::binary);
    if (!f) { fprintf(stderr, "cannot open %s\n", p.c_str()); exit(1); }
    return std::vector<char>((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
}

static double ms_since(std::chrono::steady_clock::time_point t) {
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t).count();
}

static std::string stem(const std::string& p) {
    size_t s = p.find_last_of('/');
    std::string b = (s == std::string::npos) ? p : p.substr(s + 1);
    size_t d = b.find_last_of('.');
    return d == std::string::npos ? b : b.substr(0, d);
}

struct Stats {
    std::vector<double> v;
    double mean() const { return std::accumulate(v.begin(), v.end(), 0.0) / std::max<size_t>(v.size(), 1); }
    double median() const {
        std::vector<double> s = v;
        std::sort(s.begin(), s.end());
        return s.empty() ? 0 : s[s.size() / 2];
    }
};

// ---------------------------------------------------------------- build

static int build(const char* onnx, const char* engine_path, bool fp16) {
    using namespace nvinfer1;
    std::unique_ptr<IBuilder> builder(createInferBuilder(gLogger));
    std::unique_ptr<INetworkDefinition> net(builder->createNetworkV2(0));
    std::unique_ptr<nvonnxparser::IParser> parser(nvonnxparser::createParser(*net, gLogger));
    if (!parser->parseFromFile(onnx, (int)ILogger::Severity::kWARNING)) { fprintf(stderr, "ONNX parse failed\n"); return 1; }
    std::unique_ptr<IBuilderConfig> cfg(builder->createBuilderConfig());
    cfg->setMemoryPoolLimit(MemoryPoolType::kWORKSPACE, 1ULL << 30);
    if (fp16) cfg->setFlag(BuilderFlag::kFP16);
    auto t = std::chrono::steady_clock::now();
    std::unique_ptr<IHostMemory> plan(builder->buildSerializedNetwork(*net, *cfg));
    if (!plan) { fprintf(stderr, "engine build failed\n"); return 1; }
    std::ofstream(engine_path, std::ios::binary).write((const char*)plan->data(), plan->size());
    printf("built %s (%s) in %.1f s, %.1f MB\n", engine_path, fp16 ? "FP16" : "FP32", ms_since(t) / 1000,
           plan->size() / 1e6);
    return 0;
}

// ---------------------------------------------------------------- run

static int run(const char* engine_path, const char* list_path, const std::string& out_dir, int passes, int warmup) {
    using namespace nvinfer1;
    std::vector<std::string> images;
    {
        std::ifstream f(list_path);
        for (std::string l; std::getline(f, l);)
            if (!l.empty()) images.push_back(l);
    }
    if (images.empty()) { fprintf(stderr, "no images in %s\n", list_path); return 1; }
    for (size_t i = 1; i <= out_dir.size(); i++)  // mkdir -p out_dir
        if (i == out_dir.size() || out_dir[i] == '/') mkdir(out_dir.substr(0, i).c_str(), 0755);
    mkdir((out_dir + "/preds").c_str(), 0755);

    std::vector<char> blob = read_file(engine_path);
    std::unique_ptr<IRuntime> runtime(createInferRuntime(gLogger));
    std::unique_ptr<ICudaEngine> engine(runtime->deserializeCudaEngine(blob.data(), blob.size()));
    std::unique_ptr<IExecutionContext> ctx(engine->createExecutionContext());
    const char *in_name = nullptr, *out_name = nullptr;
    for (int i = 0; i < engine->getNbIOTensors(); i++) {
        const char* n = engine->getIOTensorName(i);
        (engine->getTensorIOMode(n) == TensorIOMode::kINPUT ? in_name : out_name) = n;
    }
    Dims din = engine->getTensorShape(in_name), dout = engine->getTensorShape(out_name);
    const int IH = din.d[2], IW = din.d[3], NO = dout.d[1], NA = dout.d[2], NC = NO - 4;
    const int COLB = (NA + 63) / 64;
    printf("engine: input %dx%d, output %dx%d (%d classes)\n", IW, IH, NO, NA, NC);

    cudaStream_t st;
    CK(cudaStreamCreate(&st));
    float *d_in, *d_out, *d_scores;
    Det *d_cand, *d_dets;
    int *d_count, *d_order, *d_keep, *d_nkeep;
    unsigned long long* d_mask;
    unsigned char* d_img;
    size_t img_cap = 4096 * 4096 * 3;
    CK(cudaMalloc(&d_in, 3 * IH * IW * sizeof(float)));
    CK(cudaMalloc(&d_out, (size_t)NO * NA * sizeof(float)));
    CK(cudaMalloc(&d_scores, NA * sizeof(float)));
    CK(cudaMalloc(&d_cand, NA * sizeof(Det)));
    CK(cudaMalloc(&d_dets, MAX_DET * sizeof(Det)));
    CK(cudaMalloc(&d_count, sizeof(int)));
    CK(cudaMalloc(&d_order, NA * sizeof(int)));
    CK(cudaMalloc(&d_keep, MAX_DET * sizeof(int)));
    CK(cudaMalloc(&d_nkeep, sizeof(int)));
    CK(cudaMalloc(&d_mask, (size_t)NA * COLB * sizeof(unsigned long long)));
    CK(cudaMalloc(&d_img, img_cap));
    ctx->setTensorAddress(in_name, d_in);
    ctx->setTensorAddress(out_name, d_out);
    std::vector<Det> dets(MAX_DET);

    Stats t_decode, t_pre, t_infer, t_post, t_total, n_cand;
    int total_runs = warmup + passes * (int)images.size();
    for (int r = 0; r < total_runs; r++) {
        bool measured = r >= warmup;
        int idx = measured ? (r - warmup) % images.size() : r % images.size();
        bool write = measured && (r - warmup) < (int)images.size();
        const std::string& path = images[idx];

        // 1. read + decode the JPEG on the CPU
        auto t0 = std::chrono::steady_clock::now();
        int w, h, ch;
        unsigned char* px = stbi_load(path.c_str(), &w, &h, &ch, 3);
        if (!px) { fprintf(stderr, "cannot decode %s\n", path.c_str()); return 1; }
        double a = ms_since(t0);

        // 2. copy to the GPU, letterbox + normalise
        auto t1 = std::chrono::steady_clock::now();
        float gain = std::min((float)IH / h, (float)IW / w);
        int nw = (int)std::lround(w * gain), nh = (int)std::lround(h * gain);
        float dw = (IW - nw) / 2.f, dh = (IH - nh) / 2.f;
        int left = (int)std::lround(dw - 0.1f), top = (int)std::lround(dh - 0.1f);
        CK(cudaMemcpyAsync(d_img, px, (size_t)w * h * 3, cudaMemcpyHostToDevice, st));
        dim3 blk(16, 16), grd((IW + 15) / 16, (IH + 15) / 16);
        letterbox_kernel<<<grd, blk, 0, st>>>(d_img, w, h, d_in, IW, IH, nw, nh, left, top);
        CK(cudaStreamSynchronize(st));
        double b = ms_since(t1);
        stbi_image_free(px);

        // 3. the network (TensorRT)
        auto t2 = std::chrono::steady_clock::now();
        if (!ctx->enqueueV3(st)) { fprintf(stderr, "enqueue failed\n"); return 1; }
        CK(cudaStreamSynchronize(st));
        double c = ms_since(t2);

        // 4. decode + sort + NMS + scale back, all on the GPU; only the kept boxes come back
        auto t3 = std::chrono::steady_clock::now();
        CK(cudaMemsetAsync(d_count, 0, sizeof(int), st));
        decode_kernel<<<(NA + 255) / 256, 256, 0, st>>>(d_out, NA, NC, CONF_THR, d_cand, d_scores, d_count, NA);
        int n = 0;
        CK(cudaMemcpyAsync(&n, d_count, sizeof(int), cudaMemcpyDeviceToHost, st));
        CK(cudaStreamSynchronize(st));
        n = std::min(n, NA);
        int nk = 0;
        if (n > 0) {
            thrust::sequence(thrust::cuda::par.on(st), thrust::device_pointer_cast(d_order),
                             thrust::device_pointer_cast(d_order) + n);
            thrust::sort_by_key(thrust::cuda::par.on(st), thrust::device_pointer_cast(d_scores),
                                thrust::device_pointer_cast(d_scores) + n, thrust::device_pointer_cast(d_order),
                                thrust::greater<float>());
            int cb = (n + 63) / 64;
            nms_mask_kernel<<<dim3(cb, cb), 64, 0, st>>>(d_cand, d_order, n, IOU_THR, d_mask, cb);
            nms_sweep_kernel<<<1, 256, cb * sizeof(unsigned long long), st>>>(d_mask, n, cb, MAX_DET, d_keep, d_nkeep);
            gather_kernel<<<(MAX_DET + 127) / 128, 128, 0, st>>>(d_cand, d_order, d_keep, d_nkeep, d_dets, gain,
                                                                 (float)left, (float)top, w, h);
            CK(cudaMemcpyAsync(&nk, d_nkeep, sizeof(int), cudaMemcpyDeviceToHost, st));
            CK(cudaStreamSynchronize(st));
            if (nk > 0) CK(cudaMemcpyAsync(dets.data(), d_dets, nk * sizeof(Det), cudaMemcpyDeviceToHost, st));
            CK(cudaStreamSynchronize(st));
        }
        double d = ms_since(t3);
        CK(cudaGetLastError());

        if (measured) {
            t_decode.v.push_back(a); t_pre.v.push_back(b); t_infer.v.push_back(c); t_post.v.push_back(d);
            t_total.v.push_back(b + c + d); n_cand.v.push_back(n);
        }
        if (write) {
            FILE* f = fopen((out_dir + "/preds/" + stem(path) + ".txt").c_str(), "w");
            for (int k = 0; k < nk; k++)
                fprintf(f, "%d %.6f %.2f %.2f %.2f %.2f\n", dets[k].cls, dets[k].score, dets[k].x1, dets[k].y1,
                        dets[k].x2, dets[k].y2);
            fclose(f);
        }
    }

    cudaDeviceProp prop;
    CK(cudaGetDeviceProperties(&prop, 0));
    int rt = 0;
    cudaRuntimeGetVersion(&rt);
    FILE* f = fopen((out_dir + "/timing.json").c_str(), "w");
    auto st_json = [&](const char* k, const Stats& s, bool last = false) {
        fprintf(f, "  \"%s\": {\"mean\": %.3f, \"median\": %.3f}%s\n", k, s.mean(), s.median(), last ? "" : ",");
    };
    fprintf(f, "{\n  \"implementation\": \"CUDA C++ (own kernels) + TensorRT %d.%d.%d\",\n", NV_TENSORRT_MAJOR,
            NV_TENSORRT_MINOR, NV_TENSORRT_PATCH);
    fprintf(f, "  \"gpu\": \"%s\",\n  \"cuda_runtime\": %d,\n  \"engine\": \"%s\",\n", prop.name, rt, engine_path);
    fprintf(f, "  \"images\": %zu,\n  \"passes\": %d,\n  \"warmup\": %d,\n", images.size(), passes, warmup);
    fprintf(f, "  \"unit\": \"ms per image\",\n");
    st_json("decode_jpeg_cpu", t_decode);
    st_json("preprocess", t_pre);
    st_json("inference", t_infer);
    st_json("postprocess", t_post);
    st_json("total_pre_infer_post", t_total);
    fprintf(f, "  \"candidates_per_image\": {\"mean\": %.1f}\n}\n", n_cand.mean());
    fclose(f);
    printf("%zu images x %d passes on %s: pre %.2f  infer %.2f  post %.2f  = %.2f ms/image (%.0f FPS); jpeg decode %.2f\n",
           images.size(), passes, prop.name, t_pre.mean(), t_infer.mean(), t_post.mean(), t_total.mean(),
           1000.0 / t_total.mean(), t_decode.mean());
    return 0;
}

int main(int argc, char** argv) {
    if (argc >= 4 && !strcmp(argv[1], "build")) {
        bool fp16 = !(argc >= 5 && !strcmp(argv[4], "--fp32"));
        return build(argv[2], argv[3], fp16);
    }
    if (argc >= 5 && !strcmp(argv[1], "run")) {
        int passes = 3, warmup = 10;
        for (int i = 5; i + 1 < argc; i++) {
            if (!strcmp(argv[i], "--passes")) passes = atoi(argv[i + 1]);
            if (!strcmp(argv[i], "--warmup")) warmup = atoi(argv[i + 1]);
        }
        return run(argv[2], argv[3], argv[4], passes, warmup);
    }
    fprintf(stderr,
            "usage:\n  %s build <model.onnx> <model.engine> [--fp32]\n"
            "  %s run <model.engine> <image_list.txt> <out_dir> [--passes 3] [--warmup 10]\n",
            argv[0], argv[0]);
    return 2;
}
