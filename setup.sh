#!/usr/bin/env bash
# Download native Perfetto trace_processor_shell (v60.0) for SQL trace analysis.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARCH="$(uname -m)"
OS="$(uname -s | tr '[:upper:]' '[:lower:]')"
VER="${PERFETTO_VERSION:-v60.0}"

case "${OS}-${ARCH}" in
  linux-aarch64|linux-arm64) ASSET="linux-arm64.zip" ;;
  linux-x86_64|linux-amd64)  ASSET="linux-amd64.zip" ;;
  darwin-arm64)              ASSET="mac-arm64.zip" ;;
  darwin-x86_64)             ASSET="mac-amd64.zip" ;;
  *)
    echo "Unsupported platform: ${OS}-${ARCH}" >&2
    exit 1
    ;;
esac

mkdir -p "${ROOT}/bin"
URL="https://github.com/google/perfetto/releases/download/${VER}/${ASSET}"
echo "Installing trace_processor_shell (${VER}, ${ASSET})..."

python3 - "${URL}" "${ROOT}/bin/trace_processor_shell" <<'PY'
import io, os, stat, sys, urllib.request, zipfile

url, out_path = sys.argv[1], sys.argv[2]
data = urllib.request.urlopen(url, timeout=120).read()
with zipfile.ZipFile(io.BytesIO(data)) as zf:
    matches = [n for n in zf.namelist() if n.endswith("trace_processor_shell")]
    if not matches:
        raise SystemExit("trace_processor_shell not found in archive")
    with zf.open(matches[0]) as src, open(out_path, "wb") as dst:
        dst.write(src.read())
os.chmod(out_path, os.stat(out_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
PY

"${ROOT}/bin/trace_processor_shell" --version
echo "Setup complete."
