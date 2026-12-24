# Third-party software and data

airsweeper itself is under the MIT licence (`LICENSE`). The container image also holds other people's work, which keeps its own licence. The image as a whole is therefore not "MIT".

## Programs in the image

airsweeper runs these as separate programs, or loads them as separate libraries. They are unmodified Debian packages. Their licence texts are in the image under `/usr/share/doc/<package>/copyright`.

| Package | Used for | Licence |
| --- | --- | --- |
| `rtl-433` | household sensors, remote controls, tyre sensors and meters | GPL-2.0-or-later |
| `rtl-sdr`, `librtlsdr0` | RTL-SDR sticks | GPL-2.0-or-later |
| `libairspy0` | Airspy R2 and Mini | BSD-3-Clause and GPL-2.0-or-later parts |
| `libsoapysdr0.8` | needed by `rtl-433` | BSL-1.0 |
| `libusb-1.0-0` | USB | LGPL-2.1-or-later |
| `tini` | starts and stops the program properly | MIT |

The base is the official Python image on Debian 13, with Debian's own packages and licences.

Every release has the file `debian-sources.tar` attached: the Debian source packages of the rows above, in the versions that the image holds.

## Python packages in the image

NumPy and SciPy (BSD-3-Clause, with bundled OpenBLAS and parts of the GCC runtime), Starlette, Uvicorn and Click (BSD-3-Clause), AnyIO and h11 (MIT), idna (BSD-3-Clause), and Python itself (PSF licence). Each carries its licence text in its `dist-info` folder.

## Optional noise reduction

The operator can fetch [Ceva DPDFNet2 weights](https://huggingface.co/Ceva-IP/DPDFNet)
and install the [DPDFNet runtime](https://github.com/Ceva-IP/DPDFNet) separately.
Both use the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
Neither ships with airsweeper.

## Data

| Data | From | Terms |
| --- | --- | --- |
| `data/packs/uk/register.csv.zst` | Ofcom, Wireless Telegraphy Register | Open Government Licence v3.0. Cut down and changed: see `data/packs/uk/NOTICE.md` |
| `data/packs/uk/allocations.json` | Ofcom, UK Frequency Allocation Table | used with the notice in the file |

## Knowledge

Detectors were written from published standards and descriptions. Where a value could only be found in another open decoder, the docstring of that module names it. No code was copied from those decoders.

## Optional offline voice tools

These run separately on the operator's machine. The image includes none of their binaries or libraries.

The optional Linux launcher source in `tools/dsd-pool.cpp` is ISC. The local build links it
with the operator's own DSD-FME objects. Some revisions include both GPL-2.0-only D-STAR files
and GPL-3.0-or-later error correction in `src/fec.c`. No combined binary is distributed.

| Program | Purpose | Upstream terms |
| --- | --- | --- |
| [dsd-fme](https://github.com/lwvmobile/dsd-fme/blob/audio_work/COPYRIGHT) | Digital voice, call WAVs and frame dumps | ISC and GPL-2.0 for the named D-STAR files. See upstream for the other components of a particular build. |
| [dsd-neo](https://github.com/arancormonk/dsd-neo/blob/main/COPYRIGHT) | Optional separate Fusion voice reader | GPL-3.0-or-later for project contributions. See upstream notices for component terms. |
| [mbelib](https://github.com/lwvmobile/mbelib/blob/master/COPYRIGHT) | IMBE and AMBE vocoder used by dsd-fme | ISC. The [patent notice](https://github.com/lwvmobile/mbelib/blob/master/README.md) advises checking restrictions on compiled code before building or using it. |
| [mbelib-neo](https://github.com/arancormonk/mbelib-neo) | AMBE and IMBE synthesis in the separate local decoder | GPL-2.0-or-later contributions and retained ISC notices. See upstream for the patent review and TETRA table restrictions. No linked binary is distributed. |
| [Codec2](https://github.com/drowe67/codec2) | M17 voice, optional FreeDV modem test | LGPL-2.1 |
| [multimon-ng](https://github.com/EliasOenal/multimon-ng) | Optional external POCSAG and FLEX_NEXT reader | GPL-2.0 |
| [FFmpeg](https://ffmpeg.org/legal.html) | Audio encoding | LGPL-2.1 or later, or GPL depending on the build. Check the configuration and the external libraries in the installed version. |
| [LAME](https://lame.sourceforge.io/) | MP3 encoder used by FFmpeg | LGPL |

A copyright licence alone does not establish permission to use patented technology in every jurisdiction. The operator chooses and installs the decoder and codec builds after checking the applicable rights. The public image makes no assumption about patent expiry.

Wire formats follow the references in the four-level FSK and HDLC detectors, the [M17 specification](https://spec.m17project.org/files/M17_spec.pdf), and the [APRS specification](https://www.aprs.org/doc/APRS101.PDF). For interoperability the reader also uses the published X2 sync patterns and output formats of dsd-fme and the YSF report format documented by [YSFGateway](https://github.com/g4klx/YSFClients/blob/master/YSFGateway/GPS.cpp) (GPL-2.0 or later). No source from those projects is included.
