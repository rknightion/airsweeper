// SPDX-License-Identifier: MIT
// Compiled against mbelib-neo only. Its mbe_parms is not the mbelib ABI.
#include <mbelib-neo/mbelib.h>
#include <stdlib.h>

typedef struct {
    mbe_parms current, previous, enhanced;
} decoder;

void *voice_new(void) {
    decoder *d = calloc(1, sizeof(*d));
    if (!d) abort();
    mbe_initMbeParms(&d->current, &d->previous, &d->enhanced);
    return d;
}

void voice_decode(void *context, int mode, float *audio, int first, int total, const char *bits) {
    decoder *d = context;
    mbe_process_result result = {
        .c0_errors = first, .protected_errors = total - first, .total_errors = total,
        .flags = MBE_PROCESS_FLAG_C0_VALID
    };
    // FME's AMBE+2 channel decoder reports at most three corrected C0 bits.
    // At the limit with further errors, use Neo's conservative lost-frame
    // decision. Treating this count as extended Golay keeps predicting from
    // corrupt gain and pitch for the duration of a failed burst.
    if (mode == 1 && first >= 3 && total > 3)
        result.flags = 0;
    if (mode == 2 && first >= 4)
        result.flags |= MBE_PROCESS_FLAG_C0_UNCORRECTABLE;
    int status = (mode == 1 ? mbe_processAmbe2450Dataf :
                  mode == 2 ? mbe_processAmbe2400Dataf : mbe_processImbe4400Dataf)
        (audio, &result, bits, &d->current, &d->previous, &d->enhanced);
    if (status < 0) exit(125);
}

void voice_seed(void) {
    mbe_setThreadRngSeed(0x1b873593u);
}
