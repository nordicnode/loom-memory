/* LOOM C library: exact lattice build/query for Python (ctypes) callers.
 * Build: gcc -O3 -march=native -fPIC -shared -o core/libloom.so core/loomlib.c
 * Keys must be sorted unique uint32; values int32. Depth = key bit length.
 * Radix depth must be a multiple of 4.
 */
#ifndef LOOMLIB_H
#define LOOMLIB_H
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
void* loom_build_binary(const uint32_t* keys, const int32_t* vals, int n, int depth);
void* loom_build_radix(const uint32_t* keys, const int32_t* vals, int n, int depth);
int32_t loom_query_binary(void* h, uint32_t key);
int32_t loom_query_radix(void* h, uint32_t key);
void loom_query_binary_batch(void* h, const uint32_t* keys, int32_t* out, int n);
void loom_query_radix_batch(void* h, const uint32_t* keys, int32_t* out, int n);
long long loom_bytes(void* h);   /* packed-model storage bytes (same accounting as Python) */
int loom_nodes(void* h);
void loom_free(void* h);
#ifdef __cplusplus
}
#endif
#endif
