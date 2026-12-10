/* LOOM GPU benchmark host (driver API via dlopen, no CUDA toolkit needed).
 * Reads raw arrays dumped by core/loom_bench.c --dump=<prefix> and times
 * the lockstep-walk kernels in core/gpu_kernel.cubin.
 * Build: g++ -O2 -o core/gpu_bench core/gpu_bench.cpp -ldl
 * Run:   ./core/gpu_bench --dir /tmp/opencode/gpudump --cubin core/gpu_kernel.cubin
 */
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <dlfcn.h>
#include <time.h>

typedef int CUresult;
typedef void* CUdeviceptr;
typedef void* CUcontext;
typedef void* CUmodule;
typedef void* CUfunction;
static CUresult (*p_cuInit)(unsigned);
static CUresult (*p_cuDeviceGet)(int*, int);
static CUresult (*p_cuCtxCreate)(CUcontext*, unsigned, int);
static CUresult (*p_cuModuleLoad)(CUmodule*, const char*);
static CUresult (*p_cuModuleGetFunction)(CUfunction*, CUmodule, const char*);
static CUresult (*p_cuMemAlloc)(CUdeviceptr*, size_t);
static CUresult (*p_cuMemFree)(CUdeviceptr);
static CUresult (*p_cuMemcpyHtoD)(CUdeviceptr, const void*, size_t);
static CUresult (*p_cuMemcpyDtoH)(void*, CUdeviceptr, size_t);
static CUresult (*p_cuLaunchKernel)(CUfunction, unsigned, unsigned, unsigned, unsigned, unsigned, unsigned, unsigned, void*, void**, void**);
static CUresult (*p_cuCtxSynchronize)(void);
static CUresult (*p_cuGetErrorString)(CUresult, const char**);

static void ck(CUresult r, const char* what) {
    if (r != 0) { const char* s = "?"; p_cuGetErrorString(r, &s); fprintf(stderr, "CUDA error %d (%s) at %s\n", r, s, what); exit(1); }
}
static double now_s() { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return ts.tv_sec + ts.tv_nsec * 1e-9; }

static void* read_file(const char* path, size_t* out_bytes) {
    FILE* f = fopen(path, "rb");
    if (!f) { fprintf(stderr, "cannot open %s\n", path); exit(1); }
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    void* buf = malloc(n ? n : 1);
    if (fread(buf, 1, n, f) != (size_t)n) { fprintf(stderr, "short read %s\n", path); exit(1); }
    fclose(f); *out_bytes = (size_t)n; return buf;
}
static CUdeviceptr upload(const void* h, size_t bytes) {
    CUdeviceptr d = nullptr; ck(p_cuMemAlloc(&d, bytes), "alloc"); ck(p_cuMemcpyHtoD(d, h, bytes), "htoD"); return d;
}
static void path_of(char* buf, size_t cap, const char* dir, const char* name) { snprintf(buf, cap, "%s/%s", dir, name); }

