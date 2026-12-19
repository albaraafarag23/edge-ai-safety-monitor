#!/bin/sh
# Build yolo_cuda.
#   Jetson (JetPack 6, TensorRT installed system-wide):  ./build.sh
#   Laptop (TensorRT 10.3 from pip, headers in third_party/trt_include, see README.md):
#     L=~/trtenv/lib/python3.10/site-packages/tensorrt_libs
#     TRT_ROOT=$L TRT_LINK=$PWD/third_party/trt_lib TRT_INCLUDE=third_party/trt_include \
#       NVCC=/usr/local/cuda-12.2/bin/nvcc ARCH=sm_89 ./build.sh
set -e
cd "$(dirname "$0")"
NVCC=${NVCC:-/usr/local/cuda/bin/nvcc}
ARCH=${ARCH:-sm_87}
INC="-I. -Ithird_party"
LIBS="-lnvinfer -lnvonnxparser"
if [ -n "$TRT_ROOT" ]; then INC="$INC -I$TRT_INCLUDE"; LIBS="-L$TRT_LINK -Xlinker -rpath=$TRT_ROOT $LIBS"; fi
g++ -O3 -c $INC stb_impl.cpp -o stb_impl.o
$NVCC -O3 -std=c++17 -arch=$ARCH $INC yolo_cuda.cu stb_impl.o -o yolo_cuda $LIBS
echo "built ./yolo_cuda"
