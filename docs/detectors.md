---
description: Every signal type, how well it is recognised, and what it was tested against.
kind: reference
reader: operator
---

# What airsweeper can recognise

This page is made by `airsweeper detectors --markdown`. "Good" means that the detector met the bar in the
[benchmark](benchmark.md): right in at least 90% of trials at 15 dB, and hardly ever wrong. "Misses some" means
that it finds fewer than that, though the names it gives are sound. "Experimental" means that its name was
given wrongly in more than 1% of trials, so it is never shown as more than "likely".

## alternation

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Short FM pulse with 32 kHz alternation | misses some | real and synthetic recordings | - | A half or one millisecond pulse with a regular change of tone at its start. The device and message format are unknown. |

## amateur

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Morse code | good | synthetic recordings | - | Morse code sent by switching a carrier on and off. |
| FT8 | good | synthetic recordings | - | Very short messages in fixed 15-second slots, made for weak signals. |
| PSK31 | good | synthetic recordings | - | Typed conversation sent by reversing the phase of a very narrow signal. |
| Radio teletype (RTTY) | good | synthetic recordings | - | Text sent letter by letter as two alternating tones, as teleprinters did. |
| Slow-scan television (SSTV) | good | synthetic recordings | - | A still picture sent as changing tones, line by line. |

## analogue

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| AM voice | good | real and synthetic recordings | - | Speech on an amplitude-modulated carrier, as aircraft use. |
| Narrow FM voice | good | real and synthetic recordings | - | Speech on narrow FM, as used by walkie-talkies, business radio, boats and radio amateurs. |
| Single-sideband voice | misses some | synthetic recordings | - | Speech with the carrier and one sideband removed, used by radio amateurs and on short wave. At 15 dB, noise made generated non-speech test signals appear wider than a voice channel. The detector does not give those cuts an SSB name on that evidence alone. |

## artefact

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Receiver artefact: centre spike | not measured | nothing | - | A line at the exact centre of the recording, made by the receiver itself. |
| Receiver artefact: mirror image | not measured | nothing | - | A weak copy of a strong signal on the other side of the centre, made by the receiver itself. |
| Receiver artefact: overload | not measured | nothing | - | The receiver was driven too hard, so parts of this slice may not be real. |
| Edge of a strong neighbour | not measured | nothing | - | Weak power beside a signal at least 30 dB stronger that is on air at the same time. It comes from that transmitter or from the receiver, and is not a signal of its own. |

## aviation

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| ACARS | good | synthetic recordings | - | Short text messages between airliners and the ground. |
| DME | good | synthetic recordings | - | Pulses that aircraft use to measure their distance from a ground station. |
| ILS landing aid | good | synthetic recordings | - | A beam at a runway that guides aircraft down to it. A localiser may also carry a repeated Morse identification. Only its length is reported. |
| UAT | good | synthetic recordings | - | Position reports from light aircraft and weather from the ground on 978 MHz, used in the United States. |
| VDL Mode 2 | good | real and synthetic recordings | - | The faster digital link that is replacing ACARS between airliners and the ground. |
| VOR beacon | good | synthetic recordings | - | A ground beacon that tells aircraft in which direction they are from it. Repeated Morse identification adds a letter count only. |

## broadcast

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Broadcast FM with RDS | misses some | synthetic recordings | - | A radio station on FM that also sends its name and other data to the radio. At 15 dB, errors can break the run of five checked RDS blocks. The detector may then report broadcast FM without RDS. |
| Broadcast FM | good | real and synthetic recordings | - | A radio station on FM, in mono or stereo. |

