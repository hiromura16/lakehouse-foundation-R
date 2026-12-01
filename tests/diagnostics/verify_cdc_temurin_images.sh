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
  id=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["config"])' \
    "$archive/$name.json")
  [[ "$id" =~ ^sha256:[0-9a-f]{64}$ ]] || die ARCHIVE_ID
  manifest=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["manifest"])' \
    "$archive/$name.json")
  [[ "$manifest" =~ ^sha256:[0-9a-f]{64}$ ]] || die ARCHIVE_MANIFEST
  "${docker_args[@]}" python3 scripts/cdc_infrastructure_images.py \
    inspect-local "$ref" --manifest "$manifest" || die ENGINE_MANIFEST
  actual=$("${docker_args[@]}" docker --context default image inspect \
    --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$ref")
  [[ "$actual" == "$id linux/amd64" ]] || die ENGINE_ID
  printf '%s\n' "$id" >> "$scratch/ids.txt"
  printf 'CDC_IMAGE_IDENTITY_%s=%s %s\n' "$name" "$manifest" "$id"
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
