// SPDX-License-Identifier: MIT
// FME retains the radio, FEC, slot and WAV decisions. Each process reads
// one transmission. Only this translation unit sees the old mbelib ABI.
#include <mbelib.h>
#include <stdlib.h>
#include <string.h>

void *voice_new(void);
void voice_seed(void);
void voice_decode(void *, int, float *, int, int, const char *);

// One process owns one transmission. Keep only the record actually written
// by FME to each mono WAV. The per-call writer renames that file on close.
#include <sndfile.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

typedef struct {
    SNDFILE *wav;
    FILE *frames;
    ino_t inode;
    int mode;
    unsigned last;
} recording;

static recording active[2];
static unsigned tick;
static unsigned char pending[13];
static int format;

static void remember(int mode, int first, int total, const char *bits) {
    format = mode;
    pending[0] = first;
    pending[1] = total;
    memset(pending + 2, 0, 11);
    for (int i = 0; i < (mode == 3 ? 88 : 49); ++i)
        pending[2 + i / 8] |= (bits[i] & 1) << (7 - i % 8);
}

SNDFILE *__real_sf_open(const char *, int, SF_INFO *);
SNDFILE *__wrap_sf_open(const char *path, int mode, SF_INFO *info) {
    SNDFILE *wav = __real_sf_open(path, mode, info);
    if (wav && mode == SFM_RDWR && info->channels == 1 && info->samplerate == 8000 &&
        access(".voice", F_OK) == 0) {
        struct stat st;
        if (stat(path, &st)) exit(125);
        for (int i = 0; i < 2; ++i)
            if (!active[i].wav) {
                active[i] = (recording){.wav = wav, .inode = st.st_ino};
                return wav;
            }
        exit(125);
    }
    return wav;
}

sf_count_t __real_sf_write_short(SNDFILE *, const short *, sf_count_t);
sf_count_t __wrap_sf_write_short(SNDFILE *wav, const short *audio, sf_count_t n) {
    sf_count_t written = __real_sf_write_short(wav, audio, n);
    if (!format || n != 160) return written;
    for (int i = 0; i < 2; ++i) {
        recording *r = &active[i];
        if (r->wav != wav) continue;
        if (written != n) exit(125);
        if (!r->frames) {
            char path[80];
            snprintf(path, sizeof(path), ".voice/%llu", (unsigned long long)r->inode);
            r->frames = fopen(path, "wb");
            if (!r->frames || fprintf(r->frames, "%08x%c", 0, format) != 9) exit(125);
            r->mode = format;
        }
        size_t size = format == 3 ? 13 : 9;
        if (r->mode != format || fwrite(pending, 1, size, r->frames) != size) exit(125);
        r->last = ++tick;
        break;
    }
    format = 0;
    return written;
}

int __real_sf_close(SNDFILE *);
int __wrap_sf_close(SNDFILE *wav) {
    for (int i = 0; i < 2; ++i) {
        recording *r = &active[i];
        if (!wav || r->wav != wav) continue;
        if (r->frames && (fseek(r->frames, 0, SEEK_SET) ||
            fprintf(r->frames, "%08x", r->last) != 8 || fclose(r->frames))) exit(125);
        *r = (recording){0};
    }
    return __real_sf_close(wav);
}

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
    remember(mode, *first, *total, bits); \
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
