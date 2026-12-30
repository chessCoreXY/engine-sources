<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: how to rebuild Texel for Android (part of the source package) -->

# Rebuilding Texel for Android

Texel 1.12, tag `1.12`, commit `bd5698c67f3c1841db623296cfd49d4a37abd5a3` (2025-01-05), tree
`6ba3588a7f30e8ded86346871241b6e0f23b14a2`, unmodified, no patches. The net `nndata.tbin.compr` (6,528,592 B) is part of
the tree and is embedded.

**Left out:** `app/bookgui/ChessCases.ttf`, a font without a licence statement that only the separate program `bookgui`
needs (reason in `OMITTED` in the source package). The tree without it has the tree id
`54c06fafe76af78ccb365e73fcbdfea5d41e4251`.

## Tools

- Android NDK **30.0.16248370** (r30). Version line of clang: `Android (16134705, based on r574158c) clang version
  21.0.0 (https://android.googlesource.com/toolchain/llvm-project 9f872551d3c681d06fd303b36f16ed5c274735eb)`
  (NDK for Windows). The NDK for Linux has the same revision, but its line starts with `Android (16134705, +pgo, +bolt,
  +lto, +mlgo, based on r574158c)`; the tool then shows the hint `ndk.clang` and continues
- CMake **3.22.1** with Ninja, both from the package `cmake;3.22.1` of the Android SDK
- API level **24**
- Python 3.12 or newer (standard library only); Git only if the sources come from a clone

## Rebuilding from this source package

In the unpacked folder (it contains `store/`, `engine-sources/` and `SHA256SUMS`):

```
python3 -I -B engine-sources/es.py build texel --store store --offline --out out/jniLibs --reference record.json --strict
```

(On Windows `python` instead of `python3`.) The NDK is found through `--ndk <folder>`, `--sdk <folder>`,
`ANDROID_HOME`, `ANDROID_SDK_ROOT` or the default folder of the Android SDK; with a separately unpacked NDK add
`--ndk <folder>`. `--jobs <n>` limits the number of parallel compilers. The messages of the tool are in German.

CMake and Ninja are taken from the SDK only: `<sdk>/cmake/3.22.1/bin/`.

`build` first checks all files against `SHA256SUMS` (otherwise `source.sums_mismatch`, exit code 4), then computes the
Git tree id of `store/texel/src` from the files; it must be `54c06fafe76af78ccb365e73fcbdfea5d41e4251` (otherwise exit
code 4). It then builds each ABI to `out/jniLibs/<abi>/libtexel.so` and shows size, sha256, ELF header and NEEDED. With
`--reference record.json` it compares the result with the build record of this package: `gleich` means identical,
`anders` means different; with `--strict` a difference is exit code 1. Without `--reference` it only builds.

## What the recipe does (`engine-sources/texel/recipe.py`)

Texel's own CMake, target `texel`, with the options from `build.sh` of the author (variant "Android 64-bit with NEON";
x86_64 like "win64_ssse3", with POPCNT). For each ABI, in a freshly emptied folder `<work>/texel/<abi>/cmake`:

1. `cmake -S store/texel/src -B <folder> -G Ninja -DCMAKE_MAKE_PROGRAM=<ninja>
   -DCMAKE_TOOLCHAIN_FILE=<ndk>/build/cmake/android.toolchain.cmake <options>`
2. `cmake --build <folder> --target texel -j <n>`
3. `llvm-strip --strip-all <folder>/texel -o libtexel.so`

| ABI | `<options>` |
|---|---|
| arm64-v8a | `-DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-24 -DANDROID_STL=c++_static -DCMAKE_BUILD_TYPE=Release -DUSE_CTZ=on -DUSE_PREFETCH=on -DUSE_NEON=on -DCMAKE_C_FLAGS="-ffile-prefix-map=<src>=texel" -DCMAKE_CXX_FLAGS="-ffile-prefix-map=<src>=texel" -DCMAKE_EXE_LINKER_FLAGS=-Wl,--build-id=none` |
| x86_64 | `-DANDROID_ABI=x86_64 -DANDROID_PLATFORM=android-24 -DANDROID_STL=c++_static -DCMAKE_BUILD_TYPE=Release -DUSE_CTZ=on -DUSE_PREFETCH=on -DUSE_SSSE3=on -DUSE_POPCNT=on -DCMAKE_C_FLAGS="-ffile-prefix-map=<src>=texel" -DCMAKE_CXX_FLAGS="-ffile-prefix-map=<src>=texel" -DCMAKE_EXE_LINKER_FLAGS=-Wl,--build-id=none` |

`<src>` is the folder of the sources (`store/texel/src`, absolute, with `/`). The quotation marks belong to the value:
CMake puts it into the command line unchanged, and a folder with a space would otherwise break the build. The other
flags (`-g`, `-O3`, `-fPIC`, `-std=c++11`, `-Wl,--gc-sections` and so on) come from the toolchain file of the NDK and
from Texel's CMakeLists.

Two additions to the build of the author, both only for the rebuild:

- **`-ffile-prefix-map=<src>=texel`:** Texel's CMake removes `NDEBUG`, so the asserts stay on and 13 source paths
  (`__FILE__`) are in the program. With this option they read `texel/lib/texellib/…` instead of the local folder.
- **`-Wl,--build-id=none`:** the toolchain file sets `-Wl,--build-id=sha1`. That build id is a hash over the unstripped
  program with its debug data, which name the build folder and the place of the NDK. Two builds in different folders
  differed only in these 20 bytes.

Result: a standalone program (PIE, `PT_INTERP` `/system/bin/linker64`, libc++ linked statically, NEEDED
only `libc.so`, `libm.so`, `libdl.so`, all `PT_LOAD` with `p_align` 16384).
In an app package it is stored as `lib/<abi>/libtexel.so`; the app has it unpacked with `useLegacyPackaging = true`
and starts it as a separate process that speaks UCI over stdin and stdout. The large opening book
`texelbook.bin` is not in the program; Texel reads it only if the option `BookFile` is set.

## Expected programs

<!-- es:expected -->

**The rebuild is byte-identical** with the NDK for Windows (`windows-x86_64`), checked on 2026-12-30: the build in the
repository and the build from the unpacked source package (another folder, `--offline`) both gave the values above.
Results with the NDK for Linux are listed in the README of https://github.com/chessCoreXY/engine-sources as soon as they
are checked.

The stripped programs contain no local path. The GPL does not require a byte-identical rebuild, only the complete
sources and scripts.

## Without this tool

`build.sh` of the author, or a CMake call with the options above but without the two additions, gives an equivalent
program with different bytes (paths, build id).
