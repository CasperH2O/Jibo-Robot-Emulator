/* The robot's side of smoke/fp-equal.py: a digest of the results and the status flags of VFP
 * add, subtract, multiply and divide over many operand pairs (special values and pseudo-random
 * bit patterns), single and double precision, in eight states of the FPSCR; and of NEON
 * single-precision vector add, subtract, multiply, multiply-accumulate and multiply-subtract,
 * on two and on four lanes. Run under two ways of emulating the same instructions, the digests
 * must be equal. The pseudo-random part is n pairs (and n vectors) in the state with only
 * inexact raised, and n / 8 in each of the other seven. */
#include <arm_neon.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static inline uint32_t get_fpscr(void) { uint32_t v; __asm__ volatile("vmrs %0, fpscr" : "=r"(v)); return v; }
static inline void set_fpscr(uint32_t v) { __asm__ volatile("vmsr fpscr, %0" : : "r"(v)); }

static uint64_t seed = 0x9e3779b97f4a7c15ull;
static uint64_t rnd(void) { seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17; return seed; }
static uint64_t digest = 1469598103934665603ull;
static void mix(uint64_t v) { for (int i = 0; i < 8; i++) { digest ^= (v >> (8 * i)) & 0xff; digest *= 1099511628211ull; } }

static const uint64_t dspecial[] = {
    0, 0x8000000000000000ull, 0x3ff0000000000000ull, 0xbff0000000000000ull, 0x7ff0000000000000ull,
    0xfff0000000000000ull, 0x7ff8000000000000ull, 0x7ff4000000000000ull, 0xfff8000000000001ull,
    0x0010000000000000ull, 0x8010000000000000ull, 0x000fffffffffffffull, 0x0000000000000001ull,
    0x8000000000000001ull, 0x0010000000000001ull, 0x001fffffffffffffull, 0x7fefffffffffffffull,
    0xffefffffffffffffull, 0x7fe0000000000000ull, 0x3ff0000000000001ull, 0x3fefffffffffffffull,
    0x4340000000000000ull, 0x3ca0000000000000ull, 0x0020000000000000ull, 0x3fe0000000000000ull,
    0x4000000000000000ull, 0x1ff0000000000000ull, 0x5ff0000000000000ull, 0x2000000000000000ull,
};
static const uint32_t sspecial[] = {
    0, 0x80000000u, 0x3f800000u, 0xbf800000u, 0x7f800000u, 0xff800000u, 0x7fc00000u, 0x7fa00000u,
    0xffc00001u, 0x00800000u, 0x80800000u, 0x007fffffu, 0x00000001u, 0x80000001u, 0x00800001u,
    0x00ffffffu, 0x7f7fffffu, 0xff7fffffu, 0x7f000000u, 0x3f800001u, 0x3f7fffffu, 0x4b800000u,
    0x33800000u, 0x01000000u, 0x3f000000u, 0x40000000u, 0x1f800000u, 0x5f800000u, 0x20000000u,
};
#define ND (sizeof dspecial / sizeof dspecial[0])
#define NS (sizeof sspecial / sizeof sspecial[0])

