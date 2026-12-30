<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: how to rebuild CT800 for Android (part of the source package) -->

# Rebuilding CT800 for Android

CT800 V1.46, the UCI version, unmodified, no patches. The source is the zip of the author,
`https://www.ct800.net/downloads/ct800-v1.46.zip` (4,181,011 B, sha256
`61647c7146fd8b3219c36dc987130d92be9f0fe37d494bb41aee192c930aa1c6`). Unpacked it has 201 files; the checksum of the
file list is `sha256:3b19594f0d0a7c7b1754dc944d0b97db0a3c1e74e9f3abb6d6d021e8e52d9370`.

**Left out:** 140 files (patterns in `source.exclude` in the pin; list and reason in `OMITTED` in the source package):
third-party fonts, a third-party UCI description without a licence statement, prebuilt programs, the STM32 firmware and
its tools. 61 files remain, checksum `sha256:a609231c52ec573523fcbb0c0e77674ef4b0afb2c76f7f016769028a484b3e2e`. The zip
itself is not in the source package; the rebuild does not need it.

## Tools

- Android NDK **30.0.16248370** (r30). Version line of clang: `Android (16134705, based on r574158c) clang version
  21.0.0 (https://android.googlesource.com/toolchain/llvm-project 9f872551d3c681d06fd303b36f16ed5c274735eb)`
  (NDK for Windows). The NDK for Linux has the same revision, but its line starts with `Android (16134705, +pgo, +bolt,
  +lto, +mlgo, based on r574158c)`; the tool then shows the hint `ndk.clang` and continues
- API level **24** (`--target=<triple>24`)
- Python 3.12 or newer (standard library only)

Nothing else is needed: no `make`, no CMake, no other packages.

## Rebuilding from this source package

In the unpacked folder (it contains `store/`, `engine-sources/` and `SHA256SUMS`):

```
python3 -I -B engine-sources/es.py build ct800 --store store --offline --out out/jniLibs --reference record.json --strict
```

(On Windows `python` instead of `python3`.) The NDK is found through `--ndk <folder>`, `--sdk <folder>`,
`ANDROID_HOME`, `ANDROID_SDK_ROOT` or the default folder of the Android SDK; with a separately unpacked NDK add
`--ndk <folder>`. `--jobs <n>` limits the number of parallel compilers. The messages of the tool are in German.

`build` first checks all files against `SHA256SUMS` (otherwise `source.sums_mismatch`, exit code 4), then computes the
checksum of the file list of `store/ct800/src`; it must be `sha256:a609231c…` (otherwise exit code 4). It then builds
each ABI to `out/jniLibs/<abi>/libct800.so` and shows size, sha256, ELF header and NEEDED. With `--reference
record.json` it compares the result with the build record of this package: `gleich` means identical, `anders` means
different; with `--strict` a difference is exit code 1. Without `--reference` it only builds.

## What the recipe does (`engine-sources/ct800/recipe.py`)

The scripts of the zip are not executed. The list of files and the flags come from
`source/application-uci/make_ct800_android.sh`; the differences: no `-Werror` (newer clang warnings must not break the
build), plus `-DNDEBUG` and the CPU level; stripping is a separate step. For each ABI, working directory
`source/application-uci`:

1. Compile each file separately, in this order: `play.c kpk.c eval.c move_gen.c hashtables.c search.c util.c book.c
   kpk_table.c bookdata.c` (`clang --target=<triple>24 <c> -c <file> -o <obj>`)
2. Link: `clang --target=<triple>24 <ld> -o ct800 <obj in this order>`
3. `llvm-strip --strip-all ct800 -o libct800.so`

Triple: `aarch64-linux-android` (arm64-v8a), `x86_64-linux-android` (x86_64).

| ABI | `<c>` (`<ld>` = `<c> -fuse-ld=lld -pie -Wl,--gc-sections`) |
|---|---|
| arm64-v8a | `-Wall -Wextra -Wstrict-prototypes -Wshadow -O2 -flto -std=c99 -fno-strict-aliasing -fno-strict-overflow -fno-common -ffunction-sections -fdata-sections -DNDEBUG -fPIE` |
| x86_64 | `-Wall -Wextra -Wstrict-prototypes -Wshadow -O2 -flto -std=c99 -fno-strict-aliasing -fno-strict-overflow -fno-common -ffunction-sections -fdata-sections -DNDEBUG -msse4.1 -mpopcnt -fPIE` |

The opening book (`bookdata.c`, generated from `tools/booktool/bookdata.txt`) and the KPK table (`kpk_table.c`,
generated with `tools/kpk/`) are inside the program; CT800 reads no files at run time. Sources and generators of both
are in the source package. Whether `bookdata.txt` and the book tool give exactly this `bookdata.c` has not been checked.

Result: a standalone program (PIE, `PT_INTERP` `/system/bin/linker64`, plain C without libc++, NEEDED only
`libc.so` and `libdl.so`, all `PT_LOAD` with `p_align` 16384).
In an app package it is stored as `lib/<abi>/libct800.so`; the app has it unpacked with `useLegacyPackaging = true`
and starts it as a separate process that speaks UCI over stdin and stdout.

## Expected programs

<!-- es:expected -->

**The rebuild is byte-identical** with the NDK for Windows (`windows-x86_64`), checked on 2026-12-30: the build in the
repository and the build from the unpacked source package (another folder, `--offline`) both gave the values above.
Results with the NDK for Linux are listed in the README of https://github.com/chessCoreXY/engine-sources as soon as they
are checked.

The programs are identical to an earlier build of the same sources in another folder. The stripped programs contain no
local path. The GPL does not require a byte-identical rebuild, only the complete sources and scripts.

## Without this tool

`source/application-uci/make_ct800_android.sh` of the author builds the same files, but with `-Werror`, without
`-DNDEBUG`, with `-Wl,-s` and with the wrappers of the NDK; the bytes differ from the ones above.
