#!/bin/sh
# Build LOOM C engine + GPU benchmark. GPU path needs: clang++ (CUDA frontend),
# llc (nvptx64), ptxas -- no nvcc required. Configure CUDA_PATH to a toolkit
# prefix containing bin/ptxas, include/, lib/libcudart.so, nvvm/libdevice/.
set -e
cd "$(dirname "$0")/.."
gcc -O3 -march=native -Wall -o core/loom_bench core/loom_bench.c
g++ -O2 -Wall -o core/gpu_bench core/gpu_bench.cpp -ldl
# auto-locate ptxas / CUDA prefix if not provided
if [ -z "$PTXAS" ]; then
  for cand in "$(command -v ptxas 2>/dev/null)" "$HOME"/.local/lib/python*/site-packages/nvidia/cuda_nvcc/bin/ptxas /usr/local/cuda/bin/ptxas /opt/cuda/bin/ptxas /tmp/opencode/cudakit/bin/ptxas; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then PTXAS="$cand"; break; fi
  done
fi
if [ -z "$CUDA_PATH" ]; then
  for cand in /tmp/opencode/cudakit /usr/local/cuda /opt/cuda; do
    if [ -d "$cand/include" ]; then CUDA_PATH="$cand"; break; fi
  done
fi
if [ -n "$PTXAS" ] && [ -n "$CUDA_PATH" ]; then
  echo "GPU build: PTXAS=$PTXAS CUDA_PATH=$CUDA_PATH"
  clang++ -x cuda --cuda-gpu-arch=sm_75 --cuda-path="${CUDA_PATH:?set CUDA_PATH}" \
    --cuda-device-only -S -emit-llvm core/gpu_kernel.cu -o core/gpu_kernel.ll
  llc -march=nvptx64 -mcpu=sm_75 core/gpu_kernel.ll -o core/gpu_kernel.ptx
  "$PTXAS" -arch=sm_75 core/gpu_kernel.ptx -o core/gpu_kernel.cubin
  echo "built core/gpu_kernel.cubin"
else
  echo "NOTE: skipping GPU cubin rebuild (PTXAS/CUDA_PATH unset); keeping existing core/gpu_kernel.cubin"
fi
echo "built core/loom_bench core/gpu_bench"
