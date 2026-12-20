#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
WHEELHOUSE="${WHEELHOUSE:-$ROOT_DIR/wheelhouse/linux-arm64}"
BUILD_IMAGE="${LAMBDA_BUILD_IMAGE:-public.ecr.aws/lambda/python:3.13}"
BUILD_DIR="${BUILD_DIR:-$ROOT_DIR/build}"
OUTPUT_ZIP="${OUTPUT_ZIP:-$BUILD_DIR/market-data.zip}"
MAX_ZIP_BYTES="${MAX_ZIP_BYTES:-52428800}"
MAX_UNZIPPED_BYTES="${MAX_UNZIPPED_BYTES:-262144000}"
LOCKFILE="$ROOT_DIR/requirements-runtime-linux-arm64.lock"

fail() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

for limit in "$MAX_ZIP_BYTES" "$MAX_UNZIPPED_BYTES"; do
    [[ "$limit" =~ ^[0-9]+$ && "$limit" -gt 0 ]] \
        || fail "Artifact size limits must be positive integers."
done

[[ -f "$LOCKFILE" ]] || fail "Runtime lockfile not found: $LOCKFILE"
[[ -d "$WHEELHOUSE" ]] || fail "Linux arm64 wheelhouse not found: $WHEELHOUSE"
find "$WHEELHOUSE" -maxdepth 1 -type f -name '*.whl' -print -quit | grep -q . \
    || fail "No wheels found in $WHEELHOUSE; stage the locked Linux arm64 wheels first."
command -v docker >/dev/null 2>&1 || fail "Docker is required to build the AL2023 arm64 package."
docker image inspect "$BUILD_IMAGE" >/dev/null 2>&1 \
    || fail "Build image is not staged locally: $BUILD_IMAGE"
image_platform="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$BUILD_IMAGE")"
[[ "$image_platform" == "linux/arm64" ]] \
    || fail "Build image must be linux/arm64; found $image_platform."

mkdir -p "$BUILD_DIR" "$(dirname "$OUTPUT_ZIP")"
PACKAGE_DIR="$(mktemp -d "$BUILD_DIR/.market-data-package.XXXXXX")"
TEMP_ZIP="$(mktemp "$(dirname "$OUTPUT_ZIP")/.market-data-zip.XXXXXX")"
cleanup() {
    rm -rf -- "$PACKAGE_DIR"
    rm -f -- "$TEMP_ZIP"
}
trap cleanup EXIT

docker run \
    --rm \
    --interactive \
    --pull=never \
    --network=none \
    --platform linux/arm64 \
    --entrypoint /bin/bash \
    --volume "$ROOT_DIR:/work:ro" \
    --volume "$WHEELHOUSE:/wheelhouse:ro" \
    --volume "$PACKAGE_DIR:/out" \
    "$BUILD_IMAGE" \
    -s <<'CONTAINER_SCRIPT'
set -euo pipefail

python -m pip install \
    --no-index \
    --find-links=/wheelhouse \
    --only-binary=:all: \
    --require-hashes \
    --no-deps \
    --no-compile \
    --target=/out \
    -r /work/requirements-runtime-linux-arm64.lock
cp -R /work/src/research_engine /out/research_engine
mkdir -p /out/THIRD_PARTY_LICENSES
cp -R /work/licenses/native/. /out/THIRD_PARTY_LICENSES/
export PYTHONPATH=/out

python - <<PYTHON_CHECK
from email.parser import BytesParser
from fnmatch import fnmatch
from pathlib import Path
import platform
import re
import sys

package = Path("/out")
os_release = platform.freedesktop_os_release()
if os_release.get("ID") != "amzn" or os_release.get("VERSION_ID") != "2023":
    raise SystemExit("Build container must be Amazon Linux 2023.")
if sys.version_info[:2] != (3, 13) or platform.machine() != "aarch64":
    raise SystemExit("Build container must use CPython 3.13 on Linux arm64.")
libc_name, libc_version = platform.libc_ver()
if libc_name != "glibc" or tuple(map(int, libc_version.split("."))) < (2, 34):
    raise SystemExit(f"Unexpected AL2023 glibc ABI: {libc_name} {libc_version}.")

dist_info_directories = sorted(package.glob("*.dist-info"))
if not dist_info_directories:
    raise SystemExit("No installed distribution metadata was found.")

notice_lines = ["Third-party package and native extension inventory", ""]
psycopg_binary_found = False
for dist_info in dist_info_directories:
    metadata_file = dist_info / "METADATA"
    if not metadata_file.is_file():
        raise SystemExit(f"Missing package metadata: {metadata_file.name}")
    metadata = BytesParser().parsebytes(metadata_file.read_bytes())
    license_files = sorted(
        path
        for path in dist_info.rglob("*")
        if path.is_file()
        and (
            "licenses" in path.relative_to(dist_info).parts
            or re.match(r"^(license|copying|notice)", path.name, re.IGNORECASE)
        )
    )
    if not license_files:
        raise SystemExit(f"No license or notice files preserved for {metadata.get("Name")}.")
    license_expression = metadata.get("License-Expression") or metadata.get("License") or "See included files"
    notice_lines.append(
        f"{metadata.get("Name")} {metadata.get("Version")}: {license_expression}"
    )
    notice_lines.extend(
        f"  {path.relative_to(package)}" for path in license_files
    )
    if metadata.get("Name", "").lower().replace("_", "-") == "psycopg-binary":
        psycopg_binary_found = True
        if "LGPL-3.0-only" not in license_expression:
            raise SystemExit(
                "Psycopg Binary license changed; stop and review the redistribution terms."
            )
        if not any(
            "GNU LESSER GENERAL PUBLIC LICENSE" in path.read_text(
                encoding="utf-8", errors="replace"
            )
            for path in license_files
        ):
            raise SystemExit("Psycopg Binary LGPL license text is missing.")

