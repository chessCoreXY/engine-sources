<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: how to rebuild Rodent IV for Android (part of the source package) -->

# Rebuilding Rodent IV for Android

Rodent IV 0.33, commit `e8d84c8c8c189a1cf4eb27c578fc573af3b916d2` (2021-04-29, branch `master`, no tag), tree
`5d9acaa6f9125f3ef0dc1cf8275a4e6914d81340`. Modified: four patches (`rodent/patches/`) and a replacement header
(`rodent/compat/wordexp.h`). No net. Run-time data: `books/` and `personalities/` as folder `rodent4`.

## Tools

- Android NDK **30.0.16248370** (r30). Version line of clang: `Android (16134705, based on r574158c) clang version
  21.0.0 (https://android.googlesource.com/toolchain/llvm-project 9f872551d3c681d06fd303b36f16ed5c274735eb)`
  (NDK for Windows). The NDK for Linux has the same revision, but its line starts with `Android (16134705, +pgo, +bolt,
  +lto, +mlgo, based on r574158c)`; the tool then shows the hint `ndk.clang` and continues
- API level **24** (`--target=<triple>24`)
- Python 3.12 or newer (standard library only); Git for the patches (`git apply`, no repository needed)

Nothing else is needed: no `make`, no CMake, no other packages.

## Rebuilding from this source package

In the unpacked folder (it contains `store/`, `engine-sources/` and `SHA256SUMS`):

```
python3 -I -B engine-sources/es.py build rodent --store store --offline --out out/jniLibs --data-out out/data --reference record.json --strict
```

(On Windows `python` instead of `python3`.) The NDK is found through `--ndk <folder>`, `--sdk <folder>`,
`ANDROID_HOME`, `ANDROID_SDK_ROOT` or the default folder of the Android SDK; with a separately unpacked NDK add
`--ndk <folder>`. `--jobs <n>` limits the number of parallel compilers. The messages of the tool are in German.

`build` first checks all files against `SHA256SUMS` and computes the Git tree id of `store/rodent/src` from the files.
If files are missing there according to `OMITTED` (`mac/rodentIV` in both data sets, with `minimal` also 21 books),
`keptTree` from the pin applies instead of the tree. It then applies the patches to a working copy
(`.work/rodent/tree`; the store stays unchanged) and checks the patched tree against `patchedTree`. It builds each ABI
to `out/jniLibs/<abi>/librodent4.so` and writes the run-time data to `out/data/rodent4/` with the index
`out/data/rodent4.json` (identical to `DATA.json` in the package). With `--reference record.json` it compares the
programs with the build record of this package: `gleich` means identical, `anders` means different; with `--strict` a
difference is exit code 1. Without `--reference` it only builds.

## What the recipe does (`engine-sources/rodent/recipe.py`)

No `make`; `sources/Makefile` only supplies the flags (and compiles `src/*.cpp`). For each ABI:

1. Compile each file `sources/src/*.cpp`, sorted by name, separately:
   `clang++ --target=<triple>24 <cxx> -c sources/src/<file> -o <obj>`
2. Link: `clang++ --target=<triple>24 <ld> -o rodent4 <obj in the same order>`
3. `llvm-strip --strip-all rodent4 -o librodent4.so`

The working directory for 1 and 2 is `sources/` of the patched working copy. `<compat>` is the folder
`engine-sources/rodent/compat` with `wordexp.h`. Without `-DANDROID`: the Android branch of Rodent looks for the data in
the fixed folder `/sdcard/Rodent4/`. The Linux branch reads `RODENT4HOME` (the folder with `books/` and
`personalities/`), but needs `<wordexp.h>`, which Bionic does not have; `wordexp.h` replaces it (without expansion: the
value is one word). Without `-DBOOKPATH` from the makefile.

| ABI | `<cxx>` (`<ld>` = `-pthread -static-libstdc++ -pie`) |
|---|---|
| arm64-v8a | `-O3 -std=c++14 -DNDEBUG -fno-rtti -finline-functions -w -pthread -fPIE -I<compat>` |
| x86_64 | `-O3 -std=c++14 -DNDEBUG -fno-rtti -finline-functions -w -pthread -msse4.1 -mpopcnt -fPIE -I<compat>` |

