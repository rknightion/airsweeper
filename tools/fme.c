// SPDX-License-Identifier: MIT
// FME retains the radio, FEC, slot and WAV decisions. Each process reads
// one transmission. Only this translation unit sees the old mbelib ABI.
#include <mbelib.h>
#include <stdlib.h>
#include <string.h>

void *voice_new(void);
void voice_seed(void);
void voice_decode(void *, int, float *, int, int, const char *);

typedef struct {
    mbe_parms *owner;
    void *decoder;
} channel;

static channel slots[2];
static int started, legacy;

static channel *find_channel(mbe_parms *owner) {
    for (int i = 0; i < 2; i++)
        if (slots[i].owner == owner || !slots[i].owner) {
            slots[i].owner = owner;
            return &slots[i];
        }
    exit(125);
}

void __real_mbe_initMbeParms(mbe_parms *, mbe_parms *, mbe_parms *);
void __wrap_mbe_initMbeParms(mbe_parms *cur, mbe_parms *prev, mbe_parms *enh) {
    __real_mbe_initMbeParms(cur, prev, enh);
    if (!started) {
        const char *setting = getenv("AIRSWEEPER_VOCODER");
        legacy = setting && !strcmp(setting, "legacy");
        voice_seed();
        started = 1;
    }
    if (!legacy) {
        channel *slot = find_channel(cur);
        free(slot->decoder);
        slot->decoder = NULL;
    }
}

#define INPUT float *out, int *first, int *total, char *message
#define STATE mbe_parms *cur, mbe_parms *prev, mbe_parms *enh, int quality
#define DATA(codec, mode) \
extern void __real_mbe_process##codec##Dataf(INPUT, char *, STATE); \
void __wrap_mbe_process##codec##Dataf(INPUT, char *bits, STATE) { \
    if (legacy) { \
        __real_mbe_process##codec##Dataf(out, first, total, message, bits, cur, prev, enh, quality); \
        return; \
    } \
    channel *slot = find_channel(cur); \
    if (!slot->decoder) slot->decoder = voice_new(); \
    message[0] = 0; \
    voice_decode(slot->decoder, mode, out, *first, *total, bits); \
}

DATA(Ambe2450, 1)
DATA(Ambe2400, 2)
DATA(Imbe4400, 3)

#define FRAME(rate) \
void __wrap_mbe_processAmbe3600x##rate##Framef(INPUT, char frame[4][24], char *bits, STATE) { \
    *first = mbe_eccAmbe3600x##rate##C0(frame); \
    mbe_demodulateAmbe3600x##rate##Data(frame); \
    *total = *first + mbe_eccAmbe3600x##rate##Data(frame, bits); \
    __wrap_mbe_processAmbe##rate##Dataf(out, first, total, message, bits, cur, prev, enh, quality); \
}

FRAME(2400)
FRAME(2450)
