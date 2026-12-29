<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: how to rebuild Stockfish for Android (part of the source package) -->

# Rebuilding Stockfish for Android

Stockfish 19, tag `sf_19`, commit `edb0d9db6731067ec50ce619ff372b463bc4dd5d` (2026-09-05), tree
`418af042b3c0aade628c1c98f13942659e67e64d`, unmodified, no patches. Embedded net `nn-1a298aa575a0.nnue`
(98,511,183 B, sha256 `1a298aa575a085434d29027978dc36867fe9c5bcea9376654b7a8eba1e52dfc2`).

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
python3 -I -B engine-sources/es.py build stockfish --store store --offline --out out/jniLibs --reference record.json --strict
```

(On Windows `python` instead of `python3`.) The NDK is found through `--ndk <folder>`, `--sdk <folder>`,
`ANDROID_HOME`, `ANDROID_SDK_ROOT` or the default folder of the Android SDK; with a separately unpacked NDK add
`--ndk <folder>`. `--jobs <n>` limits the number of parallel compilers. The messages of the tool are in German.

`build` first checks all files against `SHA256SUMS` (otherwise `source.sums_mismatch`, exit code 4), then computes the
Git tree id of `store/stockfish/src` from the files; it must be `418af042b3c0aade628c1c98f13942659e67e64d` (otherwise
`source.tree_mismatch`, exit code 4). It then builds each ABI to `out/jniLibs/<abi>/libstockfish.so` and shows size,
sha256, ELF header and NEEDED. With `--reference record.json` it compares the result with the build record of this
package: `gleich` means identical, `anders` means different; with `--strict` a difference is exit code 1. Without
`--reference` it only builds.

The package itself (`.tar.gz`) is packed with a fixed time, sorted and without user names. Its gzip bytes depend on the
zlib of the Python that created it; what can be compared byte for byte is `SHA256SUMS` and the unpacked tar, not
necessarily the `.tar.gz` file. The sha256 published next to the package is authoritative.

## What the recipe does (`engine-sources/stockfish/recipe.py`)

No `make`: the makefile only supplies the list of sources (`SRCS` in `src/Makefile`); its NDK level
(`…-android29-clang++`) does not apply here. For each ABI:

1. Compile each file of `SRCS`, in this order, separately:
   `clang++ --target=<triple>24 <cxx> [-DGIT_SHA=edb0d9db -DGIT_DATE=20260905 for misc.cpp only] -c src/<file> -o <obj>`
2. Link: `clang++ --target=<triple>24 <ld> -o stockfish <obj in the order of SRCS>`
3. `llvm-strip --strip-all stockfish -o libstockfish.so`

The working directory for 1 and 2 is the folder with the net (`store/stockfish/nets`): incbin embeds the net during the
LTO link, relative to the working directory. Triple: `aarch64-linux-android` (arm64-v8a), `x86_64-linux-android`
(x86_64).

| ABI | `<cxx>` (`<ld>` = `-static-libstdc++ <cxx> -pie`) |
|---|---|
| arm64-v8a | `-Wall -Wcast-qual -fno-exceptions -std=c++17 -stdlib=libc++ -DNDEBUG -O3 -funroll-loops -DIS_64BIT -DUSE_POPCNT -DUSE_NEON=8 -DARCH=armv8 -flto=full -fPIE -Xclang -mllvm -Xclang -inline-threshold=500` |
| x86_64 | `-Wall -Wcast-qual -fno-exceptions -std=c++17 -stdlib=libc++ -DNDEBUG -O3 -funroll-loops -DIS_64BIT -msse -msse3 -mpopcnt -DUSE_POPCNT -DUSE_SSE41 -msse4.1 -DUSE_SSSE3 -mssse3 -DUSE_SSE2 -msse2 -DARCH=x86-64-sse41-popcnt -flto=full -fPIE -Xclang -mllvm -Xclang -inline-threshold=500` |

Result: a standalone program (PIE, `PT_INTERP` `/system/bin/linker64`, libc++ linked statically, NEEDED only `libc.so`,
`libm.so`, `libdl.so`, all `PT_LOAD` with `p_align` 16384). In an app package it is stored as
`lib/<abi>/libstockfish.so`; the app has it unpacked with `useLegacyPackaging = true` and starts it as a separate
process that speaks UCI over stdin and stdout.

## Expected programs

<!-- es:expected -->

**With the NDK for Windows** (`windows-x86_64`) the rebuild is byte-identical, checked on 2026-12-29: the build in the
repository and the build from the unpacked source package (another folder, `--offline`) both gave the values above. The
stripped programs contain no local path.

**With the NDK for Linux** (`linux-x86_64`) the programs are 64 bytes larger, checked on the same day in Ubuntu 26.04
from the unpacked source package without a network:

| ABI | bytes | sha256 |
|---|---|---|
| arm64-v8a | 99710488 | `ca3c500e659cce5ef349ff7ab95aa85f4d58a52c63285a1ad9139cb12197906b` |
| x86_64 | 99748288 | `8b54f0e6d56046240faa196b4701d5d79edde573d0637bef4e92aea6f3805b69` |

The only cause is a text: Stockfish embeds the version line of the compiler (`__VERSION__`), and that line is longer in
the NDK for Linux (see Tools). In a test build under Linux with nothing but this line set to the text of the NDK for
Windows, both programs were byte-identical to the table of expected programs. With `--strict` the comparison under Linux
therefore ends with exit code 1 (`build.not_reproducible`). The NDK for macOS is unchecked.

The GPL does not require a byte-identical rebuild, only the complete sources and scripts.

## Without this tool

Put the net into `store/stockfish/src/src/`; then the `make` of Stockfish (through `scripts/net.sh`) downloads nothing.
That way uses the flags and the API level of the makefile and therefore produces different bytes.