static uint64_t dpick(int i) {
    if (i < (int)ND) return dspecial[i];
    uint64_t r = rnd();
    switch (i & 7) {
    case 0: return r;                                                    /* any bits */
    case 1: return (r & 0x800fffffffffffffull) | ((uint64_t)(1023 + (int)(rnd() % 9) - 4) << 52);   /* near 1 */
    case 2: return (r & 0x800fffffffffffffull) | ((uint64_t)(rnd() % 4) << 52);       /* tiny and subnormal */
    case 3: return (r & 0x800fffffffffffffull) | ((uint64_t)(2043 + rnd() % 4) << 52); /* huge */
    case 4: return (r & 0x8000000000000000ull) | ((uint64_t)(1023 + (int)(rnd() % 120) - 60) << 52) | (r & 0xfff0000000000ull); /* few bits */
    case 5: return (r & 0x800fffffffffffffull) | ((uint64_t)(rnd() % 2047) << 52);
    case 6: return (r & 0x800fffffffffffffull) | ((uint64_t)(511 + rnd() % 3) << 52);  /* products near the smallest normal */
    default: return (r & 0x800fffffffffffffull) | ((uint64_t)(1535 + rnd() % 3) << 52); /* products near the largest */
    }
}
static uint32_t spick(int i) {
    if (i < (int)NS) return sspecial[i];
    uint32_t r = (uint32_t)rnd();
    switch (i & 7) {
    case 0: return r;
    case 1: return (r & 0x807fffffu) | ((uint32_t)(127 + (int)(rnd() % 9) - 4) << 23);
    case 2: return (r & 0x807fffffu) | ((uint32_t)(rnd() % 4) << 23);
    case 3: return (r & 0x807fffffu) | ((uint32_t)(251 + rnd() % 4) << 23);
    case 4: return (r & 0x80000000u) | ((uint32_t)(127 + (int)(rnd() % 60) - 30) << 23) | (r & 0x7f0000u);
    case 5: return (r & 0x807fffffu) | ((uint32_t)(rnd() % 255) << 23);
    case 6: return (r & 0x807fffffu) | ((uint32_t)(63 + rnd() % 3) << 23);
    default: return (r & 0x807fffffu) | ((uint32_t)(191 + rnd() % 3) << 23);
    }
}

static void dops(uint64_t a, uint64_t b, uint32_t fpscr0)
{
    volatile double x, y, r; uint64_t bits;
    memcpy((void *)&x, &a, 8); memcpy((void *)&y, &b, 8);
#define ONE(op) set_fpscr(fpscr0); r = x op y; memcpy(&bits, (void *)&r, 8); mix(bits); mix(get_fpscr());
    ONE(+) ONE(-) ONE(*) ONE(/)
#undef ONE
}
static void sops(uint32_t a, uint32_t b, uint32_t fpscr0)
{
    volatile float x, y, r; uint32_t bits;
    memcpy((void *)&x, &a, 4); memcpy((void *)&y, &b, 4);
#define ONE(op) set_fpscr(fpscr0); r = x op y; memcpy(&bits, (void *)&r, 4); mix(bits); mix(get_fpscr());
    ONE(+) ONE(-) ONE(*) ONE(/)
#undef ONE
}

/* One lane's operand: mostly ordinary numbers, so that most vectors are ordinary in every lane
 * (the case the short way takes), with zeros and now and then anything at all. */
static uint32_t vpick(void)
{
    uint32_t r = (uint32_t)rnd();
    switch (rnd() % 16) {
    case 0: return spick((int)(rnd() % 4096));
    case 1: case 2: return r & 0x80000000u;                                    /* a zero */
    case 3: return (r & 0x807fffffu) | ((uint32_t)(60 + rnd() % 8) << 23);     /* products near the smallest normal */
    case 4: return (r & 0x807fffffu) | ((uint32_t)(1 + rnd() % 3) << 23);      /* sums and differences below it */
    default: return (r & 0x807fffffu) | ((uint32_t)(127 + (int)(rnd() % 40) - 20) << 23);
    }
}

/* The FPSCR is set once for a run of vectors and read after each: a write to it clears what
 * the vector operations have raised so far, and the short way is only taken once inexact is
 * raised again. NEON arithmetic takes no rounding mode, flush-to-zero or default NaN from the
 * FPSCR (in AArch32 state it computes with the standard value), so the eight states differ
 * for it only in which flags are raised at the start. */
