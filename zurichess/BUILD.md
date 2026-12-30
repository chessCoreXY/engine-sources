<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: how to rebuild Zurichess for Android (part of the source package) -->

# Rebuilding Zurichess for Android

Zurichess "nidwalden", branch `master` without a tag, commit `ee20f164ad4adff42cfc32fc96cc927f1cd4a41e` (2018-11-24),
tree `8120321894eb227c826776ca58ae160bdc88e57c`, unmodified, no patches. In addition the Go module
`bitbucket.org/zurichess/board v1.0.0` (zip 41,458 B, sha256
`c73cc4df934156af4a07ba4f77eed5f0dd25d02e72b5bff39dc40332abe8634e`, go.sum
`h1:vtq0KLo13pW2nkri6s62mVFjdiKUWKRDUhTNSkhjvb8=`), in the source package under `store/zurichess/gomod/`.

## Tools

- Go **1.27.3**, official archive from https://go.dev/dl/ (compare the sha256 given there). It is not in the source
  package.
- Android NDK **30.0.16248370** (r30), for cgo and for
  external linking. Version line of clang: `Android (16134705, based on r574158c) clang version
  21.0.0 (https://android.googlesource.com/toolchain/llvm-project 9f872551d3c681d06fd303b36f16ed5c274735eb)`
  (NDK for Windows). The NDK for Linux has the same revision, but its line starts with `Android (16134705, +pgo, +bolt,
  +lto, +mlgo, based on r574158c)`; the tool then shows the hint `ndk.clang` and continues
- API level **24**
- Python 3.12 or newer (standard library only); Git only if the sources come from a clone

## Rebuilding from this source package

In the unpacked folder (it contains `store/`, `engine-sources/` and `SHA256SUMS`):

```
python3 -I -B engine-sources/es.py build zurichess --store store --offline --out out/jniLibs --reference record.json --strict --go <go folder>
```

(On Windows `python` instead of `python3`.) The NDK is found through `--ndk <folder>`, `--sdk <folder>`,
`ANDROID_HOME`, `ANDROID_SDK_ROOT` or the default folder of the Android SDK; with a separately unpacked NDK add
`--ndk <folder>`. `--jobs <n>` limits the number of parallel compilers. The messages of the tool are in German.

`<go folder>` is the unpacked folder `go` of Go 1.27.3. Without `--go`, `build` looks in `store/_go/go1.27.3/go`, then
in `GOROOT` and `PATH`, and accepts exactly this version only.

`build` first checks all files against `SHA256SUMS` (otherwise `source.sums_mismatch`, exit code 4), then computes the
Git tree id of `store/zurichess/src` (it must be `8120321894eb227c826776ca58ae160bdc88e57c`) and the go.sum checksums of
the module (otherwise `source.module`, exit code 4). It then builds each ABI to `out/jniLibs/<abi>/libzurichess.so`.
With `--reference record.json` it compares the result with the build record of this package: `gleich` means identical,
`anders` means different; with `--strict` a difference is exit code 1. Without `--reference` it only builds.

## What the recipe does (`engine-sources/zurichess/recipe.py`)

For each ABI in a working copy of the sources (Go writes to `go.mod` during the build; the project has no `go.sum`, it
is created from the pin):

1. Put the module from `store/zurichess/gomod/` into a separate module cache, write `go.sum` with the two lines of the
   pin into the working copy.
2. `go build -buildvcs=false -p <n> -trimpath "-ldflags=-s -w -linkmode=external -X main.buildTime=2018-11-24" -o zurichess ./zurichess`
3. `llvm-strip --strip-all zurichess -o libzurichess.so`

Environment (everything else from the environment of the computer is removed): `GOOS=android`, `GOARCH=arm64` or
`amd64`, `CGO_ENABLED=1`, `CC=<ndk>/…/clang --target=aarch64-linux-android24` or `x86_64-linux-android24`,
`GOFLAGS=-mod=mod`, `GOPROXY=off`, `GOSUMDB=off`, `GOTOOLCHAIN=local`, `GOENV=off`, cache and module cache in the
working folder. CPU level: `GOARM64=v8.0` (arm64-v8a), `GOAMD64=v2` (x86_64).

Why this way: `GOOS=android` avoids system calls that the seccomp filter for apps forbids, and builds PIE. android/amd64
requires external linking with cgo; `-linkmode=external` is used for both ABIs. `main.buildTime` is fixed to the date of
the commit (as in `zurichess/release.sh`); otherwise the program looks for itself through `exec.LookPath` at start.
`-buildvcs=false`: the Git state of the working folder does not get into the program.

Result: a standalone program (PIE, `PT_INTERP` `/system/bin/linker64`, Go runtime linked statically, NEEDED only
`libc.so`, `libdl.so` and `liblog.so`, which comes from the cgo start code of Go, all `PT_LOAD` with `p_align` 16384).
In an app package it is stored as `lib/<abi>/libzurichess.so`; the app has it unpacked with `useLegacyPackaging = true`
and starts it as a separate process that speaks UCI over stdin and stdout.

The arm64 program does not run under the arm64 translation of an x86_64 emulator (every Go program crashed there when
this was measured); it can only be tried on an arm64 device.

## Expected programs

<!-- es:expected -->

**The rebuild is byte-identical** with the NDK for Windows (`windows-x86_64`), checked on 2026-12-30: the build in the
repository and the build from the unpacked source package (another folder, `--offline`, Go from a separate folder) both
gave the values above. Results with the NDK for Linux are listed in the README of
https://github.com/chessCoreXY/engine-sources as soon as they are checked.

The stripped programs contain no local path.

## Without this tool

`GOOS=android GOARCH=… CGO_ENABLED=1 CC=… GOFLAGS=-mod=mod go build` with the arguments of step 2 in the folder of the
sources gives an equivalent program. In a Git clone without `-buildvcs=false` the Git state is stamped into it, and the
bytes differ.