int main(int argc, char** argv) {
    const char* dir = nullptr; const char* cubin = "core/gpu_kernel.cubin";
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--dir") && i + 1 < argc) dir = argv[++i];
        else if (!strcmp(argv[i], "--cubin") && i + 1 < argc) cubin = argv[++i];
    }
    if (!dir) { fprintf(stderr, "need --dir\n"); return 1; }
    void* lib = dlopen("/usr/lib/libcuda.so.1", RTLD_NOW);
    if (!lib) lib = dlopen("libcuda.so.1", RTLD_NOW);
    if (!lib) { fprintf(stderr, "libcuda not found: %s\n", dlerror()); return 1; }
    #define SYM(n) p_##n = (decltype(p_##n))dlsym(lib, #n); if (!p_##n) { fprintf(stderr, "missing %s\n", #n); return 1; }
    SYM(cuInit); SYM(cuDeviceGet); SYM(cuCtxCreate); SYM(cuModuleLoad); SYM(cuModuleGetFunction);
    SYM(cuMemAlloc); SYM(cuMemFree); SYM(cuMemcpyHtoD); SYM(cuMemcpyDtoH); SYM(cuLaunchKernel);
    SYM(cuCtxSynchronize); SYM(cuGetErrorString);
    ck(p_cuInit(0), "init");
    int dev = 0; ck(p_cuDeviceGet(&dev, 0), "device");
    CUcontext ctx; ck(p_cuCtxCreate(&ctx, 0, dev), "ctx");
    CUmodule mod; ck(p_cuModuleLoad(&mod, cubin), "module load");
    CUfunction k_radix, k_binary, k_sorted, k_mphf;
    ck(p_cuModuleGetFunction(&k_radix, mod, "radix_walk"), "radix_walk");
    ck(p_cuModuleGetFunction(&k_binary, mod, "binary_walk"), "binary_walk");
    ck(p_cuModuleGetFunction(&k_sorted, mod, "sorted_search"), "sorted_search");
    ck(p_cuModuleGetFunction(&k_mphf, mod, "mphf_lookup"), "mphf_lookup");

    /* meta */
    char mp[1024]; path_of(mp, sizeof mp, dir, "meta.txt");
    FILE* mf = fopen(mp, "r"); if (!mf) { fprintf(stderr, "no meta.txt in %s\n", dir); return 1; }
    long facts = 0, nq = 0, bin_nodes = 0, rad_nodes = 0, bin_root = 0, rad_root = 0, mphf_depth = 0, mphf_nb = 0, key_depth = 20;
    char line[256];
    while (fgets(line, sizeof line, mf)) {
        long v; char k[64];
        if (sscanf(line, "%63[^=]=%ld", k, &v) != 2) continue;
        if (!strcmp(k, "facts")) facts = v;
        else if (!strcmp(k, "queries")) nq = v;
        else if (!strcmp(k, "binary_nodes")) bin_nodes = v;
        else if (!strcmp(k, "radix_nodes")) rad_nodes = v;
        else if (!strcmp(k, "binary_root")) bin_root = v;
        else if (!strcmp(k, "radix_root")) rad_root = v;
        else if (!strcmp(k, "mphf_depth")) mphf_depth = v;
        else if (!strcmp(k, "mphf_buckets")) mphf_nb = v;
        else if (!strcmp(k, "key_depth")) key_depth = v;
    }
    fclose(mf);
    if (!facts || !nq) { fprintf(stderr, "bad meta\n"); return 1; }

    size_t bL, bR, bV, bLeaf, rCh, rV, rLeaf, sK, sV, mSeed, mMask, mOff, mSval, qK, qV;
    char pbuf[1024];
    auto rd = [&](const char* name, size_t* n) { path_of(pbuf, sizeof pbuf, dir, name); return read_file(pbuf, n); };
    void *h_binL = rd("binL.i32", &bL), *h_binR = rd("binR.i32", &bR), *h_binV = rd("binV.i32", &bV), *h_binLeaf = rd("binLeaf.u8", &bLeaf);
    void *h_radCh = rd("radCh.i32", &rCh), *h_radV = rd("radV.i32", &rV), *h_radLeaf = rd("radLeaf.u8", &rLeaf);
    void *h_sortedK = rd("sortedK.u32", &sK), *h_sortedV = rd("sortedV.i32", &sV);
    void *h_mSeed = rd("mphfSeeds.u32", &mSeed), *h_mMask = rd("mphfMasks.u32", &mMask), *h_mOff = rd("mphfOff.u64", &mOff), *h_mSval = rd("mphfSvals.i32", &mSval);
    void *h_qk = rd("qk.u32", &qK), *h_qv = rd("qv.i32", &qV);
    (void)bL; (void)bR; (void)bV; (void)bLeaf; (void)rCh; (void)rV; (void)rLeaf; (void)sK; (void)sV; (void)mSeed; (void)mMask; (void)mOff; (void)mSval; (void)qK; (void)qV;

    CUdeviceptr d_binL = upload(h_binL, (size_t)bin_nodes * 4), d_binR = upload(h_binR, (size_t)bin_nodes * 4);
    CUdeviceptr d_binV = upload(h_binV, (size_t)bin_nodes * 4), d_binLeaf = upload(h_binLeaf, (size_t)bin_nodes);
    CUdeviceptr d_radCh = upload(h_radCh, (size_t)rad_nodes * 64), d_radV = upload(h_radV, (size_t)rad_nodes * 4), d_radLeaf = upload(h_radLeaf, (size_t)rad_nodes);
    CUdeviceptr d_sortedK = upload(h_sortedK, (size_t)facts * 4), d_sortedV = upload(h_sortedV, (size_t)facts * 4);
    CUdeviceptr d_mSeed = upload(h_mSeed, (size_t)mphf_nb * 4), d_mMask = upload(h_mMask, (size_t)mphf_nb * 4);
    CUdeviceptr d_mOff = upload(h_mOff, (size_t)(mphf_nb + 1) * 8), d_mSval = upload(h_mSval, mSval);
    CUdeviceptr d_qk = upload(h_qk, (size_t)nq * 4);
    CUdeviceptr d_qo = nullptr; ck(p_cuMemAlloc(&d_qo, (size_t)nq * 4), "qo alloc");

    int32_t* h_qo = (int32_t*)malloc((size_t)nq * 4);
    int32_t* h_gold = (int32_t*)h_qv;

    unsigned threads = 256;
    unsigned blocks = (unsigned)((nq + threads - 1) / threads); if (blocks > 4096) blocks = 4096;

    auto run = [&](const char* name, CUfunction fn, void** params, int kind) {
        /* correctness on this launch */
        ck(p_cuLaunchKernel(fn, blocks, 1, 1, threads, 1, 1, 0, nullptr, params, nullptr), name);
        ck(p_cuCtxSynchronize(), "sync");
        ck(p_cuMemcpyDtoH(h_qo, d_qo, (size_t)nq * 4), "dtoh");
        long bad = 0; for (long i = 0; i < nq; i++) if (h_qo[i] != h_gold[i]) bad++;
        printf("gpu_%s_errors=%ld\n", name, bad);
        /* timing: warmup done; best of 10 */
        double best = 1e30;
        for (int r = 0; r < 10; r++) {
            double t0 = now_s();
            ck(p_cuLaunchKernel(fn, blocks, 1, 1, threads, 1, 1, 0, nullptr, params, nullptr), name);
            ck(p_cuCtxSynchronize(), "sync");
            double dt = now_s() - t0; if (dt < best) best = dt;
        }
        printf("gpu_%s_seconds_per_%ld_queries=%.4f\ngpu_%s_ns_per_query=%.1f\ngpu_%s_queries_per_second=%.0f\n",
               name, nq, best, name, best * 1e9 / nq, name, nq / best);
        (void)kind;
    };

    {   /* radix */
        int root = (int)rad_root, levels = (int)(key_depth / 4), n = (int)nq;
        void* ps[] = {&d_radCh, &d_radV, &d_radLeaf, &d_qk, &d_qo, &root, &levels, &n};
        run("radix", k_radix, ps, 1);
    }
    {   /* binary */
        int root = (int)bin_root, depth = (int)key_depth, n = (int)nq;
        void* ps[] = {&d_binL, &d_binR, &d_binV, &d_binLeaf, &d_qk, &d_qo, &root, &depth, &n};
        run("binary", k_binary, ps, 0);
    }
    {   /* sorted */
        int nk = (int)facts, n = (int)nq;
        void* ps[] = {&d_sortedK, &d_sortedV, &d_qk, &d_qo, &nk, &n};
        run("sorted", k_sorted, ps, 4);
    }
    {   /* mphf */
        int depth = (int)mphf_depth, n = (int)nq;
        void* ps[] = {&d_mSeed, &d_mMask, &d_mOff, &d_mSval, &d_qk, &d_qo, &depth, &n};
        run("mphf", k_mphf, ps, 2);
    }
    printf("gpu_facts=%ld\ngpu_queries=%ld\n", facts, nq);
    return 0;
}
