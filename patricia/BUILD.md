<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: how to rebuild Patricia for Android (part of the source package) -->

# Rebuilding Patricia for Android

Patricia 5.1, commit `67d83d7056801cfab868872d27b99d192488a316` (2026-09-12, branch `main`, after the tag `5.1`), tree
`cd61206c85d435312fbd45e234490739b508c408`. Modified: three patches (`patricia/patches/`). The three nets are part of
the tree (`engine/nets/`) and are embedded. No run-time data.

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
python3 -I -B engine-sources/es.py build patricia --store store --offline --out out/jniLibs --reference record.json --strict
```

(On Windows `python` instead of `python3`.) The NDK is found through `--ndk <folder>`, `--sdk <folder>`,
`ANDROID_HOME`, `ANDROID_SDK_ROOT` or the default folder of the Android SDK; with a separately unpacked NDK add
`--ndk <folder>`. `--jobs <n>` limits the number of parallel compilers. The messages of the tool are in German.

`build` first checks all files against `SHA256SUMS`. Three files of the tree are not in the package (`OMITTED`, below);
therefore the Git tree id of `store/patricia/src` is compared with `keptTree` from the pin
(`dae4c12b4b062a37f00fb965e8184d969bb9f8ed`). It then applies the patches to a working copy (`.work/patricia/tree`; the
store stays unchanged), checks the patched tree against `patchedTree` and builds each ABI to
`out/jniLibs/<abi>/libpatricia.so`. With `--reference record.json` it compares the result with the build record of this
package: `gleich` means identical, `anders` means different; with `--strict` a difference is exit code 1. Without
`--reference` it only builds.

## Files left out

Not needed to build or run, and therefore neither in the store nor in the source package (`source.exclude` in the pin).
With the blob ids the full tree of the commit can be computed again:

| File | Bytes | Blob (mode 100644) | Content |
|---|---|---|---|
| `gui/Patricia-Linux.zip` | 13,212,353 | `af510b96ced37ccc21e278ca26d11e576dba4c43` | prebuilt program with a user interface, third-party libraries without licence texts |
| `gui/Patricia-Windows.zip` | 11,807,726 | `b9c2c7f8fa2a22d74673a2366a7c5e095bb33957` | the same for Windows |
| `Patricia_logo.png` | 398,488 | `8422334396b9f600da0d71a606026ba0c1e79d1b` | logo, origin unknown |

## What the recipe does (`engine-sources/patricia/recipe.py`)

No `make`; `engine/Makefile` supplies the sources (`SOURCES`) and the flags of the target `aarch64`. For each ABI:

1. `clang++ --target=<triple>24 <cxx> -c engine/src/patricia.cpp -o <obj>`
2. `clang++ --target=<triple>24 <cxx> -x c++ -c engine/src/fathom/src/tbprobe.c -o <obj>` (the makefile also compiles
   this file with clang++ as C++)
3. Link: `clang++ --target=<triple>24 <ld> -o patricia <obj of 1> <obj of 2>`
4. `llvm-strip --strip-all patricia -o libpatricia.so`

The working directory for 1 to 3 is `engine/` of the patched working copy: incbin embeds `nets/fingolfin.nnue`,
`nets/finarfin.nnue` and `nets/feanor.nnue` (1,579,010 B each) relative to the working directory (`engine/src/nnue.h`).
Without `-march=native`/`-mcpu=native`; Patricia has SIMD code only for AVX2 and AVX-512, otherwise the compiler
vectorises on its own.

| ABI | `<cxx>` (`<ld>` = `-pthread -static-libstdc++ -pie`) |
|---|---|
| arm64-v8a | `-O3 -std=c++20 -ffast-math -pthread -DNDEBUG -fPIE` |
| x86_64 | `-O3 -std=c++20 -ffast-math -pthread -DNDEBUG -msse4.1 -mpopcnt -fPIE` |

Triple: `aarch64-linux-android` (arm64-v8a), `x86_64-linux-android` (x86_64).

Result: a standalone program (PIE, `PT_INTERP` `/system/bin/linker64`, libc++ linked statically, NEEDED
only `libc.so`, `libm.so`, `libdl.so`, all `PT_LOAD` with `p_align` 16384).
In an app package it is stored as `lib/<abi>/libpatricia.so`; the app has it unpacked with `useLegacyPackaging = true`
and starts it as a separate process that speaks UCI over stdin and stdout.

## Patches

| File | Changes | Why |
|---|---|---|
| `patches/patricia-stop-race.patch` | `engine/src/search.h`, `engine/src/uci.h` | The stop flag was reset only in the search thread; a `stop` right after `go` was lost |
| `patches/patricia-quit-eof.patch` | `engine/src/uci.h` | `quit` and the end of input during a search: a crash; now the search is stopped first |
| `patches/patricia-go-nodes.patch` | `engine/src/uci.h` | `go nodes N` without a time limit: the time limit overflowed in `int`; built with clang from the NDK the program slept for many hours after N nodes. Now computed in 64 bits |

All three are under MIT and carry their date (2026-11-07, the third 2026-11-16), the reason and the measurements in the
header. They are applied in this order: the third one changes the line right before a section of the first one. The
sources have CRLF, the patch files LF (`newline: crlf` in the pin; `es.py` gives the sections CRLF before applying
them). `CHANGES` in the source package lists every changed file with its sha256 before and after.

The smoke test (`es.py smoke`, needs an Android device or emulator) checks the third patch with its first search:
`position startpos`, `go nodes 100000`, expected `bestmove e2e4`. That search ends at the node limit; without the patch
no `bestmove` would come. The header of the patch has the numbers.

## Licence

Patricia is under MIT (`COPYING` in the source package). One part of it, the class `Barrier` in `engine/src/utils.h`,
was provided by Ciekce, the author of Stormphrax, where the same class is under GPL-3.0-or-later. No explicit statement
was found that puts it under MIT for Patricia. As a precaution this package satisfies both readings: it contains the
complete sources, the text of the GPL and the name of the author, and the program as a whole may also be used, changed
and shared under GPL-3.0-or-later.

## Expected programs

<!-- es:expected -->

**The rebuild is byte-identical** with the NDK for Windows (`windows-x86_64`), checked on 2026-12-30: the build in the
repository and the build from the unpacked source package (another folder, `--offline`) both gave the values above.
Results with the NDK for Linux are listed in the README of https://github.com/chessCoreXY/engine-sources as soon as they
are checked.

The programs are identical to an earlier build of the same sources with the same three patches in another folder. The
headers of the patch files do not change the program; what counts is the patched tree (`patchedTree`). The stripped
programs contain no local path.

## Without this tool

Apply the patches with CRLF in the lines of the sections (the header lines stay as they are), then compile in the folder
`engine/` with the flags above. `make` in `engine/` uses `-march=native` and therefore produces different bytes.
