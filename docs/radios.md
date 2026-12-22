---
description: Which radios work, how they were tested, and how to use several.
kind: reference
reader: operator
---

# Radios

| Radio | `driver` | Slice | Tested |
| --- | --- | --- | --- |
| Airspy R2 | `airspy` | 10 MS/s, 8 MHz used | against a stand-in for the driver library; not yet with a radio |
| Airspy Mini | `airspy` | 6 MS/s, 4.8 MHz used | as above |
| RTL-SDR | `rtlsdr` | 2.4 MS/s, 2 MHz used | against a stand-in for `rtl_sdr`; not yet with a radio |
| None | `synthetic` | 2.4 MS/s | in CI, on every change |

Both real drivers cover 24 MHz to 1,766 MHz. Other radios are not supported directly. You can still [import](operations.md#import-recordings) what other programs record as SigMF.

## Several radios

Every radio that is plugged in is used, and the slices are dealt out between them. That shortens a sweep and changes nothing else.

To give radios names, limits or a fixed gain, list them. Once there is a list, only the radios on it are used.

```toml
[[radio]]
label = "roof"
driver = "airspy"
serial = "0123456789abcdef"

[[radio]]
label = "indoor"
driver = "rtlsdr"
low_hz = 400_000_000
high_hz = 1_000_000_000
gain = 28.0
```

`serial` is only needed when two radios have the same driver. The serial number stays in this file: results and exports only carry the label.

## Gain

With `gain = "auto"` each slice gets a short test, and the highest gain at which the receiver is not overloaded is used. A strong transmitter close by can still overload it. airsweeper then says "overload" for that slice, because some of what it shows there may not be real.

## Aerials

One aerial does not suit the whole range. A signal that is missing may just be outside what your aerial receives. If you change it, sweep again under another pass name and compare.
