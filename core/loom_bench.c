/* LOOM C engine benchmark: binary lattice, 16-ary radix lattice,
 * hash-trie perfect hash, sorted array, and an open-addressing hash map,
 * at up to 10M synthetic facts. Build:
 *   gcc -O3 -march=native -o core/loom_bench core/loom_bench.c
 * Run:
 *   ./core/loom_bench --entities 250000 --regime structured --queries 200000
 * Output: key=value lines (parsed into results/RESULTS.md).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <time.h>
#if defined(__x86_64__) || defined(__i386__)
#include <x86intrin.h>
#define HAVE_TSC 1
#endif

static uint64_t rng_state = 0x123456789abcdefULL;
static uint64_t xr(void){ uint64_t x=rng_state; x^=x<<13; x^=x>>7; x^=x<<17; rng_state=x; return x; }
static uint64_t sm64(uint64_t x){
    x += 0x9E3779B97F4A7C15ULL;
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
    x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
    return x ^ (x >> 31);
}
static double now_s(void){ struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts); return ts.tv_sec + ts.tv_nsec*1e-9; }
static void* xmalloc(size_t n){ void*p=malloc(n?n:1); if(!p){fprintf(stderr,"OOM %zu\n",n); exit(1);} return p; }
static void* xrealloc(void*q,size_t n){ void*p=realloc(q,n?n:1); if(!p){fprintf(stderr,"OOM realloc %zu\n",n); exit(1);} return p; }

static int G_DEPTH=20; static int G_ENTBITS=18;
typedef struct { uint32_t key; int32_t val; } Pair;
static Pair *g_pairs; static uint32_t *g_keys; /* sorted keys (pairs order) */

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
typedef struct { int32_t *L,*R,*V; uint8_t *leaf; int32_t n,cap; ITab tab; } BinLat;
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
    if(hi-lo==(1u<<(G_DEPTH-level)) && (hi-lo<=4096 || level<8)){
        int32_t v=g_pairs[lo].val; uint32_t i;
        for(i=lo+1;i<hi;i++) if(g_pairs[i].val!=v) break;
        if(i==hi) return bin_leaf(B,v);
    }
    if(level>=G_DEPTH) return bin_leaf(B,g_pairs[lo].val);
    int shift=G_DEPTH-1-level;
    uint32_t prefix = g_pairs[lo].key & ~((shift+1>=32)?0xFFFFFFFFu:((1u<<(shift+1))-1u));
    uint32_t boundary = prefix | (1u<<shift);
    uint32_t mid = lower_bound(g_keys,lo,hi,boundary);
    int32_t l=bin_build(B,lo,mid,level+1);
    int32_t r=bin_build(B,mid,hi,level+1);
    return bin_node(B,level,l,r);
}
static inline int32_t bin_get(BinLat*B,int32_t root,uint32_t key){
    int32_t node=root;
    for(int level=0;level<G_DEPTH;level++){
        if(B->leaf[node]) break;
        node = ((key>>(G_DEPTH-1-level))&1u) ? B->R[node] : B->L[node];
    }
    return B->V[node];
}

/* ---------- radix lattice ---------- */
typedef struct { int32_t *ch; int32_t *V; uint8_t *leaf; int32_t *lvl; int32_t n,cap; ITab tab; } RadLat;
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
    if(hi-lo==(1u<<(G_DEPTH-4*level)) && (hi-lo<=4096 || level<3)){
        int32_t v=g_pairs[lo].val; uint32_t i;
        for(i=lo+1;i<hi;i++) if(g_pairs[i].val!=v) break;
        if(i==hi) return rad_leaf(B,v);
    }
    if(level>=G_DEPTH/4) return rad_leaf(B,g_pairs[lo].val);
    int shift=G_DEPTH-4*(level+1);
    uint32_t prefix = g_pairs[lo].key & ~((1u<<(shift+4))-1u);
    uint32_t bounds[17]; bounds[0]=lo; bounds[16]=hi;
    for(int c=1;c<16;c++) bounds[c]=lower_bound(g_keys,lo,hi,prefix|((uint32_t)c<<shift));
    int32_t ch[16];
    for(int c=0;c<16;c++) ch[c]=rad_build(B,bounds[c],bounds[c+1],level+1);
    return rad_node(B,level,ch);
}
static inline int32_t rad_get(RadLat*B,int32_t root,uint32_t key){
    int32_t node=root;
    for(int level=0;level<G_DEPTH/4;level++){
        if(B->leaf[node]) break;
        int shift=G_DEPTH-4*(level+1);
        node=B->ch[(size_t)node*16 + ((key>>shift)&15u)];
    }
    return B->V[node];
}