Triple: `aarch64-linux-android` (arm64-v8a), `x86_64-linux-android` (x86_64). Result: a standalone program (PIE,
`PT_INTERP` `/system/bin/linker64`, libc++ linked statically, NEEDED only `libc.so`, `libm.so`, `libdl.so`, all
`PT_LOAD` with `p_align` 16384). In an app package it is stored as `lib/<abi>/librodent4.so`; the app starts it as a
separate process with `RODENT4HOME=<folder of the data>`.

## Patches

| File | Changes | Why |
|---|---|---|
| `patches/rodent-think-thread.patch` | `sources/src/rodent.h` | The search thread received only a reference to the pointer to the position and later read foreign memory: a crash or an impossible move |
| `patches/rodent-stdin-eof.patch` | `sources/src/uci.cpp` | The end of input called `exit()` in the reading thread while a search was running: a crash; now it acts like `quit` |
| `patches/rodent-slowdown-clock.patch` | `sources/src/search.cpp` | The slowdown (`UCI_LimitStrength`) read the clock at every node; where that is expensive (x86_64 emulator without a vDSO clock), throttled searches took many times as long. Now about 1000 times per second |
| `patches/rodent-book-names.patch` | `personalities/deborah.txt`, `personalities/spassky.txt`, `personalities/strangler.txt` | Data only: these three named a guide book that does not exist under that name, and played from the main book only; now the exact spelling |

All four are under `GPL-3.0-or-later` and carry their date (2026-11-07, the last two 2026-11-16), the reason and the
measurements in the header. They are applied in the order think-thread, stdin-eof, slowdown-clock, book-names. The
sources have LF line endings. `CHANGES` in the source package lists every changed file with its sha256 before and after.

## Run-time data and data sets

`books/` and `personalities/` at the commit, without the four files `#readme.txt` (the character `#` does not work in
asset names; the authors are listed in `NOTICE`). `dataset` in `rodent/pin.json` selects the books:

| `dataset` | Data | Source package |
|---|---|---|
| `full` (default) | 86 files, 71,593,155 B: 47 books, 39 personality files | tree without `mac/rodentIV` (`OMITTED`) |
| `minimal` | 65 files, 17,112,979 B: without the 21 books for which no source states a licence | also without these 21 books (`OMITTED`) |

The numbers apply to the data after `rodent-book-names.patch` (`deborah.txt` becomes 6 B shorter).

**The 21 third-party books.** For the books `players/ph-*`, `guide/ph-*` (Pawel Hase), `players/rj-*` (Rob Robinson),
`players/bn-*` (Brendan J. Norman) and `guide_960.bin` (author unknown) no source states a licence. They are part of the
public upstream repository and are passed on unchanged with `full`; that says nothing about the rights of their authors.
In `NOTICE` and in the pin they are listed as `NOASSERTION`. Whoever wants to pass on only files with a stated licence
sets `dataset` to `minimal`: the 21 books are then missing in the store, in the data and in the source package, and the
program stays the same. 19 personalities then use the main book instead of their second book, and Chess960 is played
without a guide book.

`mac/rodentIV` is a prebuilt program for macOS; which state of the sources it was built from cannot be checked, and it
is not needed for the build.

One personality, swapper, still names a guide book that does not exist (`guide/guide.bin`). It is not listed in
`personalities/basic.ini` and stays as it is; Rodent skips a missing book without an error.

## Expected programs

<!-- es:expected -->

**The rebuild is byte-identical**, checked on 2026-12-29 with the NDK for Windows (`windows-x86_64`) and with the NDK for
Linux (`linux-x86_64`, Ubuntu 26.04): the build in the repository and the builds from the unpacked source package
(another folder, no network) gave the values above, and the same run-time data. The stripped programs contain no local
path. The NDK for macOS is unchecked.

The headers of the patch files and of `wordexp.h` do not change the program; what counts is the patched tree
(`patchedTree`), and `rodent-book-names.patch` changes data only. The GPL does not require a byte-identical rebuild,
only the complete sources and scripts.

## Without this tool

Apply the patches with `git apply` in `store/rodent/src`, then compile in `sources/` with the flags above; `-I` must
point to a folder with `wordexp.h`. The `make` of Rodent uses `-DBOOKPATH` and `-g` and therefore produces different
bytes.
