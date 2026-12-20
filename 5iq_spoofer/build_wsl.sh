#!/usr/bin/env bash
set -euo pipefail

echo "=== 1. Installing build dependencies & Theos ==="
sudo apt-get update
sudo apt-get install -y build-essential git curl unzip clang lld xz-utils fakeroot perl

if [ ! -d "$HOME/theos" ]; then
  bash -c "$(curl -fsSL https://raw.githubusercontent.com/theos/theos/master/bin/install-theos)"
fi

export THEOS="${THEOS:-$HOME/theos}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== 2. Building 5iQSpoofer (.deb) ==="
make clean || true
make package FINALPACKAGE=1

echo "=== 3. Done! Output .deb files: ==="
ls -lh "$SCRIPT_DIR/packages/"*.deb