## burst_formats

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Length-prefixed 30 kbaud bursts | good | synthetic recordings | - | An alternating preamble and sync followed by a length that agrees with the burst duration. Format measured, no checksum. |
| Paired 5 kbaud bursts | good | synthetic recordings | - | Long and short bursts with separate clock fits, repeated on a half-second grid. Format measured, no checksum. |
| Repeated 24-bit pulse positions | misses some | synthetic recordings | - | Three matching rows with short pulses and a longer separator. Format measured, no checksum. |
| Repeated 36-bit pulse positions | misses some | synthetic recordings | - | Three matching rows with half-millisecond pulses. Format measured, no checksum. |

## cc50

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| CC1101-style packet at 50000 baud | good | synthetic recordings | - | Two coherent tones, alternating training, repeated sync, PN9 whitening and CRC-16/CMS. The sync and payload are discarded. |

## cellular

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| GSM | good | synthetic recordings | - | A second-generation (2G) mobile phone network. |
| GSM-R railway radio | good | synthetic recordings | - | The radio network of European railways. It is GSM in a band of its own. |
| LTE (4G) | good | real and synthetic recordings | - | A fourth-generation (4G) mobile phone network. |
| NR (5G) | good | synthetic recordings | - | A fifth-generation (5G) mobile phone network. |

## dsc

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| DSC on medium and short wave | good | synthetic recordings | - | Digital selective calling over long distances: slow data calls between ships and coast stations. |
| DSC on VHF | good | synthetic recordings | - | Digital selective calling: short data calls by which ships and coast stations ring each other or ask for help. |

## fast_pair

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Repeated 76.8 kbaud FSK header | good | synthetic recordings | - | Two coherent lines one symbol rate apart, an alternating preamble and matching headers on separate bursts. Format measured, no checksum. |

## fourfsk

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| DMR | good | real and synthetic recordings | - | Digital two-way radio used by businesses and radio amateurs. Two calls share one channel by taking turns. |
| dPMR | good | synthetic recordings | - | Digital two-way radio in a very narrow channel, used by businesses and licence-free handhelds. |
| D-STAR | good | synthetic recordings | - | Digital voice for radio amateurs, with call signs and slow data sent beside the speech. |
| M17 | good | synthetic recordings | - | An open digital voice mode designed by radio amateurs. |
| NXDN | good | real and synthetic recordings | - | Digital two-way radio for businesses, sold as NEXEDGE and IDAS. |
| P25 phase 1 | good | synthetic recordings | - | Digital two-way radio used by police, fire and ambulance services, mostly in North America and Australia. |
| P25 phase 2 | good | synthetic recordings | - | The newer P25 public safety radio, with two calls sharing one channel by taking turns. |
| System Fusion | good | synthetic recordings | - | Digital voice for radio amateurs, made by Yaesu and also called C4FM. |

## gen2

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| UHF RFID reader | good | synthetic recordings | GS1 Gen2 v2.1 timing and independent CRC-5 vector | Measured from repeated Gen2 reader Queries with matching pulse timing and a passing CRC-5. No tag replies or identifiers are read. |

## general

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Data transmission | good | synthetic recordings | - | Digital data with a clear symbol rate. The system was not recognised. |
| Digital voice | not measured | nothing | - | Two-way radio that sends speech as data. The exact system was not recognised. |
| OFDM signal | good | synthetic recordings | - | A wide digital signal made of many carriers. The system was not recognised. |

## hdlc

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| AIS | good | real and synthetic recordings | - | Short bursts in which ships and shore stations report who and where they are. |
| APRS | good | synthetic recordings | - | Radio amateurs' short reports of position, weather, status and messages. |
| Packet radio, 1200 baud | good | synthetic recordings | - | Radio amateurs' data packets, sent as two audio tones over an FM radio. |
| Packet radio, 9600 baud | good | synthetic recordings | - | Radio amateurs' data packets at a higher speed, also used by small satellites. |

