/*
 * SPDX-License-Identifier: MIT
 * Copyright (c) 2026 Johannes Kindler
 * engine-sources: replacement for <wordexp.h>, which Android's Bionic does not have; only for building Rodent IV
 *
 * Used by rodent/recipe.py (flag -I<compat> when compiling). The Rodent sources need no change for it.
 *
 * Why: Rodent IV has three platform branches (rodenthome.cpp, util.cpp). The Android branch (-DANDROID) looks for its
 * data in the fixed folder /sdcard/Rodent4/ and ignores environment variables, which is of no use to an app. The Linux
 * branch reads RODENT4HOME (the folder with personalities/ and books/), but includes <wordexp.h> to expand
 * RODENT4BOOKS and RODENT4PERSONALITIES (ChDirEnv in util.cpp). Bionic has neither the header nor the function; this
 * replacement makes the Linux branch compile.
 *
 * Difference from POSIX: nothing is expanded (no ~, no $VAR, no globs, no quotes); the whole value is exactly one word.
 * Callers set absolute paths only, so nothing more is needed.
 */
#ifndef ENGINE_SOURCES_COMPAT_WORDEXP_H
#define ENGINE_SOURCES_COMPAT_WORDEXP_H

#include <stdlib.h>
#include <string.h>

typedef struct {
    size_t we_wordc;
    char **we_wordv;
    size_t we_offs;
} wordexp_t;

enum { WRDE_BADCHAR = 1, WRDE_BADVAL, WRDE_CMDSUB, WRDE_NOSPACE, WRDE_SYNTAX };

static inline void wordfree(wordexp_t *p) {
    if (p->we_wordv != NULL) {
        for (size_t i = 0; i < p->we_wordc; i++) free(p->we_wordv[i]);
        free(p->we_wordv);
    }
    p->we_wordv = NULL;
    p->we_wordc = 0;
}

static inline int wordexp(const char *words, wordexp_t *p, int flags) {
    (void)flags;
    p->we_offs = 0;
    p->we_wordc = 0;
    p->we_wordv = (char **)calloc(2, sizeof(char *));
    if (p->we_wordv == NULL) return WRDE_NOSPACE;
    p->we_wordv[0] = strdup(words);
    if (p->we_wordv[0] == NULL) return WRDE_NOSPACE;
    p->we_wordc = 1;
    return 0;
}

#endif
