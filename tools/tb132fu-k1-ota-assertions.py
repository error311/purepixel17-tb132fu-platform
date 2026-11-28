"""Explicit unlocked/slot-A extension for the promoted K1 full recovery OTA.

Passed to AOSP ota_from_target_files with --device_specific. The unchanged
packaged device hook remains hash-pinned and runs first. No partition-writing
hook is provided. Legacy locked-device OTA generation does not select this file.
"""
import hashlib
import re

EXPECTED_PACKAGED_BASE_SHA256 = '6f00902aeac7dc3cd0d28eb81173254a0a734b6edd648d794d96fcae147622ef'

# Current AOSP emits the fitted uppercase TARGET_DEVICE. Adapt only this
# exact known statement for the unchanged, hash-pinned packaged hook.
CURRENT_DEVICE_ASSERTION = r'getprop("ro.product.device") == "TB132FU" || abort("E3004: This package is for \"TB132FU\" devices; this is a \"" + getprop("ro.product.device") + "\".");'

ADMISSION = '''(getprop("ro.boot.flash.locked") == "0" &&
 getprop("ro.boot.slot_suffix") == "_a" &&
 getprop("ro.boot.verifiedbootstate") == "orange" &&
 (getprop("ro.boot.vbmeta.device_state") == "" ||
  getprop("ro.boot.vbmeta.device_state") == "unlocked")) ||
 abort("E3117: This K1 full OTA requires an unlocked TB132FU active on slot A.");'''


def FullOTA_Assertions(info):
    if (info.info_dict.get('ab_update') != 'false' or
            info.info_dict.get('allow_non_ab') != 'true' or
            info.info_dict.get('recovery_as_boot') != 'true'):
        raise RuntimeError('K1 extension requires the qualified full non-A/B recovery target')
    base = info.input_zip.read('META/releasetools.py')
    if hashlib.sha256(base).hexdigest() != EXPECTED_PACKAGED_BASE_SHA256:
        raise RuntimeError('Packaged TB132FU assertion hook changed; review it before generation')
    namespace = {}
    exec(compile(base, 'META/releasetools.py', 'exec'), namespace)
    if info.script.script and info.script.script[-1] == CURRENT_DEVICE_ASSERTION:
        info.script.script[-1] = CURRENT_DEVICE_ASSERTION.replace(
            'getprop("ro.product.device") == "TB132FU"',
            'getprop("ro.product.device") == "tb132fu"', 1)
    namespace['FullOTA_Assertions'](info)
    info.script.AppendExtra(ADMISSION)


def IncrementalOTA_Assertions(info):
    raise RuntimeError('K1 release admits only full BLOCK recovery OTAs')


def audit_generated_script(script):
    if script.count(ADMISSION) != 1:
        raise RuntimeError('Generated OTA lacks the exact unlocked slot-A admission')
    end = script.index(ADMISSION) + len(ADMISSION)
    consumers = list(re.finditer(
        r'\b(?:block_image_update|map_partition|unmap_partition|package_extract_file|'
        r'write_raw_image|format)\s*\(', script))
    if not consumers or any(item.start() < end for item in consumers):
        raise RuntimeError('Generated OTA touches a partition before admission')
    return {'status': 'EXACT_UNLOCKED_SLOT_A_ASSERTIONS_BEFORE_PARTITION_OPERATIONS_PASS',
            'actual_source_recovery_properties_and_OTA_runtime_pending': True}


if __name__ == '__main__':
    import argparse
    import json
    from pathlib import Path
    parser = argparse.ArgumentParser()
    parser.add_argument('--audit-script', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(audit_generated_script(args.audit_script.read_text())))
