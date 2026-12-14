#!/usr/bin/env bash
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { printf 'Verification requires Python 3.10 or later\n' >&2; exit 2; }
exec python3 -B "$script_dir/verify_demo.py" "$@"
