/* LOOM C library -- see loomlib.h. Builder logic mirrors core/loom_bench.c
 * (including the v4 fixes: stored-hash intern tables, no l==r skip). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include "loomlib.h"

static uint64_t sm64(uint64_t x){
    x += 0x9E3779B97F4A7C15ULL;
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
    x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
    return x ^ (x >> 31);
}
static void* xmalloc(size_t n){ void*p=malloc(n?n:1); if(!p){fprintf(stderr,"OOM %zu\n",n); exit(1);} return p; }
static void* xrealloc(void*q,size_t n){ void*p=realloc(q,n?n:1); if(!p){fprintf(stderr,"OOM realloc %zu\n",n); exit(1);} return p; }


/* ---------- binary lattice with hash-consing ---------- */
typedef struct { int32_t l, r, node; int32_t level; uint8_t used; uint64_t h; } IEnt;
typedef struct { IEnt *t; size_t cap, len; } ITab;
static void itab_init(ITab*T,size_t cap){ T->cap=cap; T->len=0; T->t=xmalloc(cap*sizeof(IEnt)); memset(T->t,0,cap*sizeof(IEnt)); }
static void itab_grow(ITab*T){
    ITab N; itab_init(&N,T->cap*2);
    for(size_t i=0;i<T->cap;i++) if(T->t[i].used){
        IEnt e=T->t[i]; uint64_t h=e.h;
        size_t j=h & (N.cap-1); while(N.t[j].used) j=(j+1)&(N.cap-1); N.t[j]=e; N.len++;
    }
    free(T->t); *T=N;
}
static int32_t itab_get_or_add(ITab*T,int32_t l,int32_t r,int32_t level,int32_t newnode,int*added){
    if((T->len+1)*10 > T->cap*6) itab_grow(T);
    uint64_t h=sm64((uint64_t)(uint32_t)l*2654435761ULL ^ (uint64_t)(uint32_t)r*97531ULL ^ (uint64_t)(level+7)*1315423911ULL);
    size_t j=h & (T->cap-1);
    while(T->t[j].used){
        if(T->t[j].l==l && T->t[j].r==r && T->t[j].level==level){ *added=0; return T->t[j].node; }
        j=(j+1)&(T->cap-1);
    }
    T->t[j]=(IEnt){l,r,newnode,level,1,h}; T->len++; *added=1; return newnode;
}
typedef struct { int32_t *L,*R,*V; uint8_t *leaf; int32_t n,cap; ITab tab; const uint32_t* bk; const int32_t* bv; int depth; } BinLat;
static int32_t bin_newnode(BinLat*B,int32_t l,int32_t r,int32_t v,int isleaf){
    if(B->n>=B->cap){ B->cap=B->cap?B->cap*2:1<<16; B->L=xrealloc(B->L,B->cap*4); B->R=xrealloc(B->R,B->cap*4); B->V=xrealloc(B->V,B->cap*4); B->leaf=xrealloc(B->leaf,B->cap); }
    int32_t id=B->n++; B->L[id]=l; B->R[id]=r; B->V[id]=v; B->leaf[id]=(uint8_t)isleaf; return id;
}
static int32_t bin_leaf(BinLat*B,int32_t v){
    int added;
    /* probe first without allocating */
    uint64_t h=sm64((uint64_t)(uint32_t)(-1)*2654435761ULL ^ (uint64_t)(uint32_t)v*97531ULL ^ (uint64_t)(255+7)*1315423911ULL);
    size_t j=h & (B->tab.cap-1);
    while(B->tab.t[j].used){ if(B->tab.t[j].level==255 && B->tab.t[j].r==v){ added=0; return B->tab.t[j].node; } j=(j+1)&(B->tab.cap-1); }
    int32_t id=bin_newnode(B,-1,-1,v,1);
    itab_get_or_add(&B->tab,-1,v,255,id,&added);
    return id;
}
static int32_t bin_node(BinLat*B,int32_t level,int32_t l,int32_t r){
    /* no l==r shortcut: chained skips misalign the level-driven walk */
    int added; int32_t existing;
    uint64_t h=sm64((uint64_t)(uint32_t)l*2654435761ULL ^ (uint64_t)(uint32_t)r*97531ULL ^ (uint64_t)(level+7)*1315423911ULL);
    size_t j=h & (B->tab.cap-1);
    while(B->tab.t[j].used){ if(B->tab.t[j].level==level && B->tab.t[j].l==l && B->tab.t[j].r==r) return B->tab.t[j].node; j=(j+1)&(B->tab.cap-1); }
    (void)existing;
    int32_t id=bin_newnode(B,l,r,0,0);
    itab_get_or_add(&B->tab,l,r,level,id,&added);
    return id;
}
static uint32_t lower_bound(const uint32_t*a,uint32_t lo,uint32_t hi,uint32_t x){
    while(lo<hi){ uint32_t mid=lo+((hi-lo)>>1); if(a[mid]<x) lo=mid+1; else hi=mid; } return lo;
}
static int32_t bin_build(BinLat*B,uint32_t lo,uint32_t hi,int level){
    if(lo>=hi) return bin_leaf(B,-1);
    if(hi-lo==(1u<<(B->depth-level)) && (hi-lo<=4096 || level<8)){
        int32_t v=B->bv[lo]; uint32_t i;
        for(i=lo+1;i<hi;i++) if(B->bv[i]!=v) break;
        if(i==hi) return bin_leaf(B,v);
    }
    if(level>=B->depth) return bin_leaf(B,B->bv[lo]);
    int shift=B->depth-1-level;
    uint32_t prefix = B->bk[lo] & ~((shift+1>=32)?0xFFFFFFFFu:((1u<<(shift+1))-1u));
    uint32_t boundary = prefix | (1u<<shift);
    uint32_t mid = lower_bound(B->bk,lo,hi,boundary);
    int32_t l=bin_build(B,lo,mid,level+1);
    int32_t r=bin_build(B,mid,hi,level+1);
    return bin_node(B,level,l,r);
}
static inline int32_t bin_get(BinLat*B,int32_t root,uint32_t key){
    int32_t node=root;
    for(int level=0;level<B->depth;level++){
        if(B->leaf[node]) break;
        node = ((key>>(B->depth-1-level))&1u) ? B->R[node] : B->L[node];
    }
    return B->V[node];
}

