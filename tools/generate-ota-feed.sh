#!/usr/bin/env bash

# Generate the Pure Pixel TB132FU updater feed from an already audited OTA.
# The OTA's own metadata is authoritative for timestamp, SDK, SPL, and byte
# ranges, so none of those values are copied by hand.

set -euo pipefail
umask 027

usage() {
    printf 'Usage: %s AUDITED_OTA.zip HTTPS_DOWNLOAD_URL NEW_FEED.json [HTTPS_CHANGELOG_URL]\n' "$0"
}

if [[ $# -lt 3 || $# -gt 4 ]]; then
    usage >&2
    exit 2
fi

ota=$(realpath -e -- "$1")
download_url=$2
output=$(realpath -m -- "$3")
changelog_url=${4:-}

[[ "$download_url" == https://* ]] || {
    printf 'OTA download URL must use HTTPS.\n' >&2
    exit 1
}
[[ -z "$changelog_url" || "$changelog_url" == https://* ]] || {
    printf 'Changelog URL must use HTTPS.\n' >&2
    exit 1
}
[[ ! -e "$output" ]] || {
    printf 'Refusing to overwrite feed: %s\n' "$output" >&2
    exit 1
}
[[ -d "$(dirname -- "$output")" ]] || {
    printf 'Feed parent directory does not exist.\n' >&2
    exit 1
}

for tool in awk jq sha256sum stat unzip; do
    command -v "$tool" >/dev/null || {
        printf 'Missing required host tool: %s\n' "$tool" >&2
        exit 1
    }
done

metadata=$(unzip -p -- "$ota" META-INF/com/android/metadata)
property() {
    local key=$1
    printf '%s\n' "$metadata" | awk -F= -v wanted="$key" '
        $1 == wanted {
            value = substr($0, length($1) + 2)
            sub(/[[:space:]]+$/, "", value)
        }
        END { print value }
    '
}

ota_type=$(property ota-type)
device=$(property pre-device)
build=$(property post-build-incremental)
timestamp=$(property post-timestamp)
sdk=$(property post-sdk-level)
spl=$(property post-security-patch-level)
property_files=$(property ota-property-files)

case "$ota_type" in
    AB|BLOCK)
        ;;
    *)
        printf 'Refusing unsupported OTA type: %s\n' "${ota_type:-missing}" >&2
        exit 1
        ;;
esac
# The first v2 file must work on every eligible predecessor. A smaller
# download belongs in the separate, source-qualified incrementals list.
if grep -Eq '^(pre-build|pre-build-incremental|ota-downgrade|ota-wipe|spl-downgrade)=' <<<"$metadata"; then
    printf 'The public fallback must be a full package without a source, wipe or downgrade flag.\n' >&2
    exit 1
fi
spl_pattern='^2026-08-[0-9][0-9]$'
version=17
qpr2=false
case "$build" in
    PurePixel17.2.TB132FU.R8|PurePixel17.2.TB132FU.R9|PurePixel17.2.TB132FU.R1[0-3]|PurePixel17.2.TB132FU.R14.rev6|PurePixel17.2.TB132FU.R15)
        qpr2=true
        ;;
    PurePixel17.2.TB132FU.*)
        printf 'Unlisted QPR2 build. Private test releases cannot be advertised.\n' >&2
        exit 1
        ;;
esac
if [[ "$build" == PurePixel17.TB132FU.R7 || "$qpr2" == true ]]; then
    [[ "$ota_type" == BLOCK ]] || {
        printf 'Pure Pixel R7 through R15 require a classic BLOCK OTA.\n' >&2
        exit 1
    }
    spl_pattern='^2026-11-01$'
    if [[ "$qpr2" == true ]]; then
        spl_pattern='^2026-12-01$'
        version=17.2
    fi
fi

# Signed R7 and QPR2 metadata use the fitted Lenovo device name.
[[ "$device" == tb132fu ||
    ( "$device" == TB132FU &&
      ( "$build" == PurePixel17.TB132FU.R7 || "$qpr2" == true ) ) ]] || {
    printf 'Refusing OTA for device: %s\n' "$device" >&2
    exit 1
}
[[ "$timestamp" =~ ^[0-9]+$ && "$sdk" == 37 ]] || {
    printf 'Invalid timestamp or SDK metadata.\n' >&2
    exit 1
}
[[ "$spl" =~ $spl_pattern ]] || {
    printf 'Unexpected security patch level: %s\n' "${spl:-missing}" >&2
    exit 1
}
if [[ "$ota_type" == AB ]]; then
    for required_range in payload_metadata.bin payload.bin payload_properties.txt; do
        [[ ",$property_files," == *",$required_range:"* ]] || {
            printf 'A/B OTA property-file range is missing: %s\n' "$required_range" >&2
            exit 1
        }
    done
