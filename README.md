# Pure Pixel 17.2 R14 Android platform integration

Source-only Android 17.2 QPR2 platform patches for the Lenovo Tab P11 Pro Gen 2
(TB132FU). R14 uses the Android 17.2 QPR2 platform base and the December 1, 2026
platform security level. About tablet reports the shared Linux 6.12.119 K8 kernel.

- [R14 Android device tree](https://github.com/error311/android_device_lenovo_tb132fu/tree/purepixel17-r14-k8-rev6)
- [Linux 6.12.119 K8 source](https://github.com/error311/tb132fu-kernel/tree/purepixel17-r14-k8-rev6)
- [Pure Pixel 17 R7 platform branch](https://github.com/error311/purepixel17-tb132fu-platform/tree/purepixel17-tb132fu-r7)
- [Pure Pixel 17 R6 platform branch](https://github.com/error311/purepixel17-tb132fu-platform/tree/purepixel17-tb132fu-r6)

R14 adjusts composition timing for 120 Hz scrolling with a video in
picture-in-picture. Bluetooth coordinates background scans with address
changes. Precision Pen 3 notifications respect the sleeping display.
The stock vendor partition retains its December 5, 2024 security patch level.

Revision 3 uses GPU composition for large SDR graphics layers that
need downscaling on the internal display. This keeps the display and
video decoder from competing for the same scaler during playback.
Revision 6 pairs this platform with the K8 standby fix and matching
Boot Arch support. The Android patches are unchanged.

Revision 5 keeps landscape SDR video fitted to the player during
adaptive quality changes from 480p through 1440p. A new frame can
arrive before the player updates its layout or after it. SurfaceFlinger
uses the current destination during either transition and returns to
normal scaling when the sizes match.

The size check uses the same effective sRGB dataspace as composition for
untagged buffers. Explicit wide color, HDR, protected buffers and cropped
content keep their existing behavior.

The feed generator accepts the selected revision 6 full OTA on the R14 route.
Keep the full package available when adding future incremental offers.

## Apply the patch set

Start with a clean AOSP Android 17.2 QPR2 checkout
at the android-17.0.0_r2 manifest tag. Place
`manifest/tb132fu-platform-bases.xml` in the checkout's `.repo/local_manifests/`
directory and sync the projects listed in `PROJECTS.tsv`. Once they are at the
recorded base revisions, run the patch helper.

```sh
./apply-patches.sh /path/to/aosp
```

The helper verifies the input revisions, patch checksums, and expected output
tree for each project. Bring the Android device tree into the checkout and
supply any separately obtained vendor and Google dependencies for your own
build. Repository checksums and expected trees are source provenance.

## Optional host change

The R14 build host also used [a Blueprint patch](tools/blueprint-manifest-pacing.patch)
to limit concurrent writes of the large TB132FU Ninja manifests. Apply this
patch separately in `build/blueprint` at AOSP revision
`28f71a0a1ed9a49ae3d8a769f62c6dd8851d1013` if you want the same host
behavior. It leaves the number of shards and the generated build actions
unchanged.

## OTA migration

Public R7 needs the one-time [signed Updater hotfix](https://sourceforge.net/projects/purepixel17-tb132fu/files/R7/Updater-Hotfix/) before upgrading through Settings.
[Hotfix source](migration/) is available here. R8 and later include the
fixed Updater and use the `tb132fu-v2.json` release feed.

## Smaller updates

Install the signed full R14/K8 update first. Revision 2 adds support for
smaller downloads from a matching installed release. Full packages stay
available. To request one, turn on **Always download full updates** in
Updater preferences and check again. Keep a backup before installing.

## OTA developer tools

`tools/generate-ota-feed.sh` renders updater feed data from an audited
OTA and a supplied HTTPS download URL. It recognizes the classic recovery
packages for Pure Pixel R7 through R14. `tools/tb132fu-k1-ota-assertions.py`
supplies and checks classic recovery device admission for the unlocked slot-A
K1 OTA. These host tools operate on local inputs.


The `tb132fu_block_delta`, `tb132fu_block_replay` and
`tb132fu_block_offer` Python modules implement the fixed-address BLOCK
format, offline image comparisons and optional v2 offer. They require
audited full packages and their matching target files and verification
records. Pass the release receipt, its expected SHA-256 and its original
build manifest path to `Full.audited`. The manifest is checked against
the recorded digest. Package signing, signature verification and on-device testing
are separate steps. Keep the full download in `files[0]`.
