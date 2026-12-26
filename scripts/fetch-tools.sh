#!/usr/bin/env bash
# Downloads the outside tools of Section 5.3 into vendor/. Nothing is unpacked or used before
# its SHA-256 (or its commit) matches the pin.
# Usage: scripts/fetch-tools.sh coredns|tla|tck|all
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p vendor

COREDNS_TGZ=coredns_1.15.0_linux_amd64.tgz
COREDNS_URL=https://github.com/coredns/coredns/releases/download/v1.15.0/$COREDNS_TGZ
COREDNS_SHA256=2495c5b8f3fab6d0a336c397f1227b75406d86e6ec7125744a29df9e936ab8cd
# The project puts a new jar into its release v1.8.0 after every change. The numbered versions of
# its editor extension stay as they are, and this one has the jar of December 24, 2026
TLA_VERSION=1.8.0
TLA_VSIX=tlaplus.vscode-ide-2026.12.242030.vsix
TLA_URL=https://open-vsx.org/api/tlaplus/vscode-ide/2026.12.242030/file/$TLA_VSIX
TLA_VSIX_SHA256=b77b8130cdca0ebf7f1927c6e8ea64ff3e72d262fe09f51fe85a7aebb0482232
TLA_SHA256=9b36e67cd0e1200c7c9cb7cb33ee3b23ace9df55d15e90a9a939f04a5a771ea1
TCK_URL=https://github.com/a2aproject/a2a-tck
TCK_COMMIT=5e6f37c2d38eb3d7684686243c34d365c83df49b
TCK_PYTHON=3.15.3
TCK_BEFORE=2026-12-26T00:00:00Z

matches() { # file sha256
  [ -f "$1" ] && echo "$2  $1" | sha256sum --check --status
}

download() { # url file sha256
  if matches "vendor/$2" "$3"; then
    echo "$2: already in vendor/, checksum matches"
    return
  fi
  curl -fsSL --retry 3 -o "vendor/$2.part" "$1"
  if ! matches "vendor/$2.part" "$3"; then
    echo "$2: SHA-256 is $(sha256sum <"vendor/$2.part" | cut -d' ' -f1), expected $3" >&2
    rm -f "vendor/$2.part"
    exit 1
  fi
  mv "vendor/$2.part" "vendor/$2"
  echo "$2: downloaded, checksum matches"
}

coredns() {
  download "$COREDNS_URL" "$COREDNS_TGZ" "$COREDNS_SHA256"
  if ! tar -xzOf "vendor/$COREDNS_TGZ" coredns | cmp -s - vendor/coredns; then
    tar -xzf "vendor/$COREDNS_TGZ" -C vendor coredns
    echo "coredns: unpacked"
  fi
}

tla() {
  if matches vendor/tla2tools.jar "$TLA_SHA256"; then
    echo "tla2tools.jar: already in vendor/, checksum matches"
    return
  fi
  download "$TLA_URL" "$TLA_VSIX" "$TLA_VSIX_SHA256"
  uv run --no-project python -Ic '
import sys, zipfile
sys.stdout.buffer.write(zipfile.ZipFile(sys.argv[1]).read("extension/tools/tla2tools.jar"))
' "vendor/$TLA_VSIX" >vendor/tla2tools.jar
  if ! matches vendor/tla2tools.jar "$TLA_SHA256"; then
    echo "tla2tools.jar: the one in $TLA_VSIX is not the one we expect" >&2
    exit 1
  fi
  rm "vendor/$TLA_VSIX"
  echo "tla2tools.jar: $TLA_VERSION unpacked, checksum matches"
}

tck() {
  if [ ! -d vendor/a2a-tck/.git ]; then
    git clone -q --no-checkout "$TCK_URL" vendor/a2a-tck
  fi
  if [ "$(git -C vendor/a2a-tck rev-parse HEAD)" = "$TCK_COMMIT" ] && [ -f vendor/a2a-tck/pyproject.toml ]; then
    echo "a2a-tck: already at $TCK_COMMIT"
  else
    git -C vendor/a2a-tck fetch -q origin "$TCK_COMMIT"
    git -C vendor/a2a-tck checkout -q --detach "$TCK_COMMIT"
    echo "a2a-tck: checked out $TCK_COMMIT"
  fi
  # Its uv.lock has a gRPC without a wheel for Python 3.15, so take the newest set before that moment
  uv venv -q --allow-existing --python "$TCK_PYTHON" vendor/tck-env
  uv pip install -q --python vendor/tck-env --only-binary :all: --exclude-newer "$TCK_BEFORE" \
    -r vendor/a2a-tck/pyproject.toml
  echo "tck-env: Python $TCK_PYTHON with what the kit needs"
}

case "${1:-}" in
  coredns | tla | tck) "$1" ;;
  all)
    coredns
    tla
    tck
    ;;
  *)
    echo "usage: $0 coredns|tla|tck|all" >&2
    exit 64
    ;;
esac
