<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: how to rebuild Fairy-Stockfish for Android (part of the source package) -->

# Rebuilding Fairy-Stockfish for Android

Fairy-Stockfish, commit `4e3d0147d5b8da1b780a29f0b3e1d24311d028fa` (2026-11-05, branch `master`, no tag), tree
`5a8842c167f6c2782ab019f8d3a09e1968065853`, unmodified, no patches, no net (`nnue=no`), no file left out.

## Tools

- Android NDK **30.0.16248370** (r30). Version line of clang: `Android (16134705, based on r574158c) clang version
  21.0.0 (https://android.googlesource.com/toolchain/llvm-project 9f872551d3c681d06fd303b36f16ed5c274735eb)`
  (NDK for Windows). The NDK for Linux has the same revision, but its line starts with `Android (16134705, +pgo, +bolt,
  +lto, +mlgo, based on r574158c)`; the tool then shows the hint `ndk.clang` and continues
- API level **24** (`--target=<triple>24`)
- Python 3.12 or newer (standard library only); Git only if the sources come from a clone

Nothing else is needed: no `make`, no CMake, no other packages.

## Rebuilding from this source package

In the unpacked folder (it contains `store/`, `engine-sources/` and `SHA256SUMS`):

```
python3 -I -B engine-sources/es.py build fairystockfish --store store --offline --out out/jniLibs --reference record.json --strict
```

(On Windows `python` instead of `python3`.) The NDK is found through `--ndk <folder>`, `--sdk <folder>`,
`ANDROID_HOME`, `ANDROID_SDK_ROOT` or the default folder of the Android SDK; with a separately unpacked NDK add
`--ndk <folder>`. `--jobs <n>` limits the number of parallel compilers. The messages of the tool are in German.

`build` first checks all files against `SHA256SUMS` (otherwise `source.sums_mismatch`, exit code 4), then computes the
Git tree id of `store/fairystockfish/src` from the files; it must be `5a8842c167f6c2782ab019f8d3a09e1968065853`
(otherwise `source.tree_mismatch`, exit code 4). It then builds each ABI to `out/jniLibs/<abi>/libfairystockfish.so` and
shows size, sha256, ELF header and NEEDED. With `--reference record.json` it compares the result with the build record
of this package: `gleich` means identical, `anders` means different; with `--strict` a difference is exit code 1.
Without `--reference` it only builds.

## What the recipe does (`engine-sources/fairystockfish/recipe.py`)

No `make`: the makefile only supplies the list of sources (`SRCS` in `src/Makefile`, 29 files); its NDK level
(`aarch64-linux-android21-clang++`) does not apply here. The flags are those of `src/Makefile` with `COMP=ndk` and the
default build (`largeboards=no`, `nnue=no`, `all=no`; no PGO), plus `-Wl,-z,max-page-size=16384`. The working directory
is `src/`. For each ABI:

1. Compile each file of `SRCS`, in this order, separately:
   `clang++ --target=<triple>24 <cxx> [<misc.cpp> for misc.cpp only] -c src/<file> -o <obj>`
2. Link, with the objects **before** the flags of the linker (as in the makefile; `-lm -latomic` come after them):
   `clang++ --target=<triple>24 -o fairystockfish <obj in the order of SRCS> <ld>`
3. `llvm-strip --strip-all fairystockfish -o libfairystockfish.so`

Triple: `aarch64-linux-android` (arm64-v8a), `x86_64-linux-android` (x86_64).

| ABI | `<cxx>` (`<ld>` = `-static-libstdc++ -pie -lm -latomic -Wl,-z,max-page-size=16384 <cxx>`) |
|---|---|
| arm64-v8a | `-Wall -Wcast-qual -fno-exceptions -std=c++17 -Wno-profile-instr-out-of-date -DNNUE_EMBEDDING_OFF -stdlib=libc++ -fPIE -DUSE_PTHREADS -DNDEBUG -O3 -fno-strict-aliasing -DIS_64BIT -DUSE_POPCNT -DUSE_NEON -flto` |
| x86_64 | `-Wall -Wcast-qual -fno-exceptions -std=c++17 -Wno-profile-instr-out-of-date -DNNUE_EMBEDDING_OFF -stdlib=libc++ -fPIE -DUSE_PTHREADS -DNDEBUG -O3 -fno-strict-aliasing -DIS_64BIT -msse -msse3 -mpopcnt -DUSE_POPCNT -DUSE_SSE41 -msse4.1 -DUSE_SSSE3 -mssse3 -DUSE_SSE2 -msse2 -flto` |

**Fixed date** (`<misc.cpp>`): `-Wno-builtin-macro-redefined -D__DATE__="Nov  5 2026"`. Fairy-Stockfish calls itself
`Fairy-Stockfish <DDMMYY>` after `__DATE__` (`engine_info` in `src/misc.cpp`, the only source with this macro). The
recipe sets the day of the commit time from the pin (`source.time`, UTC), in the form of clang (day padded with a space,
as with `SOURCE_DATE_EPOCH`). So the program reports `id name Fairy-Stockfish 051126` on every build day.

Result: a standalone program (PIE, `PT_INTERP` `/system/bin/linker64`, libc++ linked statically, NEEDED only `libc.so`,
`libm.so`, `libdl.so`, all `PT_LOAD` with `p_align` 16384). In an app package it is stored as
`lib/<abi>/libfairystockfish.so`; the app has it unpacked with `useLegacyPackaging = true` and starts it as a separate
process that speaks UCI over stdin and stdout. Variants other than the built-in ones are read from a file at run time
(`setoption name VariantPath`).

## Expected programs

<!-- es:expected -->

**The rebuild is byte-identical** with the NDK for Windows (`windows-x86_64`), checked on 2026-12-30: the build in the
repository and the build from the unpacked source package (another folder, `--offline`) both gave the values above.
Results with the NDK for Linux are listed in the README of https://github.com/chessCoreXY/engine-sources as soon as they
are checked. Fairy-Stockfish embeds the version line of the compiler, which is longer in the NDK for Linux (see Tools);
the program built there is therefore expected to differ in this text.

The programs (arm64-v8a 1,476,416 B, `6806e8ec…`; x86_64 1,534,904 B, `e6c66b5c…`) are identical to an earlier build
of the same sources in another folder, which used `SOURCE_DATE_EPOCH` instead of the macro above. The stripped programs
contain no local path. The GPL does not require a byte-identical rebuild, only the complete sources and scripts.

## Without this tool

`make` in `src/` with `COMP=ndk` uses the wrappers of the NDK with the API level of the makefile (for `ARCH=armv8`
`aarch64-linux-android21-clang++`), the date of the build day and no `-Wl,-z,max-page-size=16384`; the result is an
equivalent program with different bytes.
