/* LOOM GPU kernels: lockstep lattice walks (grid-stride, one thread/query).
 * Compiled to PTX/cubin via clang + ptxas (no nvcc available):
 *   clang++ -x cuda --cuda-gpu-arch=sm_75 -ptx core/gpu_kernel.cu -o core/gpu_kernel.ptx
 *   <ptxas> -arch=sm_75 core/gpu_kernel.ptx -o core/gpu_kernel.cubin
 */
typedef unsigned int u32;
typedef int i32;
typedef unsigned long long u64;

__device__ __forceinline__ u64 sm64dev(u64 x) {
    x += 0x9E3779B97F4A7C15ULL;
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
    x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
    return x ^ (x >> 31);
}

extern "C" __global__ void radix_walk(const i32* __restrict__ ch, const i32* __restrict__ vals,
                           const unsigned char* __restrict__ leaf,
                           const u32* __restrict__ qk, i32* __restrict__ qo,
                           int root, int levels, int nq) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    int stride = gridDim.x * blockDim.x;
    for (; i < nq; i += stride) {
        u32 key = qk[i];
        i32 node = root;
        for (int level = 0; level < levels; level++) {
            if (leaf[node]) break;
            int shift = 4 * (levels - level - 1);
            node = ch[node * 16 + (int)((key >> shift) & 15u)];
        }
        qo[i] = vals[node];
    }
}

extern "C" __global__ void binary_walk(const i32* __restrict__ L, const i32* __restrict__ R,
                            const i32* __restrict__ vals, const unsigned char* __restrict__ leaf,
                            const u32* __restrict__ qk, i32* __restrict__ qo,
                            int root, int depth, int nq) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    int stride = gridDim.x * blockDim.x;
    for (; i < nq; i += stride) {
        u32 key = qk[i];
        i32 node = root;
        for (int level = 0; level < depth; level++) {
            if (leaf[node]) break;
            node = ((key >> (depth - 1 - level)) & 1u) ? R[node] : L[node];
        }
        qo[i] = vals[node];
    }
}

extern "C" __global__ void sorted_search(const u32* __restrict__ keys, const i32* __restrict__ vals,
                              const u32* __restrict__ qk, i32* __restrict__ qo,
                              int nkeys, int nq) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    int stride = gridDim.x * blockDim.x;
    for (; i < nq; i += stride) {
        u32 key = qk[i];
        int lo = 0, hi = nkeys;
        while (lo < hi) { int mid = (lo + hi) >> 1; if (keys[mid] < key) lo = mid + 1; else hi = mid; }
        qo[i] = vals[lo];
    }
}

extern "C" __global__ void mphf_lookup(const u32* __restrict__ seeds, const u32* __restrict__ masks,
                            const u64* __restrict__ off, const i32* __restrict__ svals,
                            const u32* __restrict__ qk, i32* __restrict__ qo,
                            int depth, int nq) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    int stride = gridDim.x * blockDim.x;
    for (; i < nq; i += stride) {
        u32 key = qk[i];
        u64 h = sm64dev((u64)key);
        u32 b = (u32)(h >> (64 - depth));
        u32 s = (u32)(sm64dev((u64)key + (u64)seeds[b] * 0xD1B54A32D192ED03ULL + 1ULL) & masks[b]);
        qo[i] = svals[off[b] + s];
    }
}
