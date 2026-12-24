#!/usr/bin/env bash
set -euo pipefail
umask 027

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
output_dir=$script_dir/../../evidence/metrics
jobs=(randread_4k randwrite_4k seqread_1m seqwrite_1m)
case ${1:-} in
    --dry-run)
        printf 'Plan: four 30 s fio jobs on a private 128 MiB file under /mnt/san.\n'
        printf 'JSON output directory: %s\n' "$output_dir"
        exit 0
        ;;
    --run) ;;
    *) printf 'Usage: %s --dry-run | --run\n' "$0" >&2; exit 2 ;;
esac
if (( $# != 1 )); then
    printf 'Unexpected arguments.\n' >&2
    exit 2
fi

map=/dev/mapper/san_lun0
mountpoint=/mnt/san
source=$(findmnt -nro SOURCE --mountpoint "$mountpoint")
filesystem=$(findmnt -nro FSTYPE --mountpoint "$mountpoint")
if [[ ! -b "$map" || "$filesystem" != ext4 || "$(realpath -e -- "$source")" != "$(realpath -e -- "$map")" ]]; then
    printf 'Expected the ext4 SAN multipath map mounted at %s.\n' "$mountpoint" >&2
    exit 1
fi
dm=$(basename -- "$(realpath -e -- "$map")")
read -r dm_uuid < "/sys/class/block/$dm/dm/uuid"
if [[ "$dm_uuid" != mpath-* ]]; then
    printf 'SAN alias does not resolve to a multipath device.\n' >&2
    exit 1
fi

fio_version=$(fio --version)
if [[ "$fio_version" != fio-* ]]; then
    printf 'Install the Flexible I/O Tester package.\n' >&2
    exit 1
fi
mkdir -p -- "$output_dir"
output_dir=$(realpath -e -- "$output_dir")
if [[ "$output_dir" == "$mountpoint" || "$output_dir" == "$mountpoint/"* ]]; then
    printf 'fio evidence must be stored outside the SAN mount.\n' >&2
    exit 1
fi

cd -- "$mountpoint"
workdir=$(mktemp -d .itns403-fio.XXXXXXXX)
cd -- "$workdir"
# Invoked by the EXIT trap.
# shellcheck disable=SC2317
cleanup() {
    rm -f -- workload.bin
    cd ..
    rmdir -- "$workdir"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

test "$(stat -c %d .)" = "$(stat -Lc %r "$map")"
timeout --kill-after=5s 55s dd if=/dev/zero of=workload.bin bs=1M count=128 conv=fdatasync status=none
run_id="$(date -u '+%Y%m%dT%H%M%SZ')_${workdir##*.}"
failed=0
for job in "${jobs[@]}"; do
    output="$output_dir/06_fio_${job}_${run_id}.json"
    code=0
    timeout --kill-after=5s 55s fio --section="$job" --output-format=json \
        --output="$output.part" "$script_dir/baseline.fio" || code=$?
    if python3 -m json.tool "$output.part" >/dev/null; then
        mv -- "$output.part" "$output"
        printf '%s (fio exit %s)\n' "$output" "$code"
    else
        printf 'Incomplete fio output preserved at %s.part\n' "$output" >&2
        failed=1
    fi
    if (( code != 0 )); then
        failed=1
    fi
done
exit "$failed"