else
    for forbidden_range in payload_metadata.bin payload.bin payload_properties.txt; do
        [[ ",$property_files," != *",$forbidden_range:"* ]] || {
            printf 'Block OTA unexpectedly advertises A/B payload range: %s\n' \
                "$forbidden_range" >&2
            exit 1
        }
    done
fi

filename=$(basename -- "$download_url")
filename=${filename%/download}
if [[ "$filename" == download || "$filename" == files || "$filename" != *.zip ]]; then
    # SourceForge URLs conventionally end in /download, so use the preceding
    # path component as the displayed filename.
    url_without_download=${download_url%/download}
    filename=${url_without_download##*/}
fi
[[ "$filename" == *.zip ]] || {
    printf 'Could not derive a ZIP filename from URL: %s\n' "$download_url" >&2
    exit 1
}

# All R14 packages use the same download name. Only the selected revision
# can occupy that route, even when an earlier full ZIP is still available.
if [[ "$build" == PurePixel17.2.TB132FU.R14.rev6 || "$filename" == PurePixel17.2-TB132FU-R14-* ]]; then
    [[ "$build" == PurePixel17.2.TB132FU.R14.rev6 && "$timestamp" == 1797871979 &&
       "$sdk" == 37 && "$ota_type" == BLOCK ]] || {
        printf 'Wrong release for the R14 full download.\n' >&2
        exit 1
    }
    [[ "$filename" == PurePixel17.2-TB132FU-R14-K8-full-ota.zip &&
       "$device" == TB132FU && "$(property ota-required-cache)" == 0 &&
       "$(property post-build)" == "Lenovo/aosp_tb132fu/TB132FU:17/CP4A.261205.010/$build:user/release-keys" ]] || {
        printf 'Unexpected R14 revision 6 package or identity.\n' >&2
        exit 1
    }
fi

# Match the R15 public route to its exact signed full package.
if [[ "$build" == PurePixel17.2.TB132FU.R15 || "$filename" == PurePixel17.2-TB132FU-R15-* ]]; then
    [[ "$build" == PurePixel17.2.TB132FU.R15 && "$timestamp" == 1798624353 &&
       "$filename" == PurePixel17.2-TB132FU-R15-K9-full-ota.zip &&
       "$device" == TB132FU && "$(property ota-required-cache)" == 0 &&
       "$ota_type" == BLOCK && "$sdk" == 37 && "$spl" == 2026-12-01 &&
       "$(property post-build)" == "Lenovo/aosp_tb132fu/TB132FU:17/CP4A.261205.010/$build:user/release-keys" ]] || {
        printf 'R15 requires its qualified full package and build identity.\n' >&2
        exit 1
    }
fi

sha256=$(sha256sum "$ota" | awk '{print $1}')
size=$(stat -c '%s' "$ota")
if [[ "$build" == PurePixel17.2.TB132FU.R15 ]]; then
    [[ "$sha256" == 0790b3cdb43844754b046e46118f217734501610c1fe9ec3b14d6f2ed39c4fdd && "$size" == 2464646756 ]] || {
        printf 'The R15 file differs from the selected signed OTA.\n' >&2
        exit 1
    }
fi
if [[ "$build" == PurePixel17.2.TB132FU.R14.rev6 ]]; then
    [[ "$sha256" == f80751628478e3ba0e0aef6bf205de196f6ea9cfa4b135f9c5f7f284fad827e1 && "$size" == 2464719016 ]] || {
        printf 'The R14 file differs from the selected signed OTA.\n' >&2
        exit 1
    }
fi

jq -n \
    --argjson datetime "$timestamp" \
    --arg filename "$filename" \
    --arg spl "$spl" \
    --argjson sdk "$sdk" \
    --arg ranges "$property_files" \
    --arg sha256 "$sha256" \
    --argjson size "$size" \
    --arg url "$download_url" \
    --arg version "$version" \
    --arg changelog_url "$changelog_url" \
    '[{
      datetime: $datetime,
      files: [({
        filename: $filename,
        os_patch_level: $spl,
        os_sdk_level: $sdk,
        ota_property_files: $ranges,
        sha256: $sha256,
        size: $size,
        url: $url
      } + if $changelog_url == "" then {} else {
        changelog_url: $changelog_url
      } end)],
      type: "stable",
      version: $version
    }]' >"$output"

jq -e --arg version "$version" '
    length == 1 and
    .[0].type == "stable" and
    .[0].version == $version and
    (.[0].files | length == 1)
' "$output" >/dev/null

printf 'Generated TB132FU updater feed: %s\n' "$output"