## interference

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Bare carrier | good | synthetic recordings | - | A signal with nothing sent on it. When steady it is often a clock harmonic. When short it is often a transmitter that is on while nobody speaks. |
| Interference: pulsed comb | good | synthetic recordings | - | Many lines that switch on and off together, from one nearby electronic device. |
| Interference: steady comb | good | synthetic recordings | - | A row of evenly spaced lines from the clock of a nearby electronic device, such as a power supply or a screen. |
| Display timing | good | synthetic recordings | - | The envelope repeats at both a video line rate and a frame rate. The two rates fit a display timing, without identifying a particular screen. |
| Drifting harmonics | good | synthetic recordings | - | Short simultaneous sweeps at multiples of one oscillator frequency. The receiver compares their timing, direction and fractional drift. |
| Idle 100BASE-TX Ethernet | good | synthetic recordings | - | A cable or port radiating the idle pattern of a 100 Mbit/s Ethernet link. The detector checks the relative strengths of the lines across a wide slice. |
| Mains-rate pulses | good | synthetic recordings | - | Short pulses repeat at 50 or 60 Hz. The receiver checks their timing and harmonics to distinguish them from smooth hum. |
| Interference: broadband pulses | experimental | synthetic recordings | - | Very short bursts that fill the whole slice, from sparks, switches, motors or electric fences. |

## lora

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| LoRa | good | real and synthetic recordings | - | A long-range, low-rate radio link that sends data as sweeping tones, used by sensors and trackers. |
| LoRaWAN | good | synthetic recordings | - | Sensors, meters and trackers that report to gateways over LoRa. Named from its channel, settings and sync word. |
| MeshCore | good | synthetic recordings | - | Text messages passed between small hobby radios over LoRa. Named from its channel and settings, which others may use too. |
| Meshtastic | good | synthetic recordings | - | Text messages and positions passed between small hobby radios that relay for each other over LoRa. |

## modes

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| ADS-B | good | synthetic recordings | - | Position reports that aircraft send out by themselves on 1090 MHz. |
| Mode S | good | synthetic recordings | - | Answers from aircraft to air traffic control radar on 1090 MHz. |

## ofdm

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| DAB digital radio | good | synthetic recordings | - | Digital radio (DAB and DAB+): many stations sent together in one block 1.5 MHz wide. |
| DVB-T television | good | real and synthetic recordings | - | Digital television from a mast: several programmes in one channel of 7 or 8 MHz. |
| DVB-T2 television | good | synthetic recordings | - | The newer kind of digital television from a mast, used for high-definition channels. |

## packet

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| FX.25 | misses some | synthetic recordings | - | An AX.25 frame inside a Reed-Solomon codeword. Both checks must pass. |
| IL2P | good | synthetic recordings | - | Packet radio with independently protected header and payload blocks. |

## paging

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| ERMES pager | good | synthetic recordings | - | Pager messages in the European ERMES system, now almost out of use. |
| FLEX pager | good | real and synthetic recordings | - | Pager messages in the faster FLEX system, sent in frames on a fixed clock. |
| POCSAG pager | good | real and synthetic recordings | - | Short text and number messages sent to pagers, often in hospitals and by fire services. |

## radar

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Long-range radar | good | synthetic recordings | - | Short, strong pulses from a radar that watches aircraft far away. |
| Wireless microphone | good | synthetic recordings | - | A microphone or instrument on a stage or in a studio that sends its sound by radio. |

## satellite

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| 406 MHz emergency beacon | good | synthetic recordings | - | A burst from an emergency beacon on a ship, aircraft or person, for rescue satellites. |
| Inmarsat-C | good | synthetic recordings | - | Text messages and safety notices from a satellite to ships and vehicles. |
| Iridium | good | synthetic recordings | - | Short bursts from Iridium satellite phones and the satellites that serve them. |
| Weather satellite picture (LRPT) | good | synthetic recordings | - | Digital pictures of the Earth from a Meteor-M weather satellite as it passes over. |

