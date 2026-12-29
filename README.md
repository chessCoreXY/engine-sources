<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: what this repository is, how to build, licences, contact -->

# engine-sources

Build recipes and complete corresponding source for chess engines that are shipped as separate programs inside Android
apps. For each engine the repository contains the pinned state of the upstream sources, the build recipe, the patches,
the licence texts and the build records. The upstream sources themselves are not copied into the repository: a build
downloads them and checks them against the pin. Each [release](https://github.com/chessCoreXY/engine-sources/releases)
is one build of one engine and has a source package that contains everything, including the upstream sources, the net
and the run-time data.

The engines are standalone programs. An app starts them as separate processes and talks to them over stdin and stdout
(UCI protocol).

This is not an official repository of the engine projects and is not affiliated with or endorsed by them.

## Engines

| Folder | Engine | Pinned source | Program name | File per ABI |
|---|---|---|---|---|
| `stockfish/` | Stockfish 19 | [official-stockfish/Stockfish](https://github.com/official-stockfish/Stockfish), tag `sf_19`, commit `edb0d9db6731067ec50ce619ff372b463bc4dd5d` | `stockfish` | `<abi>/libstockfish.so` |
| `rodent/` | Rodent IV 0.33 | [nescitus/rodent-iv](https://github.com/nescitus/rodent-iv), commit `e8d84c8c8c189a1cf4eb27c578fc573af3b916d2` | `rodent4` | `<abi>/librodent4.so` |

ABIs: `arm64-v8a` and `x86_64`.

## Changes to the engines

**Stockfish** is built from the unmodified sources, with the unmodified default net.

**Rodent IV** is modified. Each change is a file with its date, its reason and its measurements:

- [`rodent-think-thread.patch`](rodent/patches/rodent-think-thread.patch): the search thread receives the pointer to
  the position by value (fixes a crash)
- [`rodent-stdin-eof.patch`](rodent/patches/rodent-stdin-eof.patch): the end of input acts like `quit` (fixes a crash)
- [`rodent-slowdown-clock.patch`](rodent/patches/rodent-slowdown-clock.patch): limited playing strength reads the clock
  less often
- [`rodent-book-names.patch`](rodent/patches/rodent-book-names.patch): three personalities name their guide book with
  its exact spelling (data only)
- [`wordexp.h`](rodent/compat/wordexp.h): a replacement for a header that Android does not have

The prebuilt macOS program `mac/rodentIV` of the upstream repository is left out.

## Building

Needed:

- Python 3.12 or newer (standard library only)
- Git
- Android NDK 30.0.16248370 (r30), found through `--ndk <folder>`, `--sdk <folder>`, `ANDROID_HOME`,
  `ANDROID_SDK_ROOT` or the default folder of the Android SDK

In the folder of the repository (on Linux and macOS `python3`):

```
python -I -B es.py doctor
python -I -B es.py build stockfish
python -I -B es.py build rodent
```

The programs are then in `<engine>/out/jniLibs/<abi>/`, the run-time data of Rodent IV in `rodent/out/data/`. A build
downloads the pinned sources (for Stockfish also the net, about 98.5 MB) into `.cache/`. To compare a build with a
published record, add `--reference <engine>/records/<record>.json --strict`. The records were made with the NDK for
Windows. With the NDK for Linux Rodent IV is byte-identical; Stockfish differs in one embedded text, the version line of
the compiler (details in [`stockfish/BUILD.md`](stockfish/BUILD.md)).

Building from a source package works without a network; the package contains the instructions as `BUILD.md`
([Stockfish](stockfish/BUILD.md), [Rodent IV](rodent/BUILD.md)).

Tests of the tool (no network and no device needed):

```
python -I -B -m unittest discover -s tests -t .
```

The messages and code comments of the tool are in German; the instructions, patches and notices are in English.

## Licences

| What | Licence |
|---|---|
| Stockfish | GPL-3.0-or-later; net `nn-1a298aa575a0.nnue`: CC0-1.0; `incbin`: Unlicense |
| Rodent IV and the patches in `rodent/patches/` | GPL-3.0-or-later; `magicmoves` in the sources: Zlib |
| Third-party opening books in the data set `full` of Rodent IV | no licence stated, see below |
| The tool, the recipes, `rodent/compat/wordexp.h` and all other files of this repository | MIT, see [`LICENSE`](LICENSE) |

The licence texts of the engines and their parts are in `<engine>/licenses/`; the parts, their authors and the evidence
for each licence are listed under `components` in `<engine>/pin.json`.

**Opening books without a stated licence.** The upstream repository of Rodent IV contains 21 opening books by third
parties (Pawel Hase, Rob Robinson, Brendan J. Norman, and one by an unknown author) for which no source states a
licence. The data set `full` passes them on unchanged; they are marked `NOASSERTION`. The data set `minimal` (`dataset`
in `rodent/pin.json`) leaves them out.

## Contact

Questions about the sources, the licences or the rights to a file: <johannes.kindler.contact@gmail.com>