typedef struct { int32_t *ch; int32_t *V; uint8_t *leaf; int32_t *lvl; int32_t n,cap; ITab tab; const uint32_t* bk; const int32_t* bv; int depth; } RadLat;
static int32_t rad_newnode(RadLat*B){
    if(B->n>=B->cap){ B->cap=B->cap?B->cap*2:1<<16; B->ch=xrealloc(B->ch,(size_t)B->cap*16*4); B->V=xrealloc(B->V,B->cap*4); B->leaf=xrealloc(B->leaf,B->cap); B->lvl=xrealloc(B->lvl,B->cap*4); }
    return B->n++;
}
static uint64_t rad_hash(const int32_t*ch,int level){
    uint64_t h=sm64((uint64_t)(level+11)*1315423911ULL);
    for(int i=0;i<16;i++) h ^= sm64((uint64_t)(uint32_t)ch[i] + (uint64_t)i*0x9E3779B97F4A7C15ULL);
    return h;
}
static int32_t rad_lookup(RadLat*B,const int32_t*ch,int level){
    uint64_t h=rad_hash(ch,level); size_t j=h&(B->tab.cap-1);
    while(B->tab.t[j].used){
        int32_t id=B->tab.t[j].node;
        if(B->tab.t[j].level==level && memcmp(B->ch+(size_t)id*16,ch,64)==0) return id;
        j=(j+1)&(B->tab.cap-1);
    }
    return -1;
}
static int32_t rad_leaf(RadLat*B,int32_t v){
    /* leaves keyed by level=255 with r=v in intern table */
    uint64_t h=sm64((uint64_t)(uint32_t)(-1)*2654435761ULL ^ (uint64_t)(uint32_t)v*97531ULL ^ (uint64_t)(255+7)*1315423911ULL); size_t j=h&(B->tab.cap-1);
    while(B->tab.t[j].used){ if(B->tab.t[j].level==255 && B->tab.t[j].r==v) return B->tab.t[j].node; j=(j+1)&(B->tab.cap-1); }
    int32_t id=rad_newnode(B);
    for(int i=0;i<16;i++) B->ch[(size_t)id*16+i]=id;
    B->V[id]=v; B->leaf[id]=1; B->lvl[id]=255;
    int added; itab_get_or_add(&B->tab,-1,v,255,id,&added);
    return id;
}
static int32_t rad_node(RadLat*B,int level,const int32_t*ch){
    /* no all-same shortcut: chained skips misalign the nibble walk */
    int32_t ex=rad_lookup(B,ch,level); if(ex>=0) return ex;
    int32_t id=rad_newnode(B);
    memcpy(B->ch+(size_t)id*16,ch,64); B->V[id]=0; B->leaf[id]=0; B->lvl[id]=level;
    if((B->tab.len+1)*10 > B->tab.cap*6) itab_grow(&B->tab);
    uint64_t h=rad_hash(ch,level); size_t j=h&(B->tab.cap-1);
    while(B->tab.t[j].used) j=(j+1)&(B->tab.cap-1);
    B->tab.t[j]=(IEnt){0,0,id,level,1,h}; B->tab.len++;
    return id;
}
static int32_t rad_build(RadLat*B,uint32_t lo,uint32_t hi,int level){
    if(lo>=hi) return rad_leaf(B,-1);
    if(hi-lo==(1u<<(B->depth-4*level)) && (hi-lo<=4096 || level<3)){
        int32_t v=B->bv[lo]; uint32_t i;
        for(i=lo+1;i<hi;i++) if(B->bv[i]!=v) break;
        if(i==hi) return rad_leaf(B,v);
    }
    if(level>=B->depth/4) return rad_leaf(B,B->bv[lo]);
    int shift=B->depth-4*(level+1);
    uint32_t prefix = B->bk[lo] & ~((1u<<(shift+4))-1u);
    uint32_t bounds[17]; bounds[0]=lo; bounds[16]=hi;
    for(int c=1;c<16;c++) bounds[c]=lower_bound(B->bk,lo,hi,prefix|((uint32_t)c<<shift));
    int32_t ch[16];
    for(int c=0;c<16;c++) ch[c]=rad_build(B,bounds[c],bounds[c+1],level+1);
    return rad_node(B,level,ch);
}
static inline int32_t rad_get(RadLat*B,int32_t root,uint32_t key){
    int32_t node=root;
    for(int level=0;level<B->depth/4;level++){
        if(B->leaf[node]) break;
        int shift=B->depth-4*(level+1);
        node=B->ch[(size_t)node*16 + ((key>>shift)&15u)];
    }
    return B->V[node];
}


