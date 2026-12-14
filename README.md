# Pure Pixel 17.2 R13 Android platform integration

Source-only Android 17.2 QPR2 platform patches for the Lenovo Tab P11 Pro Gen 2
(TB132FU). R13 uses the Android 17.2 QPR2 platform base and the December 1, 2026
platform security level. About tablet reports the shared Linux 6.12.119 K7 kernel.

- [R13 Android device tree](https://github.com/error311/android_device_lenovo_tb132fu/tree/purepixel17-r13-k7)
- [Linux 6.12.119 K7 source](https://github.com/error311/tb132fu-kernel/tree/purepixel17-r13-k7)
- [Pure Pixel 17 R7 platform branch](https://github.com/error311/purepixel17-tb132fu-platform/tree/purepixel17-tb132fu-r7)
- [Pure Pixel 17 R6 platform branch](https://github.com/error311/purepixel17-tb132fu-platform/tree/purepixel17-tb132fu-r6)

R13 includes changes to print preview, picture-in-picture and video rendering.
Settings adds touch vibration length, display color management, separate
Vibrant intensity controls for SDR and HDR, and Dolby Atmos profiles.
The stock vendor partition retains its December 5, 2024 security patch level.

## Apply the patch set

Start with a clean AOSP Android 17.2 QPR2 checkout
at the android-17.0.0_r2 manifest tag. Place
`manifest/tb132fu-platform-bases.xml` in the checkout's `.repo/local_manifests/`
directory and sync the projects listed in `PROJECTS.tsv`. Once they are at the
recorded base revisions, run:

```sh
./apply-patches.sh /path/to/aosp
```

The helper verifies the input revisions, patch checksums, and expected output
tree for each project. Bring the Android device tree into the checkout and
supply any separately obtained vendor and Google dependencies for your own
build. Repository checksums and expected trees are source provenance.

## OTA migration

Public R7 needs the one-time [signed Updater hotfix](https://sourceforge.net/projects/purepixel17-tb132fu/files/R7/Updater-Hotfix/) before upgrading through Settings.
[Hotfix source](migration/) is available here. R8 and later include the
fixed Updater and use the `tb132fu-v2.json` release feed.

## OTA developer tools

`tools/generate-ota-feed.sh` renders updater feed data from an audited
OTA and a supplied HTTPS download URL. It recognizes the classic recovery
packages for Pure Pixel R7 through R13. `tools/tb132fu-k1-ota-assertions.py`
supplies and checks classic recovery device admission for the unlocked slot-A
K1 OTA. These host tools operate on local inputs.