/* ---------- hash-trie perfect hash ---------- */
typedef struct { uint32_t *seeds,*masks; uint64_t *off; uint32_t *skeys; int32_t *svals; int depth; uint32_t nb; size_t total; } Mphf;
static void mphf_build(Mphf*M){
    uint32_t n=0; /* pairs count set by caller via global bound */
    extern uint32_t g_nf; n=g_nf;
    int depth=1; while((1u<<depth) < (n+3)/4) depth++;
    M->depth=depth; M->nb=1u<<depth;
    uint32_t nb=M->nb;
    uint32_t *cnt=xmalloc(nb*4); memset(cnt,0,nb*4);
    uint32_t *bidx=xmalloc(n*4);
    for(uint32_t i=0;i<n;i++){ uint64_t h=sm64(g_pairs[i].key); uint32_t b=(depth? (uint32_t)(h>>(64-depth)):0); bidx[i]=b; cnt[b]++; }
    uint32_t *pos=xmalloc((nb+1)*4); pos[0]=0; for(uint32_t b=0;b<nb;b++) pos[b+1]=pos[b]+cnt[b];
    uint32_t *cur=xmalloc(nb*4); memcpy(cur,pos,nb*4);
    Pair *byb=xmalloc((size_t)n*sizeof(Pair));
    for(uint32_t i=0;i<n;i++){ uint32_t p=cur[bidx[i]]++; byb[p]=g_pairs[i]; }
    M->seeds=xmalloc(nb*4); M->masks=xmalloc(nb*4); M->off=xmalloc((nb+1)*8);
    size_t total=0;
    /* first pass: sizes */
    uint32_t *sizes=xmalloc(nb*4);
    for(uint32_t b=0;b<nb;b++){ uint32_t s=8; while(s<cnt[b]) s<<=1; sizes[b]=s; M->off[b]=total; total+=s; }
    M->off[nb]=total; M->total=total;
    M->skeys=xmalloc(total*4); M->svals=xmalloc(total*4);
    for(size_t i=0;i<total;i++){ M->skeys[i]=0xFFFFFFFFu; M->svals[i]=-1; }
    uint8_t *seen=xmalloc(1<<20);
    for(uint32_t b=0;b<nb;b++){
        uint32_t c=cnt[b], size=sizes[b], mask=size-1;
        M->masks[b]=mask;
        if(!c){ M->seeds[b]=0; continue; }
        uint32_t seed=0;
        for(;;){
            memset(seen,0,size);
            uint32_t ok=1;
            for(uint32_t i=0;i<c;i++){
                uint32_t s=(uint32_t)(sm64((uint64_t)byb[pos[b]+i].key + (uint64_t)seed*0xD1B54A32D192ED03ULL + 1) & mask);
                if(seen[s]){ ok=0; break; } seen[s]=1;
            }
            if(ok) break;
            seed++;
        }
        M->seeds[b]=seed;
        for(uint32_t i=0;i<c;i++){
            Pair pr=byb[pos[b]+i];
            uint32_t s=(uint32_t)(sm64((uint64_t)pr.key + (uint64_t)seed*0xD1B54A32D192ED03ULL + 1) & mask);
            size_t slot=M->off[b]+s;
            M->skeys[slot]=pr.key; M->svals[slot]=pr.val;
        }
    }
    free(cnt); free(bidx); free(pos); free(cur); free(byb); free(sizes); free(seen);
}
static inline int32_t mphf_get(Mphf*M,uint32_t key){
    uint64_t h=sm64(key);
    uint32_t b=(uint32_t)(h>>(64-M->depth));
    uint32_t s=(uint32_t)(sm64((uint64_t)key + (uint64_t)M->seeds[b]*0xD1B54A32D192ED03ULL + 1) & M->masks[b]);
    return M->svals[M->off[b]+s];
}

