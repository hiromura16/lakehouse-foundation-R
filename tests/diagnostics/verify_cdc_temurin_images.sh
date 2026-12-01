#!/usr/bin/env bash
# Private review draft for an exact, same-repo, ephemeral hosted checkout.
set -Eeuo pipefail
umask 077
die() { printf 'CDC_IMAGE_DIAGNOSTIC_FAILED=%s\n' "$1" >&2; exit 1; }
repo='hiromura16/lakehouse-foundation-r'
expected_source='9259e5b3276c33821adba7ac74912ea0ee3f0305'
expected_tree='2784788363ff4f74a2f7465d9693e0cc2da32557'
actual_repo=${GITHUB_REPOSITORY:-}
rpm_sha='def0bb0ea5dac1de9987272f968707704a47aa8a8931ce6052932a31de8be457'
if [[ "${GITHUB_ACTIONS:-}" != true ||
      "${RUNNER_ENVIRONMENT:-}" != github-hosted ||
      "${RUNNER_OS:-}/${RUNNER_ARCH:-}" != Linux/X64 ||
      "${actual_repo,,}" != "$repo" ||
      "${GITHUB_EVENT_NAME:-}" != pull_request ||
      "${GITHUB_BASE_REF:-}" != main ||
      "$(uname -m)" != x86_64 ]]; then
  die RUNNER_SCOPE