## sensors

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Alarm sensor | good | synthetic recordings | - | A door contact, motion detector, smoke alarm or leak detector of a security system. |
| Utility meter | misses some | real and synthetic recordings | - | A meter or monitor for electricity, gas, water or heating oil that reports its reading. At 15 dB, rtl_433 still misses about half the generated ERT-SCM cases. A higher input level helps some packets, but does not recover every short pulse train from noise. |
| Other sensor | good | synthetic recordings | - | A known low-power device that is none of the other kinds, such as a kitchen thermometer or a thermostat. |
| Remote control | good | synthetic recordings | - | A key fob, doorbell, light switch or gate opener, heard while somebody presses it. |
| Tyre pressure sensor | good | synthetic recordings | - | A sensor inside a car tyre that reports pressure and temperature to the car. |
| Weather sensor | good | synthetic recordings | - | A thermometer, rain gauge or wind sensor that reports to a display in a house nearby. |

## sondes

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Graw DFM | good | synthetic recordings | - | A weather balloon transmitter made by Graw. |
| InterMet iMet | good | synthetic recordings | - | A weather balloon transmitter made by InterMet, used in North America and for research. |
| Lockheed Martin LMS6 | good | synthetic recordings | - | A weather balloon transmitter made by Lockheed Martin, used in the United States. |
| Meteomodem M10 | good | synthetic recordings | - | A weather balloon transmitter made by Meteomodem, common in France. |
| Meteomodem M20 | good | synthetic recordings | - | A small weather balloon transmitter made by Meteomodem. |
| Meisei iMS-100 or RS-11G | good | synthetic recordings | - | A weather balloon transmitter made by Meisei, used in Japan. |
| Vaisala RS41 | good | synthetic recordings | - | A weather balloon transmitter made by Vaisala, the most common kind in Europe. |

## srd

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| CC1101-style packet at 76800 baud | good | synthetic recordings | - | A repeated sync word, PN9 whitening and CRC-16/CMS. The sync value and body are discarded. |
| E9CA packet at 10000 baud | good | synthetic recordings | - | A packet with a repeated E9CA sync word, PN9 whitening and a 16-bit radio checksum. Several products can use this framing. |
| Hopping packet at 23000 baud | good | synthetic recordings | - | A 64-byte packet with Si443x sync and CRC-16/ARC. A packet on one channel identifies the format. It cannot establish the hop sequence. |
| FSK telemetry with 2504 prefix | good | synthetic recordings | - | A 128-bit frame at 100000 baud with alternating training symbols and a relationship between three fields. No checksum is known. |
| FSK device | good | synthetic recordings | - | A sensor, alarm or remote control that sends short bursts of data by shifting between two frequencies. |
| EN 13757 format A at 2400 baud | good | synthetic recordings | - | Mode N sync and a separate CRC-16 for each block. The counts show how many blocks passed, including the first. |
| EN 13757 mode N format B | good | synthetic recordings | - | The format B marker and a checksum over a complete frame at 2400 or 4800 baud. No readings are kept. |
| On-off keyed device | misses some | synthetic recordings | - | A device that sends data by switching its carrier on and off. Some remotes and other devices use the same unchecked pulse code, so the code alone does not tell them apart. The older benchmark reports 100% for on-off keyed devices at 15 dB. A later run of just these two types at 15 dB named 22 of 40 on-off keyed devices and 40 of 40 remote controls correctly. The other 18 on-off keyed devices were named as likely remotes. |
| Paired tones at 2400 baud | good | synthetic recordings | - | Two tones 127 kHz apart, an alternating lead, a sync word and eleven bytes followed by their sum modulo 256. The product is unknown. |
| Paired-tone packet at 19200 baud | good | synthetic recordings | - | Two tones 72 kHz apart, an alternating lead and 42 bytes after the size byte. CRC-16/IBM-3740 checks the size and body. The product is unknown. |
| RAMSES II | good | synthetic recordings | rtl_433 | Heating controls in the evohome family. Serial framing, Manchester coding, length and byte sum identify the message class. |
| Si443x packet radio | good | synthetic recordings | - | Packets with a RadioHead RH_RF22 layout at 9600 or 4800 baud. The slower format can have a fixed length. The product is unknown. |
| Sigfox | good | synthetic recordings | - | A very slow and very narrow message from a sensor or tracker, sent three times to reach far. |
| 433.916 MHz telemetry sensor | good | synthetic recordings | - | An initial carrier followed by Manchester pairs and a CRC-8/MAXIM-DOW check. The product and the meaning of the fields are unknown. |
| Toyota-type tyre pressure sensor | good | synthetic recordings | rtl_433 | A tyre sensor report with a CRC and a second, inverted copy of the pressure field. The reading is discarded. |
| V.23 data with CRC-16/KERMIT | good | synthetic recordings | - | A short serial frame at 1200 baud, sent as two audio tones on FM. Its checksum covers the data after the start character. |
| Wireless M-Bus | good | synthetic recordings | - | Readings from a water, heat, gas or electricity meter, or a smoke alarm, sent every few seconds or minutes. |
| Delta Dore X3D | good | synthetic recordings | - | Heating and home control: thermostats, window contacts and switches of the maker Delta Dore. |
| Smart meter Zigbee | good | synthetic recordings | - | The home network of a smart meter. A matching marker and channel give a measurement. A decoded frame also passes the SUN-FSK length and CRC-16/KERMIT checks. |
| Z-Wave | good | synthetic recordings | - | Home automation: switches, locks and sensors that talk to a controller in the house. The two slower rates require two separate checked frames. |

