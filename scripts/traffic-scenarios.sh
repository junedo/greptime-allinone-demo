#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --help ]]; then
  printf '%s\n' 'Usage: traffic-scenarios.sh [gateway URL] [scenario] [count]' \
    'Defaults: http://127.0.0.1:18080 normal 1. Specify random_failure or burst explicitly to run them.' \
    'Prints response headers (including X-Trace-Id), HTTP status, and JSON body, even for controlled failures.'
  exit 0
fi
(( $# <= 3 )) || { printf 'Too many arguments\n' >&2; exit 2; }
base_url="${1:-${GATEWAY_URL:-http://127.0.0.1:18080}}"
scenario="${2:-normal}"
count="${3:-1}"
[[ $count =~ ^[1-9][0-9]{0,3}$ ]] || { printf 'Count must be between 1 and 9999\n' >&2; exit 2; }

trigger_once() {
  curl -sS -i --max-time 30 --get --data-urlencode "scenario=$1" \
    --data-urlencode 'productId=demo-product' --data-urlencode 'quantity=2' \
    --write-out '\nHTTP %{http_code}\n' -- "${base_url%/}/api/checkout/scenario"
}

case "$scenario" in
  normal|slow_inventory|slow_payment|inventory_fail|payment_fail|payment_retry|random_failure)
    for ((i = 0; i < count; i++)); do trigger_once "$scenario"; done
    ;;
  burst)
    # Bounded, explicit concurrent normal traffic. Buffer each response to avoid interleaved headers.
    for ((i = 0; i < count;)); do
      files=() pids=()
      dir=$(mktemp -d)
      trap 'rm -f -- "$dir"/*; rmdir -- "$dir"' EXIT
      for ((j = 0; j < 8 && i < count; j++, i++)); do
        files+=("$dir/$j")
        (trigger_once normal > "$dir/$j") &
        pids+=("$!")
      done
      rc=0
      for pid in "${pids[@]}"; do wait "$pid" || rc=1; done
      cat -- "${files[@]}"
      rm -f -- "${files[@]}"
      rmdir -- "$dir"
      trap - EXIT
      (( rc == 0 )) || exit 1
    done
    ;;
  *) printf 'Unsupported scenario: %s\n' "$scenario" >&2; exit 2 ;;
esac
