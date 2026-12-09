# LG C1 HDMI DTS passthrough

Experimental DTS, DTS-HD Master Audio and DTS:X passthrough from an HDMI source to an eARC receiver on a rooted LG C1. The receiver decodes the audio. This does not add a TV decoder or handle audio from webOS apps. For app audio, see [earc_route](https://github.com/Mokto/earc_route).

## Compatibility

- **TV:** Rooted LG C1 with Homebrew Channel and working root SSH. The current profile is firmware **03.53.45** only and requires matching stock files. `check` is read-only and refuses unsupported builds. Do not bypass a failed check.
- **Receiver:** Connect an eARC receiver or soundbar that advertises both DTS and DTS-HD to **HDMI 2**. Connect the source to another HDMI input. On the TV, turn on **eARC Support** and set **Digital Sound Output** to **Pass Through**. Enable bitstream passthrough on the source. Kodi, ADB and network debugging are not required.
- **Verified so far:** Playback on **HDMI 1** of an OLED55C14LB with a Shield and Sony STR-DN1080. The watcher also follows HDMI 3 and 4, but DTS advertisement and playback on those ports are unverified. Full-length playback, pause and seek, direct format switches and startup after reboot are not yet verified.

## Check and install

1. On your computer, download `lg-hdmi-dts-0.1.0.tar.gz` and `SHA256SUMS` from [v0.1.0](https://github.com/Mokto/lg-hdmi-dts/releases/tag/v0.1.0). In the download directory, verify the archive with `sha256sum -c SHA256SUMS` on Linux or `shasum -a 256 -c SHA256SUMS` on macOS.
2. Replace `YOUR_TV_IP`. Copy the verified archive into a private staging directory on the TV, then run the compatibility check and installer. `-O` uses legacy SCP, which works without an SFTP server on the TV. If `check` fails, the installer does not run. These commands do not restart audio, and installation leaves the service disabled.

   ```sh
   TV=YOUR_TV_IP
   STAGE=$(ssh "root@$TV" 'mktemp -d /tmp/lg-hdmi-dts.XXXXXX') &&
     scp -O lg-hdmi-dts-0.1.0.tar.gz "root@$TV:$STAGE/" &&
     ssh "root@$TV" "cd '$STAGE' && tar -xzf lg-hdmi-dts-0.1.0.tar.gz &&
       cd lg-hdmi-dts-0.1.0 && python -B lg-hdmi-dts.py check && python -B lg-hdmi-dts.py install"
   ```

3. With the receiver on and nobody using the TV, connect over SSH and enable the watcher. This restarts the TV's audio services and enables the Homebrew Channel boot hook.

   ```sh
   ssh "root@$TV"
   ```

   On the TV:

   ```sh
   cd /var/lib/webosbrew/lg-hdmi-dts
   python -B lg-hdmi-dts.py on
   python -B lg-hdmi-dts.py status
   ```

Select the HDMI source and let it go idle before testing a DTS title. Allow about 20–30 seconds for the TV to update its HDMI audio advertisement. Run `status` again: expect `ActiveState=active`, all three files mounted, and `hdmi1_dts=True` and `hdmi1_dtshd=True` when testing HDMI 1. An active service with no mounts can mean it is waiting for a compatible eARC receiver. Check the codec on the receiver itself; the TV's status does not prove that DTS playback works.

## Turn off or remove

```sh
cd /var/lib/webosbrew/lg-hdmi-dts
python -B lg-hdmi-dts.py off     # also disables startup at boot
python -B lg-hdmi-dts.py remove  # only needed to uninstall
```

Stopping restarts the stock audio services. If the stock HDMI advertisement is not verified, select each affected input with the corresponding source awake, or reboot with the service off. If the watcher fails, systemd attempts the same stock rollback and disables the next boot. If audio stays broken, run `off` over SSH and reboot. The stock files themselves are never overwritten.

No LG firmware binaries are distributed. Patched copies are generated in `/run` from the exact stock files on the TV and bind-mounted; the stock files are not overwritten.

## Experimental: kernel route (`kmod/dts_route`)

[kmod/dts_route](kmod/dts_route/README.md) is an optional kernel module that does the watcher's DTS routing inside the
TV's kernel, in step with LG's own type readers. It keeps this project's three patches and replaces only the watcher. On
a C1 03.53.45 with an eARC receiver it picks the route per stream: DTS-HD MA and DTS:X played losslessly as HBR, plain DTS
with the compressed label, and Dolby and PCM were untouched (TV run 2026-12-08). It also
covers two failures seen with the HDMI route: libumi switching the eARC output to mixing (`mo 1`) about 1.5 s into a
DTS-HD stream, and a DTS-HD start landing inside the ahdmi deferral window. It is loaded by hand for now
(`kmod/dts_route/tv/dts_route_tv.sh`); see its [design notes](kmod/dts_route/docs/DESIGN.md).

Run the offline checks with `python3 -B tools/test.py`. See [RESEARCH.md](RESEARCH.md) for what the prototype proved and the remaining acceptance tests.
