/* The robot's side of smoke/fp-equal.py: a digest of the results and the status flags of VFP
 * add, subtract, multiply and divide over many operand pairs (special values and pseudo-random
 * bit patterns), single and double precision, in eight states of the FPSCR. Run under two ways
 * of emulating the same instructions, the digests must be equal. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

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

int main(int argc, char **argv)
{
    int n = argc > 1 ? atoi(argv[1]) : 200000;
    /* FPSCR states: nothing raised; inexact raised (the state code is in after its first
     * rounding); the other rounding modes; flush-to-zero; default NaN. */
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
    printf("digest %016llx\n", (unsigned long long)digest);
    return 0;
}
