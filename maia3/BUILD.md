<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: how to rebuild maia3-onnx-uci for Android (part of the source package) -->

# Rebuilding maia3-onnx-uci for Android

maia3-onnx-uci 0.1.0, an unofficial UCI program for the Maia 3 models (derived from maia3, UofT CSSLab), tag `v0.1.0`,
commit `beeef8ada72383b5c5228d6317b9d7bba8f7d63e` (2026-12-30), tree `ecb1325f78ec29aed91e53a92dec49d600bcd1ae`, unmodified, no patches.
Licence AGPL-3.0-only. Nothing is left out: all 207 files of the commit are in the source package.

**Not part of the program:** ONNX Runtime (loaded at run time with `dlopen`, C API 17, so 1.17 or newer) and the models
(read as files). Size and sha256 of both are listed under `runtime` in the pin. The sources that belong to them (ONNX
Runtime with its dependencies, the checkpoints, the converted models, maia3) are listed under `companionSources` in the
pin and in `NOTICE`; they are attached to the release `v0.1.0` of https://github.com/chessCoreXY/maia3-onnx-uci.

## Tools

- Android NDK **30.0.16248370** (r30). Version line of clang: `Android (16134705, based on r574158c) clang version
  21.0.0 (https://android.googlesource.com/toolchain/llvm-project 9f872551d3c681d06fd303b36f16ed5c274735eb)` (NDK for
  Windows). The NDK for Linux has the same revision, but its line starts with `Android (16134705, +pgo, +bolt, +lto,
  +mlgo, based on r574158c)`; the tool then shows the hint `ndk.clang` and continues
- API level **24** (`--target=<triple>24`)
- Python 3.12 or newer (standard library only); Git only if the sources come from a clone

## Rebuilding from this source package

In the unpacked folder (it contains `store/`, `engine-sources/` and `SHA256SUMS`):

```
python3 -I -B engine-sources/es.py build maia3 --store store --offline --out out/jniLibs --reference record.json --strict
```

(On Windows `python` instead of `python3`.) The NDK is found through `--ndk <folder>`, `--sdk <folder>`,
`ANDROID_HOME`, `ANDROID_SDK_ROOT` or the default folder of the Android SDK; with a separately unpacked NDK add
`--ndk <folder>`. `--jobs <n>` limits the number of parallel compilers. The messages of the tool are in German.

`build` first checks all files against `SHA256SUMS` (otherwise `source.sums_mismatch`, exit code 4) and then computes the
Git tree id of `store/maia3/src` from the files; it must be `ecb1325f78ec29aed91e53a92dec49d600bcd1ae`
(otherwise exit code 4). It then builds each ABI to `out/jniLibs/<abi>/libmaia3.so`. With `--reference record.json` it
compares the result with the build record of this package: `gleich` means identical, `anders` means different; with
`--strict` a difference is exit code 1. Without `--reference` it only builds.

## What the recipe does (`engine-sources/maia3/recipe.py`)

The same calls as `tools/android_build.py` in the source tree, without CMake and without `make`. For each ABI:

1. Compile every file of `SRCS` in `src/sources.mk`, in this order:
   `clang++ --target=<triple>24 <cxx> -c src/<file> -o <obj>`
2. Link: `clang++ --target=<triple>24 <ld> <obj in the order of SRCS> -ldl -o maia3`
3. `llvm-strip --strip-all maia3 -o libmaia3.so`

The working folder for 1 and 2 is the root of the source tree (`store/maia3/src`): `-I` stays relative, and no path gets
into the program. `-ldl` comes **after** the objects: before them, lld stores the dynamic symbols in another order
(measured: the same size, some hundred other bytes). Triple: `aarch64-linux-android` (arm64-v8a), `x86_64-linux-android`
(x86_64). Both ABIs have the same flags:

| | Flags |
|---|---|
| `<cxx>` | `-std=c++17 -stdlib=libc++ -O2 -DNDEBUG -D_FORTIFY_SOURCE=2 -Wall -Wextra -Wpedantic -fPIE -fno-exceptions -fno-rtti -ffp-contract=off -ffunction-sections -fdata-sections -Isrc -Ithird_party/onnxruntime -Werror` |
| `<ld>` | `-static-libstdc++ -pie -Wl,-z,max-page-size=16384 -Wl,-z,now -Wl,-z,relro -Wl,--gc-sections` |

Result: a standalone program (PIE, BIND_NOW, RELRO, `PT_INTERP` `/system/bin/linker64`, libc++ linked statically, NEEDED
only `libdl.so`, `libm.so` and `libc.so`, all `PT_LOAD` with `p_align` 16384, no RUNPATH). In an app package it is stored
as `lib/<abi>/libmaia3.so`, next to `lib/<abi>/libonnxruntime.so`; the app has both unpacked with
`useLegacyPackaging = true` and starts the program as a separate process that speaks UCI over stdin and stdout. The
model is given with `--model-file <path>`.

## Expected programs

<!-- es:expected -->

**The rebuild is byte-identical** with the NDK for Windows (`windows-x86_64`), checked on 2026-12-30: the build in the
repository and the build with `tools/android_build.py` of the program at the same commit gave the values above; the
latter is stored as `engine-sources/maia3/records/v0.1.0-imported.json`. Results with the NDK for Linux are listed in the
README of https://github.com/chessCoreXY/engine-sources as soon as they are checked.

The stripped programs contain no local path.

## Without this tool

`python3 -I -B tools/android_build.py --ndk <NDK>` in the source tree builds the same programs to `out/android/<abi>/`.
Use a copy of `store/maia3/src` for it: the output folder is made inside the tree, and `es.py` afterwards refuses a tree
with additional files. This is also the way to build **changed** sources, because `es.py` accepts only the pinned ones.
For Windows, Linux and the Raspberry Pi: CMake or `test/posix.mk` (README of the program).
