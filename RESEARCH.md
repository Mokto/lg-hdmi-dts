# LG C1 HDMI audio notes

## Compatibility

The tested prototype used an OLED55C14LB on firmware 03.53.45 with a Shield, Kodi and a Sony STR-DN1080. The boot service validates the kernel, firmware, three stock SHA-256 hashes, mixer controls and HDMI mapping. A different firmware needs its own analysis and validation; similar webOS versions do not imply compatibility.

The stock driver EDID's HDMI vendor block gives this map. The V4L2 EDID ioctl uses a different, one-based selector. The watcher reads the driver's EDID file by kernel index.

| Physical socket | HDMI audio event index | V4L2 EDID selector | DTS playback tested |
| --- | ---: | ---: | --- |
| HDMI 1 | 3 | 4 | Prototype and installed service |
| HDMI 2 (eARC) | 2 | 3 | Not a watched input |
| HDMI 3 | 1 | 2 | No |
| HDMI 4 | 0 | 1 | No |

## What failed and what worked

- **DTS core, 48 kHz:** The TV briefly reported No Audio and stopped its PCM decoder before it classified DTS. After the stop, the HDMI DSP could fill the right shared bypass buffer while the eARC DSP never read a byte. A short deferral of the stock PCM-to-No-Audio path let the watcher keep the original route. One transition after Dolby Digital still needed a rebuild because the source first reported AC-3 and only reported DTS about 390 ms after the clock change.
- **DTS-HD MA and DTS:X, 192 kHz:** eARC byte counts alone were not evidence of valid audio: some runs sent muted data at the same rate as TrueHD. The working route used the TV's raw high-bitrate input and the audio service's TrueHD route selection. The label is used for routing only. The receiver reported DTS-HD MA and DTS:X, showing the forwarded payload was not being transcoded. The DSP input needed to be started and unmuted at the correct rate.
- **EDID:** The TV could rewrite the input EDID about 17 seconds after the first write, invalidating a route that previously looked ready. DTS routing is gated on the HDMI input's actual advertised formats. After rolling back the prototype, a stale EDID returned to stock once the relevant input was selected.
- **Receiver verification:** In the final HDMI 1 matrix, playback passed for TrueHD Atmos, DTS:X, Dolby Digital, DTS core, multichannel PCM and DTS-HD MA, with idle gaps. DD+ Atmos passed in the earlier matrix. DTS-HD MA was reported to sound good on a separate trial. The actual PCM channel count was not recorded. No full-length or direct-transition result is available.

## Installed service smoke test

The installed service started with all three patched files mounted and both stock audio services running. HDMI 1 advertised DTS and DTS-HD, and the idle PCM bypass and eARC gate read back as ready with no codec override active. HDMI 3 and 4 did not advertise DTS while HDMI 1 was selected. The TV owner subsequently confirmed playback works with the installed service. The exact receiver format, run length, pause and seek behavior, and startup after reboot were not recorded for this run.

## Before declaring stable support

1. On HDMI 1, use the boot service for a full-length DTS-HD MA or DTS:X film. Check the receiver's Stream information, listen for dropouts, and test pause, resume and seek.
2. Switch directly between DTS core, DTS-HD MA, DTS:X, DD, DD+ Atmos, TrueHD Atmos and multichannel PCM. Record receiver codec, clean audio and PCM channel count separately. Repeat on HDMI 3 and 4, including verification that each input advertises DTS and DTS-HD.
3. Test a source other than the Shield. Reboot with the service enabled, then test `off`, `remove` and a watcher failure. Verify stock hashes, a cleared codec override and stock EDIDs on the physical inputs afterward.

QEMU can run the patched ARM instructions and verify the logic of the short No Audio deferral and receiver descriptor filtering. It cannot verify HDMI signalling, the TV DSPs or what the receiver decodes.
