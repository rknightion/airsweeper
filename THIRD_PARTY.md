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

## Data

| Data | From | Terms |
| --- | --- | --- |
| `data/packs/uk/register.csv.zst` | Ofcom, Wireless Telegraphy Register | Open Government Licence v3.0. Cut down and changed: see `data/packs/uk/NOTICE.md` |
| `data/packs/uk/allocations.json` | Ofcom, UK Frequency Allocation Table | used with the notice in the file |

## Knowledge

Detectors were written from published standards and descriptions. Where a value could only be found in another open decoder, the docstring of that module names it. No code was copied from those decoders.