typedef struct { int is_radix; BinLat bin; RadLat rad; int32_t root; } LoomHandle;

void* loom_build_binary(const uint32_t* keys, const int32_t* vals, int n, int depth){
    LoomHandle* h = (LoomHandle*)calloc(1, sizeof(LoomHandle));
    h->is_radix = 0; h->bin.depth = depth; h->bin.bk = keys; h->bin.bv = vals;
    itab_init(&h->bin.tab, 1 << 20);
    h->root = bin_build(&h->bin, 0, (uint32_t)n, 0);
    return h;
}
void* loom_build_radix(const uint32_t* keys, const int32_t* vals, int n, int depth){
    if(depth % 4 != 0) return NULL;
    LoomHandle* h = (LoomHandle*)calloc(1, sizeof(LoomHandle));
    h->is_radix = 1; h->rad.depth = depth; h->rad.bk = keys; h->rad.bv = vals;
    itab_init(&h->rad.tab, 1 << 16);
    h->root = rad_build(&h->rad, 0, (uint32_t)n, 0);
    return h;
}
int32_t loom_query_binary(void* hh, uint32_t key){ LoomHandle* h = hh; return bin_get(&h->bin, h->root, key); }
int32_t loom_query_radix(void* hh, uint32_t key){ LoomHandle* h = hh; return rad_get(&h->rad, h->root, key); }
void loom_query_binary_batch(void* hh, const uint32_t* keys, int32_t* out, int n){
    LoomHandle* h = hh; for(int i=0;i<n;i++) out[i] = bin_get(&h->bin, h->root, keys[i]);
}
void loom_query_radix_batch(void* hh, const uint32_t* keys, int32_t* out, int n){
    LoomHandle* h = hh; for(int i=0;i<n;i++) out[i] = rad_get(&h->rad, h->root, keys[i]);
}
long long loom_bytes(void* hh){
    LoomHandle* h = hh; long long leaves = 0;
    if(h->is_radix){ for(int32_t i=0;i<h->rad.n;i++) leaves += h->rad.leaf[i];
        return (long long)(h->rad.n - leaves) * 64 + leaves * 4 + (h->rad.n + 7) / 8; }
    for(int32_t i=0;i<h->bin.n;i++) leaves += h->bin.leaf[i];
    return (long long)(h->bin.n - leaves) * 8 + leaves * 4 + (h->bin.n + 7) / 8;
}
int loom_nodes(void* hh){ LoomHandle* h = hh; return h->is_radix ? h->rad.n : h->bin.n; }
void loom_free(void* hh){
    LoomHandle* h = hh; if(!h) return;
    if(h->is_radix){ free(h->rad.ch); free(h->rad.V); free(h->rad.leaf); free(h->rad.lvl); free(h->rad.tab.t); }
    else { free(h->bin.L); free(h->bin.R); free(h->bin.V); free(h->bin.leaf); free(h->bin.tab.t); }
    free(h);
}
