#!/usr/bin/env bash
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { printf '验收需要 Python 3.10+\n' >&2; exit 2; }
exec python3 -B "$script_dir/verify_demo.py" "$@"
