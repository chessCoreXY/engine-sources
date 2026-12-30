<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Johannes Kindler -->
<!-- engine-sources: what this repository is, how to build, licences, contact -->

# engine-sources

Build recipes and complete corresponding source for chess engines that are shipped as separate programs inside Android
apps. For each engine the repository contains the pinned state of the upstream sources, the build recipe, the patches,
the licence texts and the build records. The upstream sources themselves are not copied into the repository: a build
downloads them and checks them against the pin. Each [release](https://github.com/chessCoreXY/engine-sources/releases)
is one build of one engine and has a source package that contains everything, including the upstream sources, the net
and the run-time data. For Maia 3 the large files (models, checkpoints, sources of ONNX Runtime) are attached to the
release of the program instead, see [Maia 3](#maia-3).

The engines are standalone programs. An app starts them as separate processes and talks to them over stdin and stdout
(UCI protocol).

This is not an official repository of the engine projects and is not affiliated with or endorsed by them.

## Engines

| Folder | Engine | Pinned source | Program name | File per ABI |
|---|---|---|---|---|
| `stockfish/` | Stockfish 19 | [official-stockfish/Stockfish](https://github.com/official-stockfish/Stockfish), tag `sf_19`, commit `edb0d9db6731067ec50ce619ff372b463bc4dd5d` | `stockfish` | `<abi>/libstockfish.so` |
| `rodent/` | Rodent IV 0.33 | [nescitus/rodent-iv](https://github.com/nescitus/rodent-iv), commit `e8d84c8c8c189a1cf4eb27c578fc573af3b916d2` | `rodent4` | `<abi>/librodent4.so` |
| `fairystockfish/` | Fairy-Stockfish (2026-11-05) | [fairy-stockfish/Fairy-Stockfish](https://github.com/fairy-stockfish/Fairy-Stockfish), commit `4e3d0147d5b8da1b780a29f0b3e1d24311d028fa` | `fairystockfish` | `<abi>/libfairystockfish.so` |
| `ct800/` | CT800 V1.46 | [ct800.net](https://www.ct800.net/), `ct800-v1.46.zip`, sha256 `61647c7146fd8b3219c36dc987130d92be9f0fe37d494bb41aee192c930aa1c6` | `ct800` | `<abi>/libct800.so` |
| `texel/` | Texel 1.12 | [peterosterlund2/texel](https://github.com/peterosterlund2/texel), tag `1.12`, commit `bd5698c67f3c1841db623296cfd49d4a37abd5a3` | `texel` | `<abi>/libtexel.so` |
| `patricia/` | Patricia 5.1 (2026-09-12) | [Adam-Kulju/Patricia](https://github.com/Adam-Kulju/Patricia), commit `67d83d7056801cfab868872d27b99d192488a316` | `patricia` | `<abi>/libpatricia.so` |
| `zurichess/` | Zurichess nidwalden (2018-11-24) | [zurichess/zurichess](https://bitbucket.org/zurichess/zurichess) on Bitbucket, commit `ee20f164ad4adff42cfc32fc96cc927f1cd4a41e` | `zurichess` | `<abi>/libzurichess.so` |
| `maia3/` | maia3-onnx-uci 0.1.0 (Maia 3, unofficial) | [chessCoreXY/maia3-onnx-uci](https://github.com/chessCoreXY/maia3-onnx-uci), tag `v0.1.0`, commit `beeef8ada72383b5c5228d6317b9d7bba8f7d63e` | `maia3` | `<abi>/libmaia3.so` |

ABIs: `arm64-v8a` and `x86_64`.

### Maia 3

`maia3-onnx-uci` is an unofficial UCI program for the Maia 3 models of the CSSLab of the University of Toronto
([CSSLab/maia3](https://github.com/CSSLab/maia3)); it is not affiliated with or endorsed by its authors. The program
does not contain the net. At run time it loads two more files, which an app ships next to it:

- **ONNX Runtime** as `libonnxruntime.so`: version 1.28.2 as contained in the package sherpa_onnx 1.13.8, built by
  [csukuangfj/onnxruntime-libs](https://github.com/csukuangfj/onnxruntime-libs) from tag `v1.28.2` of
  [microsoft/onnxruntime](https://github.com/microsoft/onnxruntime); the only change is that the setting `SOVERSION`
  was removed from `cmake/onnxruntime.cmake`
- **a model**: `maia3-5m.onnx` (21.0 MB) or `maia3-79m.onnx` (311.7 MB), converted from the published checkpoints without
  changing the weights

The source offer for Maia 3 therefore has more parts than the source package here. The other parts are attached to the
[release v0.1.0](https://github.com/chessCoreXY/maia3-onnx-uci/releases/tag/v0.1.0) of the program: the sources of ONNX
Runtime 1.28.2 with their dependencies, the checkpoints, the converted models and the source of maia3. Name, size and
sha256 of each file are listed under `companionSources` in [`maia3/pin.json`](maia3/pin.json) and in `NOTICE` of the
source package.

## Changes to the engines

**Stockfish** is built from the unmodified sources, with the unmodified default net. **Fairy-Stockfish** (without a
net), **CT800**, **Texel**, **Zurichess** and **maia3-onnx-uci** are built from unmodified sources as well.

**Rodent IV** is modified. Each change is a file with its date, its reason and its measurements:

- [`rodent-think-thread.patch`](rodent/patches/rodent-think-thread.patch): the search thread receives the pointer to
  the position by value (fixes a crash)
- [`rodent-stdin-eof.patch`](rodent/patches/rodent-stdin-eof.patch): the end of input acts like `quit` (fixes a crash)
- [`rodent-slowdown-clock.patch`](rodent/patches/rodent-slowdown-clock.patch): limited playing strength reads the clock
  less often
- [`rodent-book-names.patch`](rodent/patches/rodent-book-names.patch): three personalities name their guide book with
  its exact spelling (data only)
- [`wordexp.h`](rodent/compat/wordexp.h): a replacement for a header that Android does not have

**Patricia** is modified:

- [`patricia-stop-race.patch`](patricia/patches/patricia-stop-race.patch): a `stop` right after `go` is no longer lost
- [`patricia-quit-eof.patch`](patricia/patches/patricia-quit-eof.patch): `quit` and the end of input stop a running
  search first (fixes a crash)
- [`patricia-go-nodes.patch`](patricia/patches/patricia-go-nodes.patch): `go nodes` without a time limit ends after the
  nodes (fixes an integer overflow)

**Files left out.** Some files of the upstream projects are not needed for the build and are not passed on; each source
package lists them with the reason in `OMITTED`: the prebuilt macOS program of Rodent IV, two archives with prebuilt
programs and the logo of Patricia, a font in Texel, and fonts, documentation, prebuilt programs and the STM32 firmware
in the zip of CT800.

## Building

Needed:

- Python 3.12 or newer (standard library only)
- Git
- Android NDK 30.0.16248370 (r30), found through `--ndk <folder>`, `--sdk <folder>`, `ANDROID_HOME`,
  `ANDROID_SDK_ROOT` or the default folder of the Android SDK
- only for Texel: CMake 3.22.1 with Ninja from the Android SDK (package `cmake;3.22.1`)
- only for Zurichess: Go 1.27.3 from https://go.dev/dl/, found through `--go <folder>`, `.cache/_go/go1.27.3/go`,
  `GOROOT` or `PATH`

In the folder of the repository (on Linux and macOS `python3`):

```
python -I -B es.py doctor
python -I -B es.py build stockfish
```

The other engines are built the same way with the name of their folder.

The programs are then in `<engine>/out/jniLibs/<abi>/`, the run-time data of Rodent IV in `rodent/out/data/`. A build
downloads the pinned sources (for Stockfish also the net, about 98.5 MB) into `.cache/`. To compare a build with a
published record, add `--reference <engine>/records/<record>.json --strict`. The records were made with the NDK for
Windows. With the NDK for Linux Rodent IV is byte-identical; Stockfish differs in one embedded text, the version line of
the compiler (details in [`stockfish/BUILD.md`](stockfish/BUILD.md)). The other six engines have not been built with
the NDK for Linux yet; Fairy-Stockfish embeds the same version line.

Building from a source package works without a network; the package contains the instructions as `BUILD.md`
([Stockfish](stockfish/BUILD.md), [Rodent IV](rodent/BUILD.md), [Fairy-Stockfish](fairystockfish/BUILD.md),
[CT800](ct800/BUILD.md), [Texel](texel/BUILD.md), [Patricia](patricia/BUILD.md), [Zurichess](zurichess/BUILD.md),
[Maia 3](maia3/BUILD.md)).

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
| Fairy-Stockfish | GPL-3.0-or-later; `incbin`: Unlicense |
| CT800 | GPL-3.0-or-later; endgame table `pfkpk`: BSD-2-Clause |
| Texel | GPL-3.0-or-later; Gaviota probing code: MIT; LZMA decoder: public domain; Syzygy probing code: free without restrictions; `incbin`: Unlicense |
| Patricia and the patches in `patricia/patches/` | MIT; the program as a whole also GPL-3.0-or-later, see below; Fathom: MIT; `incbin`: Unlicense |
| Zurichess and its module `board` | BSD-3-Clause; Go runtime in the program: BSD-3-Clause and, on x86_64, one file under MIT |
| maia3-onnx-uci (Maia 3) and the models Maia3-5M and Maia3-79M | AGPL-3.0-only; the models are by UofT CSSLab |
| ONNX Runtime, a separate library next to Maia 3 | MIT; parts of third parties under their own licences, listed in `maia3/licenses/onnxruntime-ThirdPartyNotices.txt` |
| LLVM libc++, in all programs except CT800 and Zurichess | Apache-2.0 WITH LLVM-exception |
| The tool, the recipes, `rodent/compat/wordexp.h` and all other files of this repository | MIT, see [`LICENSE`](LICENSE) |

The licence texts of the engines and their parts are in `<engine>/licenses/`; the parts, their authors and the evidence
for each licence are listed under `components` in `<engine>/pin.json`.

**Opening books without a stated licence.** The upstream repository of Rodent IV contains 21 opening books by third
parties (Pawel Hase, Rob Robinson, Brendan J. Norman, and one by an unknown author) for which no source states a
licence. The data set `full` passes them on unchanged; they are marked `NOASSERTION`. The data set `minimal` (`dataset`
in `rodent/pin.json`) leaves them out.

**A class with two possible readings in Patricia.** The class `Barrier` in Patricia was provided by Ciekce, the
author of Stormphrax, where it is under GPL-3.0-or-later. No explicit statement was found that puts it under MIT for
Patricia. As a precaution the complete sources and the text of the GPL are published, and the program as a whole may
also be used, changed and shared under GPL-3.0-or-later.

**The origin of CT800.** CT800 is derived from NG-Play by George Georgopoulos. His permission is a note in the source
(`play.c`): copying and deriving is free if his copyright is mentioned and the new code stays open source. The author of
CT800 publishes the whole under GPL-3.0-or-later.

## Contact

Questions about the sources, the licences or the rights to a file: <johannes.kindler.contact@gmail.com>