native_files = sorted(
    path
    for path in package.rglob("*")
    if path.is_file() and any(suffix in path.name for suffix in (".so", ".dylib", ".dll"))
)
if not native_files:
    raise SystemExit("No native extension files were installed.")
notice_lines.extend(["", "Native extension files:"])
notice_lines.extend(f"  {path.relative_to(package)}" for path in native_files)
if not psycopg_binary_found:
    raise SystemExit("The locked Psycopg Binary distribution is missing.")
native_notice_files = {
    "openssl/LICENSE.txt": "Apache License",
    "postgresql/COPYRIGHT": "PostgreSQL Database Management System",
    "openldap/LICENSE": "OpenLDAP Public License",
    "kerberos/NOTICE": "Copyright",
    "kerberos/mitK5license.rst": "MIT Kerberos License information",
    "kerberos/notice.rst": "Copyright",
    "cyrus-sasl/COPYING": "Carnegie Mellon University",
    "libxcrypt/COPYING.LIB": "GNU LESSER GENERAL PUBLIC LICENSE",
    "keyutils/COPYRIGHT": "License: LGPL-2+",
    "keyutils/LGPL-2.1.txt": "GNU LESSER GENERAL PUBLIC LICENSE",
    "e2fsprogs/COPYRIGHT": "Files: lib/et/*",
}
native_license_root = package / "THIRD_PARTY_LICENSES"
for relative_path, marker in native_notice_files.items():
    license_file = native_license_root / relative_path
    if not license_file.is_file() or marker not in license_file.read_text(
        encoding="utf-8", errors="replace"
    ):
        raise SystemExit(f"Missing or unexpected bundled-library notice: {relative_path}.")

if not any(
    path.name.startswith("_pydantic_core")
    and path.name.endswith(".cpython-313-aarch64-linux-gnu.so")
    for path in native_files
):
    raise SystemExit("The CPython 3.13 Pydantic Core extension is missing.")
if not any(
    path.name.startswith("pq.")
    and path.name.endswith(".cpython-313-aarch64-linux-gnu.so")
    for path in native_files
):
    raise SystemExit("The Psycopg Binary extension is missing.")
bundled_psycopg_libraries = [
    path for path in native_files if path.relative_to(package).parts[0] == "psycopg_binary.libs"
]
if not bundled_psycopg_libraries:
    raise SystemExit("Psycopg Binary's bundled shared-library directory is missing.")
notice_lines.extend(["", "Psycopg Binary bundled shared libraries:"])
notice_lines.extend(f"  {path.relative_to(package)}" for path in bundled_psycopg_libraries)
component_licenses = (
    ("libcom_err-*.so.2.1", "e2fsprogs/lib/et", "e2fsprogs/COPYRIGHT"),
    (
        "libcom_err-*.so.3.0",
        "MIT Kerberos",
        "kerberos/mitK5license.rst, NOTICE, and notice.rst",
    ),
    ("libcrypt-*.so.1.1.0", "libxcrypt LGPL-2.1-or-later", "libxcrypt/COPYING.LIB"),
    ("libcrypto-*.so.3", "OpenSSL Apache-2.0", "openssl/LICENSE.txt"),
    (
        "libgssapi_krb5-*.so.*",
        "MIT Kerberos",
        "kerberos/mitK5license.rst, NOTICE, and notice.rst",
    ),
    (
        "libk5crypto-*.so.*",
        "MIT Kerberos",
        "kerberos/mitK5license.rst, NOTICE, and notice.rst",
    ),
    ("libkeyutils-*.so.*", "keyutils LGPL-2-or-later", "keyutils/COPYRIGHT"),
    (
        "libkrb5-*.so.*",
        "MIT Kerberos",
        "kerberos/mitK5license.rst, NOTICE, and notice.rst",
    ),
    (
        "libkrb5support-*.so.*",
        "MIT Kerberos",
        "kerberos/mitK5license.rst, NOTICE, and notice.rst",
    ),
    ("liblber-*.so.*", "OpenLDAP Public License 2.8", "openldap/LICENSE"),
    ("libldap-*.so.*", "OpenLDAP Public License 2.8", "openldap/LICENSE"),
    ("libpq-*.so.*", "PostgreSQL License", "postgresql/COPYRIGHT"),
    ("libsasl2-*.so.*", "Cyrus SASL BSD-4-Clause-CMU", "cyrus-sasl/COPYING"),
    ("libssl-*.so.3", "OpenSSL Apache-2.0", "openssl/LICENSE.txt"),
)
mapped_native_libraries: set[Path] = set()
notice_lines.extend(["", "Bundled native-library license mapping:"])
for pattern, component_license, notice_path in component_licenses:
    matches = [
        path
        for path in bundled_psycopg_libraries
        if fnmatch(path.name, pattern)
    ]
    if not matches:
        raise SystemExit(f"Expected bundled native library pattern is missing: {pattern}.")
    for path in matches:
        mapped_native_libraries.add(path)
        notice_lines.append(
            f"  {path.relative_to(package)}: {component_license}; "
            f"see THIRD_PARTY_LICENSES/{notice_path}"
        )