## telemetry

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| FFSK with 3B28 sync | good | synthetic recordings | - | Audio tones at 1200 and 1800 Hz on FM, alternating training symbols and a 3B28 marker. The marker alone does not identify the service. |
| Long PN9 test sequence | good | synthetic recordings | - | A fixed test pattern at 2400 baud. The receiver checks the start marker and 5360 following bits. There is no packet checksum. |
| Repeated twelve-cell signalling | good | synthetic recordings | - | A short pulse and twelve pulse widths repeat on a fixed grid at least four times. There is no checksum. |
| 4FSK telemetry | good | synthetic recordings | - | Continuous four-level data at 4800 symbols per second. The receiver checks HDLC frame boundaries and the frame check sequence. |
| Wize LD1200 | good | synthetic recordings | - | Low-power meter radio. The receiver checks the physical frame, its parity blocks and CRC-8. It keeps no meter identifiers or readings. |

## tetra

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| TETRA base station | good | real and synthetic recordings | - | The base station side of a TETRA radio network, used by emergency services, transport and industry. |
| TETRA radio | good | synthetic recordings | - | A handheld or vehicle radio that sends short bursts to a TETRA base station. |

## timing

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| Frequency hopper | good | synthetic recordings | - | One transmitter, or a network of them, that jumps from channel to channel on a shared clock. Every channel it was heard on is listed here as one signal. |
| Regularly repeating bursts | good | synthetic recordings | - | Short bursts at a fixed interval, as meters, sensors and beacons send them. The timing is certain, but the kind of device was not recognised. |

## tones

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| CCIR five-tone call | good | synthetic recordings | - | A row of tones of 100 ms each that calls one radio or group on a shared voice channel. |
| DTMF tones | good | synthetic recordings | - | The paired tones of a telephone keypad, sent over a voice channel to control a repeater or radio. |
| EEA five-tone call | good | synthetic recordings | - | A very quick row of tones of 40 ms each that calls one radio or group on a shared voice channel. |
| ZVEI five-tone call | good | synthetic recordings | - | A quick row of tones of 70 ms each that calls one radio or group on a shared voice channel. |

## trunking

