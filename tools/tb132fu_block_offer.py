#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build the optional TB132FU v2 offer from already audited, signed packages.

Keep the single full package in files[0]. This module has no delivery actions
and never accepts unverified bytes as a source of an incremental offer.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from tb132fu_block_delta import (
    BINARY, BINARY_DIGEST, CERT, META, PARTS, PROTO, SCRIPT, Full, actual_ranges,
    audit_entries, pair, pinned, read_pairs, require, sha,
)
from tb132fu_block_replay import validate_program


def origin(url: str, leaf: str) -> tuple[str, int]:
    require(isinstance(url, str) and url.isascii() and all(32 < ord(c) < 127 for c in url),
            "invalid download URL")
    parts = urlsplit(url)
    require(parts.scheme == "https" and parts.hostname and not parts.fragment and
            parts.username is None and parts.password is None and not parts.query and
            re.fullmatch(r"[A-Za-z0-9./_-]+", parts.path), "invalid package route")
    path = parts.path.split("/")
    require(path[0] == "" and not any(x in ("", ".", "..") for x in path[1:]) and
            path.count(leaf) == 1 and (path[-1] == leaf or path[-2:] == [leaf, "download"]),
            "download path does not identify the package")
    require(parts.port is None or 0 < parts.port <= 65535, "invalid port")
    return parts.hostname, parts.port or 443


def full_card(target: Full, url: str, version: str, changelog: str | None = None) -> list[dict]:
    """Generate a full-only v2 card. Caller verifies the actual signature separately."""
    expected = target.state()
    origin(url, target.archive.name)
    require(isinstance(version, str) and 0 < len(version) <= 80 and version.strip() == version,
            "invalid display version")
    pinned(target.archive, target.ota_sha)
    ranges = actual_ranges(target.archive)
    require(ranges == target.props["ota-property-files"].strip(), "full metadata offsets")
    file = dict(filename=target.archive.name, size=target.archive.stat().st_size,
                os_sdk_level=int(expected["sdk_level"]), os_patch_level=expected["security_patch_level"],
                sha256=target.ota_sha, ota_property_files=ranges, url=url)
    if changelog is not None:
        file["changelog_url"] = changelog
    return [dict(datetime=expected["timestamp"], type="stable", version=version, files=[file])]


def with_incremental(
    baseline: list[dict], source: Full, target: Full, archive: Path, url: str, verification: dict
) -> list[dict]:
    """Require exact full and incremental bindings and retain the complete full fallback."""
    pair(source, target)
    require(len(baseline) == 1 and isinstance(baseline[0], dict), "one release required")
    card = baseline[0]
    require(isinstance(card.get("files"), list) and len(card["files"]) == 1 and
            isinstance(card["files"][0], dict), "one full file required")
    full = card["files"][0]
    require(baseline == full_card(target, full["url"], card["version"], full.get("changelog_url")),
            "full card mismatch")
    pre, post = source.state(), target.state()
    require(pre["sdk_level"] == post["sdk_level"] and pre["device"] == post["device"] == "TB132FU",
            "incompatible source and target")
    require(verification.get("source") == pre and verification.get("target") == post and
            verification.get("signature") is True and verification.get("boot") == target.boot and
            verification.get("slot") == "a" and verification.get("stash") == 0 and
            verification.get("modified_boot_rejected") is True and
            verification.get("unchanged_installer") == BINARY_DIGEST,
            "missing package proof")
    parts = verification["partitions"]
    require(set(parts) == set(PARTS) and all(
        row["logical_sha256"] == target.filesystems[name]["logical_sha256"] and
        row["negative_source_groups"] > 0 and row["interrupted_new_replay"] is True and
        row["post_damage_rejected"] is True for name, row in parts.items()
    ), "incomplete partition proof")
    pinned(archive, verification["sha256"])
    require(0 < archive.stat().st_size == verification["size"] < full["size"] and
            verification["sha256"] != full["sha256"] and
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,165}-incremental-ota\.zip", archive.name),
            "invalid incremental name or no size saving")
    require(origin(url, archive.name) == origin(full["url"], target.archive.name) and
            urlsplit(url).netloc == urlsplit(full["url"]).netloc,
            "different download origin")
    ranges = actual_ranges(archive)
    with ZipFile(archive) as z:
        audit_entries(z)
        validate_program(z.read(SCRIPT))
        meta = read_pairs(z.read(META))
        require(meta["ota-type"] == "BLOCK" and meta["ota-required-cache"] == "0" and
                meta["pre-device"] == pre["device"] and meta["pre-build"] == pre["build"] and
                meta["pre-build-incremental"] == pre["build_incremental"] and
                meta["post-build"] == post["build"] and
                meta["post-build-incremental"] == post["build_incremental"] and
                meta["post-timestamp"] == str(post["timestamp"]) and
                meta["post-sdk-level"] == post["sdk_level"] and
                meta["post-security-patch-level"] == post["security_patch_level"] and
                meta["ota-property-files"].strip() == ranges and
                not {"ota-wipe", "ota-downgrade", "spl-downgrade"}.intersection(meta) and
                z.getinfo(PROTO).file_size > 0 and sha(z.read(BINARY)) == BINARY_DIGEST and
                sha(z.read(CERT)) == source.cert == target.cert and sha(z.read("boot.img")) == target.boot,
                "incremental contents disagree with the verification record")
    smaller = dict(filename=archive.name, size=archive.stat().st_size, url=url, sha256=verification["sha256"],
                   os_sdk_level=full["os_sdk_level"], os_patch_level=full["os_patch_level"],
                   ota_property_files=ranges)
    offer = dict(format="tb132fu-block-v1", pre_device=pre["device"], pre_build=pre["build"],
                 pre_build_incremental=pre["build_incremental"], pre_timestamp=pre["timestamp"],
                 post_build=post["build"], post_build_incremental=post["build_incremental"],
                 post_timestamp=post["timestamp"], full_sha256=target.ota_sha, file=smaller)
    result = copy.deepcopy(baseline)
    result[0]["incrementals"] = [offer]
    return result