/* ---------- open-addressing hash map baseline ---------- */
typedef struct { uint32_t *keys; int32_t *vals; uint32_t mask; } HMap;
static void hmap_build(HMap*H,uint32_t n){
    uint32_t cap=1; while(cap < n*2) cap<<=1;
    H->keys=xmalloc(cap*4); H->vals=xmalloc(cap*4); H->mask=cap-1;
    for(uint32_t i=0;i<cap;i++) H->keys[i]=0xFFFFFFFFu;
    for(uint32_t i=0;i<n;i++){
        uint32_t j=(uint32_t)sm64(g_pairs[i].key)&H->mask;
        while(H->keys[j]!=0xFFFFFFFFu) j=(j+1)&H->mask;
        H->keys[j]=g_pairs[i].key; H->vals[j]=g_pairs[i].val;
    }
}
static inline int32_t hmap_get(HMap*H,uint32_t key){
    uint32_t j=(uint32_t)sm64(key)&H->mask;
    while(H->keys[j]!=key) j=(j+1)&H->mask;
    return H->vals[j];
}

static int cmp_pair(const void*a,const void*b){ uint32_t x=((const Pair*)a)->key, y=((const Pair*)b)->key; return (x>y)-(x<y); }
static int cmp_u64(const void*a,const void*b){ uint64_t x=*(const uint64_t*)a, y=*(const uint64_t*)b; return (x>y)-(x<y); }

uint32_t g_nf=0;
static int32_t *ent_city,*ent_emp,*emp_base,*ent_sal,*ent_birth;
static int cmp_ent(const void*a,const void*b){
    int x=*(const int32_t*)a, y=*(const int32_t*)b;
    if(ent_city[x]!=ent_city[y]) return (ent_city[x]>ent_city[y])-(ent_city[x]<ent_city[y]);
    return (ent_emp[x]>ent_emp[y])-(ent_emp[x]<ent_emp[y]);
}

