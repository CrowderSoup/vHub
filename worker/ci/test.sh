#!/usr/bin/env bash
# Everything the build machine checks before a deploy: the units, then the whole Worker on this machine.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p /tmp/opencode
python3 -c 'import cryptography' 2>/dev/null || apt-get install -y -qq --no-install-recommends python3-cryptography >/dev/null
# The old Django app beside it, to compare with.
command -v uv >/dev/null || { curl -LsSf https://astral.sh/uv/0.12.24/install.sh | sh; export PATH="$HOME/.local/bin:$PATH"; }
(cd .. && uv sync --locked -q)
npm test
python3 dev/check_core.py