| Type | Status | Tested against | Also checked with | What it is |
| --- | --- | --- | --- | --- |
| DMR tier III control channel | good | real and synthetic recordings | - | The channel that hands out calls in a large DMR radio system. |
| EDACS control channel | good | synthetic recordings | - | The channel that hands out calls in an EDACS radio system, used mostly in North America. |
| MPT 1327 signalling | good | real and synthetic recordings | - | Control and traffic channel signalling in an older analogue radio system. |
| P25 control channel | good | synthetic recordings | - | The channel that hands out calls in a P25 public safety radio system. |
| SmartNet control channel | good | synthetic recordings | - | The channel that hands out calls in an older Motorola radio system. |

## Known, but not recognised yet

| Type | Why not | What it is |
| --- | --- | --- |
| AIS search beacons | They look the same as AIS until the message is read. | AIS transmitters in life jackets. |
| Amateur television | The picture format alone does not tell you whether the transmitter is an amateur station. | Analogue or DVB-S pictures sent by radio amateurs. |
| Analogue cordless phone | It looks the same as other narrow FM voice. | Older cordless phones near 31, 40 and 47 MHz. |
| Analogue television | The sweep checks slow-scan pictures, not the line and field timing of analogue television. | PAL, SECAM or NTSC pictures. |
| Argos | Burst timing alone does not identify a tracker. The sweep does not check the Argos message format. | Trackers for animals and buoys at 401.6 MHz. |
| ATSC | The digital television checks cover DVB-T and DVB-T2, not ATSC. | Terrestrial digital television. |
| Bluetooth | It is above the tuning range of the supported radios. | Short links at 2.4 GHz. |
| CDMA2000 | The mobile network checks do not cover the 3G CDMA2000 waveform. | Third-generation mobile networks using CDMA2000. |
| DECT | It is above the tuning range of the supported radios. | Cordless phones and baby monitors at 1,880 to 1,900 MHz. |
| DRM | The radios cannot tune below 24 MHz. In range, the sweep does not check the DRM frame pattern. | Digital radio on long, medium and short wave and at VHF. |
| DVB-S and DVB-S2 | Satellite TV reception usually needs a dish and a converter to bring the signal into range. | Satellite television. |
| FreeDV | FreeDV has several modes. The sweep does not check their different frame patterns. | Digital voice for amateur radio. |
| FRMCS | A 5G signal alone does not identify a railway network. | The 5G system that will replace GSM-R. |
| FT4 | You can select FT4 when listening. The sweep checks FT8 timing and tones, not the faster four-tone FT4 pattern. | A faster relative of FT8, used in contests. |
| Globalstar | The sweep does not check the spreading codes used by Globalstar transmitters. | Satellite phones and trackers. |
| GSM at 1,800 MHz | The base station downlink is above the tuning range of the supported radios. | The same system as GSM, on a higher band. |
| HD Radio | The FM broadcast check does not identify the digital sidebands. | Digital radio alongside an analogue broadcast. |
| HFDL | The supported radios cannot tune to HFDL channels below 24 MHz. | Aircraft data link on short wave. |
| Homematic, EnOcean and similar | You can select EnOcean when listening. The sweep groups devices that rtl_433 recognises by function, not by home automation protocol. | Home automation at 868 MHz. |
| HRIT | Reception usually needs a dish aimed at the satellite. | Pictures from weather satellites that stay in one place. |
| HRPT | Reception usually needs a directional aerial that follows the satellite. | Full-quality weather satellite pictures near 1.7 GHz. |
| iDEN | The mobile network checks do not cover iDEN signalling. | An older trunked phone and radio system. |
| ILS marker beacon | The beam points upwards. The ILS check looks for guidance tones, not the marker’s keyed tone. | A beam at 75 MHz that aircraft pass over on approach. |
| Inmarsat Aero | The Inmarsat-C check does not cover this aircraft data link. | Aircraft messages by satellite. |
| Inmarsat BGAN | The Inmarsat-C check does not identify BGAN frames on the same band. | Satellite internet at 1.5 GHz. |
| ISDB-T | The digital television checks cover DVB-T and DVB-T2, not ISDB-T. | Terrestrial digital television. |
| JS8Call | You can select JS8 when listening. The sweep does not check the sync patterns for its different speeds. | Keyboard messages based on FT8. |
| LTE-M | Recognising an LTE carrier does not show whether it carries LTE-M traffic. | Mobile network service for devices, inside an LTE carrier. |
| Mobile phone transmissions | Phones use only parts of the channel for short times, so the proof used for base stations does not work. | Phones sending to an LTE or NR network. |
| Mode A and C replies | The replies have no checksum. Pulse spacing alone cannot rule out unrelated pulses. | Older radar transponder replies. |
| Navigation satellites | The sweep does not search for each satellite’s spreading code below the noise level. | GPS, Galileo, GLONASS and BeiDou. |
| NAVTEX | It is below the tuning range of the supported radios. | Safety messages for ships at 518 kHz and 490 kHz. |
| NB-IoT | The LTE check does not look for the narrowband sync signals used by NB-IoT. | Narrow mobile network channel for meters and sensors. |
| Non-directional beacon | It is below the tuning range of the supported radios. | Morse beacons on medium wave. |
| Olivia and other MFSK | You can select an Olivia tone count and bandwidth when listening. Those settings alone do not identify the mode. | Keyboard modes with many tones. |
| Orbcomm | Other satellite signals share this band. The sweep does not check Orbcomm frame timing. | Short messages from satellites at 137 MHz. |
| ProVoice | The EDACS check identifies the control channel, not the voice format on a traffic channel. | Digital voice on EDACS networks. |
| RDS2 | The FM broadcast check reads the original RDS carrier, not the extra RDS2 carriers. | More data carriers beside RDS on FM stations. |
| Small satellite telemetry | Satellites use several formats. A packet radio frame alone does not identify a satellite. | Many different formats, mostly at 145 and 435 MHz. |
| Spread-spectrum links | The sweep does not search for arbitrary spreading codes in the noise. | Signals spread so thin that they look like noise. |
| TETRA direct mode | The sweep checks for bursts to and from a base station, not the sync pattern for direct calls. | TETRA radios talking without a network. |
| TETRAPOL | TETRAPOL uses different signalling from TETRA. The TETRA sync check does not identify it. | Trunked radio for public safety and military use. |
| Thuraya | Other satellite services share the band. The sweep does not check Thuraya signalling. | Satellite phone service. |
| UK smart meter long-range radio | The smart meter Zigbee check covers the home network, not the long-range link. | Long-range links for meters at 412 to 424 MHz. |
| UMTS (3G) | The mobile network checks do not cover the 3G UMTS waveform. | Third-generation mobile networks. |
| VDES | An AIS signal alone does not identify the additional VDES data channels. | Maritime data links that include AIS. |
| VDL mode 4 | The VDL mode 2 check does not cover this aircraft data link. | Aircraft position data link. |
| Weather satellite picture (NOAA APT) | NOAA switched off the last satellites that sent it in 2025. | Analogue pictures of the Earth from the older NOAA weather satellites. |
| Wi-Fi | It is above the tuning range of the supported radios. | Wireless networks at 2.4, 5 and 6 GHz. |
| Wi-SUN | Other networks also use SUN-FSK. Identifying that waveform does not establish that the network is Wi-SUN. | Mesh networks for meters and street lights. |
| Wind profiler and meteor radar | A repeating radar pulse pattern alone does not tell you what the radar measures. | Wind profilers and meteor radars between 30 and 65 MHz. |
| WSPR | A transmission lasts nearly two minutes, longer than a typical sweep recording. You can select WSPR when listening. | Very weak and slow amateur beacons. |
| Zigbee and Thread | The 2.4 GHz channels are above the tuning range of the supported radios. | Smart home networks at 2.4 GHz. Smart meters near 868 MHz are a type of their own. |