int main(int argc,char**argv){
    uint32_t nent=250000, nq=200000; int structured=1; const char* dumpdir=NULL;
    for(int i=1;i<argc;i++){
        if(!strcmp(argv[i],"--help")||!strcmp(argv[i],"-h")){
            printf("usage: loom_bench [--entities N] [--queries N] [--regime structured|random] [--dump=DIR]\n");
            printf("  builds binary lattice, radix lattice, MPHF, hash map, sorted array\n");
            printf("  over synthetic facts (4 per entity), verifies sampled + full corpus,\n");
            printf("  prints key=value timings/storage. --dump=DIR writes raw arrays for gpu_bench.\n");
            return 0;
        }
        else if(!strcmp(argv[i],"--entities")&&i+1<argc) nent=(uint32_t)strtoul(argv[++i],0,10);
        else if(!strcmp(argv[i],"--queries")&&i+1<argc) nq=(uint32_t)strtoul(argv[++i],0,10);
        else if(!strcmp(argv[i],"--regime")&&i+1<argc) structured=!strcmp(argv[++i],"structured");
        else if(!strncmp(argv[i],"--dump=",7)) dumpdir=argv[i]+7;
        else { fprintf(stderr,"loom_bench: unknown or incomplete argument '%s' (try --help)\n",argv[i]); return 2; }
    }
    rng_state=0xC0FFEE123456789ULL ^ nent;
    G_ENTBITS=0; while((1u<<G_ENTBITS) < nent) G_ENTBITS++;
    { int raw=2+G_ENTBITS; G_DEPTH=((raw+3)/4)*4; }
    ent_city=xmalloc(nent*4); ent_emp=xmalloc(nent*4); ent_sal=xmalloc(nent*4); ent_birth=xmalloc(nent*4);
    emp_base=xmalloc(2000*4);
    for(int i=0;i<2000;i++) emp_base[i]=40000+(int32_t)(xr()%210000);
    for(uint32_t e=0;e<nent;e++){
        ent_city[e]=(int32_t)(xr()%500); ent_emp[e]=(int32_t)(xr()%2000);
        int32_t s=emp_base[ent_emp[e]]+(int32_t)(xr()%16000)-8000;
        ent_sal[e]=s<20000?20000:(s>900000?900000:s);
        ent_birth[e]=(int32_t)(xr()%(365*70));
    }
    uint32_t *code=xmalloc(nent*4);
    if(structured){
        int32_t *idx=xmalloc(nent*4); for(uint32_t e=0;e<nent;e++) idx[e]=(int32_t)e;
        qsort(idx,nent,4,cmp_ent);
        for(uint32_t e=0;e<nent;e++) code[idx[e]]=e;
        free(idx);
    } else {
        uint32_t *perm=xmalloc(nent*4); for(uint32_t e=0;e<nent;e++) perm[e]=e;
        for(uint32_t e=nent-1;e>0;e--){ uint32_t j=(uint32_t)(xr()%(e+1)); uint32_t t=perm[e]; perm[e]=perm[j]; perm[j]=t; }
        for(uint32_t e=0;e<nent;e++) code[e]=perm[e];
        free(perm);
    }
    uint32_t nf=nent*4; g_nf=nf;
    g_pairs=xmalloc((size_t)nf*sizeof(Pair));
    uint32_t p=0;
    for(uint32_t a=0;a<4;a++) for(uint32_t e=0;e<nent;e++){
        int32_t v = a==0?ent_city[e]:a==1?ent_emp[e]:a==2?ent_sal[e]:ent_birth[e];
        { uint32_t kk=((a<<G_ENTBITS)|code[e]) << (G_DEPTH-2-G_ENTBITS); g_pairs[p++]=(Pair){kk,v}; }
    }
    qsort(g_pairs,nf,sizeof(Pair),cmp_pair);
    for(uint32_t i=1;i<nf;i++) if(g_pairs[i].key==g_pairs[i-1].key){ fprintf(stderr,"FATAL duplicate key %u (encoding overflow?)\n",g_pairs[i].key); return 2; }
    g_keys=xmalloc(nf*4); for(uint32_t i=0;i<nf;i++) g_keys[i]=g_pairs[i].key;

    printf("regime=%s\n", structured?"structured":"random");
    printf("entities=%u\nfacts=%u\ndepth=%d\nent_bits=%d\n",nent,nf,G_DEPTH,G_ENTBITS);

    /* queries: random existing facts */
    uint32_t *qk=xmalloc(nq*4); int32_t *qv=xmalloc(nq*4);
    for(uint32_t i=0;i<nq;i++){ uint32_t j=(uint32_t)(xr()%nf); qk[i]=g_pairs[j].key; qv[i]=g_pairs[j].val; }

    double t0;
    BinLat bin={0}; itab_init(&bin.tab,1<<20);
    t0=now_s(); int32_t binroot=bin_build(&bin,0,nf,0); double bt=now_s()-t0;
    uint32_t binleaves=0; for(int32_t i=0;i<bin.n;i++) binleaves+=bin.leaf[i];
    uint64_t binbytes=(uint64_t)(bin.n-binleaves)*8 + (uint64_t)binleaves*4 + (bin.n+7)/8;
    printf("binary_build_s=%.3f\nbinary_nodes=%d\nbinary_leaves=%u\nbinary_bytes_per_fact=%.2f\n",bt,bin.n,binleaves,(double)binbytes/nf);

    RadLat rad={0}; itab_init(&rad.tab,1<<16);
    t0=now_s(); int32_t radroot=rad_build(&rad,0,nf,0); double rt=now_s()-t0;
    uint32_t radleaves=0; for(int32_t i=0;i<rad.n;i++) radleaves+=rad.leaf[i];
    uint64_t radbytes=(uint64_t)(rad.n-radleaves)*64 + (uint64_t)radleaves*4 + (rad.n+7)/8;
    printf("radix_build_s=%.3f\nradix_nodes=%d\nradix_leaves=%u\nradix_bytes_per_fact=%.2f\n",rt,rad.n,radleaves,(double)radbytes/nf);

    Mphf mphf={0};
    t0=now_s(); mphf_build(&mphf); double mt=now_s()-t0;
    uint64_t mphfbytes=(uint64_t)mphf.nb*16 + 8 + (uint64_t)mphf.total*8;
    printf("mphf_build_s=%.3f\nmphf_slots=%zu\nmphf_bytes_per_fact_uncompressed=%.2f\n",mt,mphf.total,(double)mphfbytes/nf);

    HMap hm={0};
    t0=now_s(); hmap_build(&hm,nf); double ht=now_s()-t0;
    printf("hmap_build_s=%.3f\nhmap_bytes_per_fact=%.2f\n",ht,(double)((hm.mask+1)*8)/nf);

    /* correctness */
    uint32_t badb=0,badr=0,badm=0,badh=0,bads=0;
    for(uint32_t i=0;i<nq;i++){
        if(bin_get(&bin,binroot,qk[i])!=qv[i]) badb++;
        if(rad_get(&rad,radroot,qk[i])!=qv[i]) badr++;
        if(mphf_get(&mphf,qk[i])!=qv[i]) badm++;
        if(hmap_get(&hm,qk[i])!=qv[i]) badh++;
        uint32_t pos=lower_bound(g_keys,0,nf,qk[i]);
        if(pos>=nf||g_pairs[pos].val!=qv[i]) bads++;
    }
    printf("errors_binary=%u\nerrors_radix=%u\nerrors_mphf=%u\nerrors_hmap=%u\nerrors_sorted=%u\n",badb,badr,badm,badh,bads);
    /* full-corpus verification (not a sample): catches rare walk bugs */
    {
        uint32_t fb=0,fr=0,fm=0,fh=0;
        for(uint32_t i=0;i<nf;i++){
            uint32_t k=g_pairs[i].key; int32_t v=g_pairs[i].val;
            if(bin_get(&bin,binroot,k)!=v) fb++;
            if(rad_get(&rad,radroot,k)!=v) fr++;
            if(mphf_get(&mphf,k)!=v) fm++;
            if(hmap_get(&hm,k)!=v) fh++;
        }
        printf("errors_full_binary=%u\nerrors_full_radix=%u\nerrors_full_mphf=%u\nerrors_full_hmap=%u\n",fb,fr,fm,fh);
        if(fb||fr||fm||fh){ printf("FULL VERIFY FAILED\n"); return 1; }
    }

    if(dumpdir){
        char path[1024];
        #define DUMP(name,ptr,nbytes) do{ snprintf(path,sizeof path,"%s/%s",dumpdir,name); FILE*f=fopen(path,"wb"); if(!f){fprintf(stderr,"dump open %s failed\n",path); exit(1);} fwrite(ptr,1,(nbytes),f); fclose(f);}while(0)
        DUMP("binL.i32",bin.L,(size_t)bin.n*4);
        DUMP("binR.i32",bin.R,(size_t)bin.n*4);
        DUMP("binV.i32",bin.V,(size_t)bin.n*4);
        DUMP("binLeaf.u8",bin.leaf,(size_t)bin.n);
        DUMP("radCh.i32",rad.ch,(size_t)rad.n*64);
        DUMP("radV.i32",rad.V,(size_t)rad.n*4);
        DUMP("radLeaf.u8",rad.leaf,(size_t)rad.n);
        DUMP("sortedK.u32",g_keys,(size_t)nf*4);
        { int32_t *sv=xmalloc((size_t)nf*4); for(uint32_t i=0;i<nf;i++) sv[i]=g_pairs[i].val; DUMP("sortedV.i32",sv,(size_t)nf*4); free(sv); }
        DUMP("mphfSeeds.u32",mphf.seeds,(size_t)mphf.nb*4);
        DUMP("mphfMasks.u32",mphf.masks,(size_t)mphf.nb*4);
        DUMP("mphfOff.u64",mphf.off,(size_t)(mphf.nb+1)*8);
        DUMP("mphfSvals.i32",mphf.svals,mphf.total*4);
        DUMP("qk.u32",qk,(size_t)nq*4);
        DUMP("qv.i32",qv,(size_t)nq*4);
        snprintf(path,sizeof path,"%s/meta.txt",dumpdir);
        FILE*mf=fopen(path,"wb"); if(!mf){fprintf(stderr,"meta open failed\n"); exit(1);}
        fprintf(mf,"facts=%u\nqueries=%u\nbinary_nodes=%d\nradix_nodes=%d\nbinary_root=%d\nradix_root=%d\nmphf_depth=%d\nmphf_buckets=%u\nkey_depth=%d\n",nf,nq,bin.n,rad.n,binroot,radroot,mphf.depth,mphf.nb,G_DEPTH);
        fclose(mf);
        printf("dumped_to=%s\n",dumpdir);
    }

    /* timing: sequential independent queries, checksum prevents DCE */
    volatile int32_t sink=0;
    struct { const char*name; int kind; } paths[5]={{"binary",0},{"radix",1},{"mphf",2},{"hmap",3},{"sorted",4}};
    for(int pi=0;pi<5;pi++){
        int reps=3; double best=1e30;
        for(int r=0;r<reps;r++){
            t0=now_s();
            int32_t acc=0;
            for(uint32_t i=0;i<nq;i++){
                int32_t v;
                switch(paths[pi].kind){
                    case 0: v=bin_get(&bin,binroot,qk[i]); break;
                    case 1: v=rad_get(&rad,radroot,qk[i]); break;
                    case 2: v=mphf_get(&mphf,qk[i]); break;
                    case 3: v=hmap_get(&hm,qk[i]); break;
                    default: { uint32_t pos=lower_bound(g_keys,0,nf,qk[i]); v=g_pairs[pos].val; }
                }
                acc+=v;
            }
            double dt=now_s()-t0; if(dt<best) best=dt; sink+=acc;
        }
        printf("%s_seconds_per_%u_queries=%.4f\n%s_ns_per_query=%.1f\n",paths[pi].name,nq,best,paths[pi].name,best*1e9/nq);
    }
#if HAVE_TSC
    /* rdtsc latency percentiles on 200k-query sample (first path only: radix) */
    uint32_t np2=nq<200000?nq:200000;
    uint64_t *cyc=xmalloc(np2*8);
    for(uint32_t i=0;i<np2;i++){
        uint64_t a=__rdtsc();
        volatile int32_t v=rad_get(&rad,radroot,qk[i]);
        uint64_t b=__rdtsc(); cyc[i]=b-a; (void)v;
    }
    qsort(cyc,np2,8,cmp_u64);
    uint64_t t0c=__rdtsc(); struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    struct timespec ts2; clock_gettime(CLOCK_MONOTONIC,&ts2);
    /* crude TSC freq: measure over a spin measured by wall clock */
    double tw0=now_s(); uint64_t c0=__rdtsc();
    volatile uint64_t spin=0; for(uint64_t i=0;i<50000000ULL;i++) spin+=i;
    double tw1=now_s(); uint64_t c1=__rdtsc(); (void)t0c;(void)ts;(void)ts2;(void)spin;
    double hz=(tw1>tw0)? (double)(c1-c0)/(tw1-tw0) : 3e9;
    printf("radix_tsc_p50_cycles=%llu\nradix_tsc_p99_cycles=%llu\ntsc_hz=%.0f\nradix_p50_ns=%.1f\nradix_p99_ns=%.1f\n",
        (unsigned long long)cyc[np2/2],(unsigned long long)cyc[(uint32_t)(np2*0.99)],hz,
        cyc[np2/2]/hz*1e9, cyc[(uint32_t)(np2*0.99)]/hz*1e9);
    free(cyc);
#endif
    printf("sink=%d\n",(int)sink);
    return (badb||badr||badm||badh||bads)?1:0;
}