fi
[[ $# == 1 ]] || die ARGUMENTS
[[ "$(git rev-parse HEAD)" == "$expected_source" &&
   "$(git rev-parse 'HEAD^{tree}')" == "$expected_tree" &&
   -z "$(git status --porcelain --untracked-files=all)" ]] || die SOURCE_DRIFT
[[ -f "$1" && ! -L "$1" ]] || die RPM_SUPPLEMENT
supplement=$(realpath -- "$1")
printf '%s  %s\n' "$rpm_sha" "$supplement" |
  sha256sum -c --status || die RPM_SUPPLEMENT_HASH
python3 -I - "$GITHUB_EVENT_PATH" <<'PY2' 2>/dev/null || die EVENT_SCOPE
import json
import sys
from pathlib import Path

event = json.loads(Path(sys.argv[1]).read_bytes())
pr = event["pull_request"]
for endpoint in ("base", "head"):
    assert pr[endpoint]["repo"]["full_name"].lower() == (
        "hiromura16/lakehouse-foundation-r"
    )
assert pr["base"]["ref"] == "main"
assert pr["draft"] is True
assert pr["head"]["ref"] == "test/cdc-temurin-exact-image-diagnostic"
PY2
scratch=$(mktemp -d "${RUNNER_TEMP:?}/cdc-temurin-diag.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
if ! df -Pk "$scratch" |
  awk 'NR == 2 && $4 >= 12582912 { ok=1 } END { exit !ok }'; then
  die RUNNER_DISK_CAPACITY
fi
mkdir -m 700 "$scratch/config" "$scratch/home"
docker_args=(env -i "PATH=$PATH" "HOME=$scratch/home"
  "DOCKER_CONFIG=$scratch/config" "DOCKER_HOST=unix:///var/run/docker.sock")
build_args=(env -i "PATH=$PATH" "HOME=$scratch/home"
  "DOCKER_CONFIG=$scratch/config" "GITHUB_ACTIONS=true"
  "RUNNER_TEMP=$scratch" "GITHUB_ENV=$scratch/build.env"
  "RUNNER_ENVIRONMENT=github-hosted" "RUNNER_OS=Linux"
  "GITHUB_REPOSITORY=$repo")
"${build_args[@]}" bash tests/integration/sqlserver/cdc_infrastructure_images.sh ||
  die OWNED_BUILD
archive=$(sed -n 's/^CDC_INFRA_ARCHIVES_DIR=//p' "$scratch/build.env")
[[ "$(dirname "$archive")" == "$scratch" && -d "$archive" ]] ||
  die ARCHIVE_SCOPE
for name in kafka connect; do
  ref=$(python3 scripts/cdc_infrastructure_images.py local-tag "$name" archive)
  mapfile -t evidence < <(python3 -I - "$archive/$name.json" <<'PY2'
import json
import sys
from pathlib import Path

receipt = json.loads(Path(sys.argv[1]).read_bytes())
for key in ("archive_sha256", "manifest", "config"):
    print(receipt[key])
PY2
  )
  [[ ${#evidence[@]} == 3 ]] || die ARCHIVE_RECEIPT
  archive_sha=${evidence[0]}
  manifest=${evidence[1]}
  config=${evidence[2]}
  for digest in "$archive_sha" "$manifest" "$config"; do
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || die ARCHIVE_RECEIPT
  done
  # Recheck the complete archive: identity, index, exact manifest->config
  # descriptor, config platform, and every referenced layer and diff ID.
  python3 scripts/cdc_infrastructure_images.py archive "$archive/$name.tar" \
    --sha256 "${archive_sha#sha256:}" --manifest "$manifest" \
    --config "$config" >/dev/null || die ARCHIVE_LINKAGE
  "${docker_args[@]}" python3 scripts/cdc_infrastructure_images.py \
    inspect-local "$ref" --manifest "$manifest" || die ENGINE_TAG_MANIFEST
  observed=$("${docker_args[@]}" docker --context default image inspect \
    --format '{{json .Id}} {{json .Os}} {{json .Architecture}} {{json .Descriptor}}' \
    "$ref" 2>/dev/null) || die ENGINE_TARGET_INSPECT
  identity=$(python3 -I - "$archive/$name.tar" "$manifest" "$config" \
    3<<<"$observed" <<'PY2'
import hashlib
import json
import os
import re
import sys
import tarfile
from pathlib import Path


def identify(observed, manifest, config, index):
    """Require an immutable known target with strict Docker platform fields."""
    decoder = json.JSONDecoder()
    values = []
    for _ in range(4):
        data, end = decoder.raw_decode(observed.lstrip())
        values.append(data)
        observed = observed.lstrip()[end:]
    if observed.strip():
        raise ValueError("ENGINE_TARGET_FORMAT")
    ident, os_name, arch, desc = values
    if (
        not isinstance(ident, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", ident)
        or (os_name, arch) != ("linux", "amd64")
    ):
        raise ValueError("ENGINE_TARGET_PLATFORM")
    if ident == config and desc is None:
        return ident, "config"
    media = {
        manifest: ("application/vnd.oci.image.manifest.v1+json", "manifest"),
        index: ("application/vnd.oci.image.index.v1+json", "index"),
    }.get(ident)
    if (
        media is None
        or not isinstance(desc, dict)
        or (desc.get("digest"), desc.get("mediaType")) != (ident, media[0])
    ):
        raise ValueError("ENGINE_TARGET_NOT_ARCHIVE")
    plat = desc.get("platform")
    if plat is not None and (
        not isinstance(plat, dict)
        or (plat.get("os"), plat.get("architecture")) != ("linux", "amd64")
    ):
        raise ValueError("ENGINE_DESCRIPTOR_PLATFORM")
    return ident, media[1]


try:
    path, manifest, config = sys.argv[1:]
    # The full archive validator above already requires one exact manifest.
    # Hash the raw outer index; never accept an unrelated Store index.
    with tarfile.open(Path(path), mode="r:") as archive:
        names = [m for m in archive if m.name in ("index.json", "./index.json")]
        if len(names) != 1 or not 0 < names[0].size <= 4 * 1024 * 1024:
            raise ValueError("ARCHIVE_INDEX_UNVERIFIED")
        with archive.extractfile(names[0]) as stream:
            index = "sha256:" + hashlib.sha256(stream.read()).hexdigest()
    with os.fdopen(3, encoding="utf-8") as stream:
        observed = stream.read(16385)
    if len(observed) > 16384:
        raise ValueError("ENGINE_TARGET_FORMAT")
    print(*identify(observed, manifest, config, index))
except (OSError, ValueError, TypeError, tarfile.TarError):
    sys.exit(1)
PY2
  ) || die ENGINE_TARGET_NOT_ARCHIVE
  read -r id mode <<<"$identity"
  # The scanner opens this exact ID, not the alias. Independently verify
  # the scanner's lookup selects the same Linux/amd64 manifest beforehand.
  "${docker_args[@]}" python3 scripts/cdc_infrastructure_images.py \
    inspect-local "$id" --manifest "$manifest" || die ENGINE_ID_MANIFEST
  printf '%s\n' "$id" >> "$scratch/ids.txt"
  printf 'CDC_IMAGE_IDENTITY_%s=%s %s %s %s\n' \
    "$name" "$mode" "$manifest" "$config" "$id"
done
tool="$scratch/trivy.tgz"
url="https://github.com/aquasecurity/trivy/releases/download"
curl --fail --location --retry 3 --silent --output "$tool" \
  "$url/v0.76.2/trivy_0.76.2_Linux-64bit.tar.gz" || die TRIVY_DOWNLOAD
printf '%s  %s\n' \
  bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf "$tool" |
  sha256sum -c --status || die TRIVY_RELEASE_HASH
tar -xzf "$tool" -C "$scratch" trivy || die TRIVY_RELEASE_EXTRACT
scan=0
"${docker_args[@]}" python3 scripts/image-security-scan.py \
  --manifest "$scratch/ids.txt" --expected-count 2 \
  --output "$scratch/scan" --trivy "$scratch/trivy" || scan=$?
critical=0
python3 - "$scratch" "$expected_source" <<'PY2' 2>/dev/null || critical=$?
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
ids = (root / "ids.txt").read_text().splitlines()
scan = json.loads((root / "scan/summary.json").read_text())
records = scan["results"]
if [x.get("image_id") for x in records] != ids or any(
    "error" in row for row in records
):
    sys.exit(2)
summary = dict(id_by_slot={}, source=sys.argv[2], per_slot={})
critical, missing_jar = 0, 0
for i, (kind, row) in enumerate(
    zip(("kafka", "connect"), records, strict=True), start=1
):
    slot = f"cdc/{kind}"
    summary["id_by_slot"][slot] = row["image_id"]
    summary["per_slot"][slot] = {"os": row["os"]}
    coverage = "evaluated" if row["os_scanned"] else "not_evaluated"
    print(f"CDC_{kind.upper()}_OS_COVERAGE={coverage}")
    filename = f"image-{i:02d}.json"
    if row["file"] != filename:
        sys.exit(2)
    report = json.loads((root / "scan" / filename).read_text())
    if report["Metadata"]["ImageID"] != row["image_id"]:
        sys.exit(2)
    jar_packages = sum(
        len(item.get("Packages") or [])
        for item in report["Results"]
        if item["Class"] == "lang-pkgs" and item["Type"] == "jar"
    )
    jar_coverage = "evaluated" if jar_packages else "not_evaluated"
    print(f"CDC_{kind.upper()}_JAR_COVERAGE={jar_coverage}")
    print(f"CDC_{kind.upper()}_JAR_PACKAGES={jar_packages}")
    missing_jar += not jar_packages
    print(
        f"CDC_{kind.upper()}_COUNTS=" + json.dumps(row["counts"], sort_keys=True)
    )
    critical += sum(
        sum(group["CRITICAL"].values()) for group in row["counts"].values()
    )
for db in ("VulnerabilityDB", "JavaDB"):
    print(f"CDC_TRIVY_{db}_UPDATED=" + scan["trivy"][db]["UpdatedAt"])
(root / "fedora-input.json").write_text(json.dumps(summary))
print(f"CDC_TRIVY_CRITICAL_TOTAL={critical}")
print(f"CDC_TRIVY_JAR_COVERAGE_MISSING={missing_jar}")
sys.exit(bool(critical or missing_jar))
PY2
rpm=0
if [[ -s "$scratch/fedora-input.json" && "$scan" -lt 2 ]]; then
  env -i "PATH=$PATH" "HOME=$scratch/home" "GITHUB_ACTIONS=true" \
    "RUNNER_ENVIRONMENT=github-hosted" "RUNNER_OS=Linux" "RUNNER_ARCH=X64" \
    "GITHUB_EVENT_NAME=pull_request" "GITHUB_BASE_REF=main" \
    "GITHUB_REPOSITORY=$repo" python3 -I "$supplement" \
    --source "$PWD" --summary "$scratch/fedora-input.json" ||
    rpm=$?
else
  die TRIVY_RESULT_INVALID
fi
printf 'CDC_TRIVY_GATE=%s\nCDC_FEDORA_SUPPLEMENT=%s\n' "$scan" "$rpm"
# An unsupported OS must remain visible even if its vendor comparison succeeds.
(( scan == 0 && critical == 0 && rpm == 0 ))