if mapped_native_libraries != set(bundled_psycopg_libraries):
    unmapped = sorted(
        path.name for path in set(bundled_psycopg_libraries) - mapped_native_libraries
    )
    raise SystemExit("Unmapped Psycopg Binary libraries: " + ", ".join(unmapped))

notice_lines.extend(
    [
        "",
        "License and copyright texts for bundled native dependencies are included under "
        "THIRD_PARTY_LICENSES/. The wheel does not identify every dependency's exact source "
        "revision; revalidate the mapping and terms on lock refresh. This is not legal advice "
        "or approval for deployment or external redistribution.",
        "",
    ]
)
(package / "THIRD_PARTY_NOTICES.txt").write_text(
    "\n".join(notice_lines), encoding="utf-8"
)

import boto3
import aws_lambda_powertools
import psycopg
import pydantic
import pydantic_core
import tzdata

if psycopg.pq.__impl__ != "binary":
    raise SystemExit(f"Expected Psycopg Binary, found {psycopg.pq.__impl__}.")
print("Validated Python 3.13, AL2023 arm64 ABI, runtime imports, and license inventory.")
PYTHON_CHECK

python - <<PYTHON_CLEANUP
from pathlib import Path
import shutil

for cache_directory in Path("/out").rglob("__pycache__"):
    shutil.rmtree(cache_directory)
PYTHON_CLEANUP
CONTAINER_SCRIPT

find "$PACKAGE_DIR" -type f -print -quit | grep -q . \
    || fail "Container build completed without producing package files."

python3 - "$PACKAGE_DIR" "$TEMP_ZIP" "$MAX_ZIP_BYTES" "$MAX_UNZIPPED_BYTES" <<'PY'
from pathlib import Path
import stat
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

package = Path(sys.argv[1])
archive_path = Path(sys.argv[2])
max_zip_bytes = int(sys.argv[3])
max_unzipped_bytes = int(sys.argv[4])

files = sorted(path for path in package.rglob("*") if path.is_file())
if not files:
    raise SystemExit("Package directory is empty.")
if any(path.is_symlink() for path in package.rglob("*")):
    raise SystemExit("Package contains a symlink; refusing to create the artifact.")
if any(".venv" in path.parts or "venv" in path.parts for path in files):
    raise SystemExit("A virtual environment must never be included in the Lambda artifact.")

with ZipFile(archive_path, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
    for path in files:
        relative_path = path.relative_to(package).as_posix()
        info = ZipInfo(relative_path, date_time=(2025, 1, 1, 0, 0, 0))
        info.compress_type = ZIP_DEFLATED
        info.external_attr = (stat.S_IFREG | (path.stat().st_mode & 0o777)) << 16
        archive.writestr(info, path.read_bytes())

with ZipFile(archive_path) as archive:
    members = archive.infolist()
    unzipped_bytes = sum(member.file_size for member in members)
    names = {member.filename for member in members}
    if not any(name.startswith("psycopg_binary/pq.") and ".cpython-313-aarch64-linux-gnu.so" in name for name in names):
        raise SystemExit("The archive does not contain the Linux arm64 Psycopg Binary extension.")
    if not any(
        name.startswith("pydantic_core/_pydantic_core.")
        and name.endswith(".cpython-313-aarch64-linux-gnu.so")
        for name in names
    ):
        raise SystemExit("The archive does not contain the CPython 3.13 arm64 Pydantic extension.")
    if "THIRD_PARTY_NOTICES.txt" not in names or not any(
        name.startswith("THIRD_PARTY_LICENSES/") for name in names
    ):
        raise SystemExit("The archive is missing its third-party license inventory or texts.")

zip_bytes = archive_path.stat().st_size
if zip_bytes > max_zip_bytes:
    raise SystemExit(f"Compressed artifact is {zip_bytes} bytes; limit is {max_zip_bytes}.")
if unzipped_bytes > max_unzipped_bytes:
    raise SystemExit(
        f"Uncompressed artifact is {unzipped_bytes} bytes; limit is {max_unzipped_bytes}."
    )
print(
    f"Built {archive_path}: {zip_bytes} compressed bytes, "
    f"{unzipped_bytes} uncompressed bytes."
)
PY

chmod 0644 "$TEMP_ZIP"
mv -- "$TEMP_ZIP" "$OUTPUT_ZIP"
printf 'Lambda package ready: %s\n' "$OUTPUT_ZIP"