static void vops(int count, uint32_t fpscr0)
{
    uint32_t a[4], b[4], c[4], r[4];
    for (int i = 0; i < count; i++) {
        if (i % 16 == 0) set_fpscr(fpscr0);
        for (int k = 0; k < 4; k++) { a[k] = vpick(); b[k] = vpick(); c[k] = vpick(); }
        switch (rnd() % 8) {
        case 0: b[rnd() % 4] = a[0] ^ 0x80000000u; a[1] = b[1]; break;        /* sums that come to zero */
        case 1: a[rnd() % 4] = spick((int)(rnd() % NS)); break;                /* one special lane */
        case 2: c[rnd() % 4] = spick((int)(rnd() % NS)); break;
        default: break;
        }
        float32x4_t x = vreinterpretq_f32_u32(vld1q_u32(a)), y = vreinterpretq_f32_u32(vld1q_u32(b)),
                    z = vreinterpretq_f32_u32(vld1q_u32(c));
#define FOUR(expr) vst1q_u32(r, vreinterpretq_u32_f32(expr)); mix(r[0] | (uint64_t)r[1] << 32); \
                   mix(r[2] | (uint64_t)r[3] << 32); mix(get_fpscr());
        FOUR(vaddq_f32(x, y)) FOUR(vsubq_f32(x, y)) FOUR(vmulq_f32(x, y)) FOUR(vmlaq_f32(z, x, y)) FOUR(vmlsq_f32(z, x, y))
#undef FOUR
        float32x2_t p = vget_low_f32(x), q = vget_high_f32(y), w = vget_low_f32(z);
#define TWO(expr) vst1_u32(r, vreinterpret_u32_f32(expr)); mix(r[0] | (uint64_t)r[1] << 32); mix(get_fpscr());
        TWO(vadd_f32(p, q)) TWO(vsub_f32(p, q)) TWO(vmul_f32(p, q)) TWO(vmla_f32(w, p, q)) TWO(vmls_f32(w, p, q))
#undef TWO
    }
}

/* Ordinary numbers only, and nothing but the arithmetic: for the time it takes. (A point
 * turned round the origin a little at a time: the numbers stay as large as they are.) */
static void vplain(int count)
{
    float32x4_t x = { 1.0f, 0.5f, -0.25f, 0.125f }, y = { 0.75f, -1.5f, 1.25f, 2.0f };
    float32x4_t c = vdupq_n_f32(0.99999994f), s = vdupq_n_f32(0.00034526698f);
    uint32_t r[4];
    for (int i = 0; i < count; i++) {
        float32x4_t turned = vmlsq_f32(vmulq_f32(x, c), y, s);
        y = vmlaq_f32(vmulq_f32(y, c), x, s);
        x = vsubq_f32(vaddq_f32(turned, y), y);
    }
    vst1q_u32(r, vreinterpretq_u32_f32(vaddq_f32(x, y)));
    mix(r[0] | (uint64_t)r[1] << 32); mix(r[2] | (uint64_t)r[3] << 32); mix(get_fpscr());
}

static double seconds(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

int main(int argc, char **argv)
{
    int n = argc > 1 ? atoi(argv[1]) : 200000;
    /* FPSCR states: nothing raised; inexact raised (the state code is in after its first
     * rounding); the other rounding modes; flush-to-zero; default NaN; every flag raised.
     * The scalar short way needs inexact raised, rounding to nearest and no flush-to-zero:
     * the second and the last two. */
    static const uint32_t modes[] = { 0, 0x10, 0x10 | (1u << 22), 0x10 | (2u << 22), 0x10 | (3u << 22),
                                      0x10 | (1u << 24), 0x10 | (1u << 25), 0x9f };
    for (unsigned m = 0; m < sizeof modes / sizeof modes[0]; m++) {
        uint64_t before = digest;
        for (unsigned i = 0; i < ND; i++) for (unsigned j = 0; j < ND; j++) dops(dspecial[i], dspecial[j], modes[m]);
        for (unsigned i = 0; i < NS; i++) for (unsigned j = 0; j < NS; j++) sops(sspecial[i], sspecial[j], modes[m]);
        int count = m == 1 ? n : n / 8;
        for (int i = 0; i < count; i++) { dops(dpick(ND + i), dpick(ND + (int)(rnd() % 4096)), modes[m]); sops(spick(NS + i), spick(NS + (int)(rnd() % 4096)), modes[m]); }
        printf("fpscr %08x: %016llx\n", modes[m], (unsigned long long)(digest ^ before));
    }
    for (unsigned m = 0; m < sizeof modes / sizeof modes[0]; m++) {
        uint64_t before = digest;
        vops(m == 1 ? n : n / 8, modes[m]);
        printf("vectors, fpscr %08x: %016llx\n", modes[m], (unsigned long long)(digest ^ before));
    }
    /* How long plain vector arithmetic takes: what the short way is for. */
    double start = seconds();
    set_fpscr(0);
    vplain(16 * n);
    fprintf(stderr, "time %.2f\n", seconds() - start);
    printf("digest %016llx\n", (unsigned long long)digest);
    return 0;
}
