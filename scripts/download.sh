#!/bin/bash
# Load the worker environment and stage the reviewed FITS inventory.
set -eo pipefail

if (( $# < 3 || $# > 4 )) || [[ $# == 4 && $4 != --execute ]]; then
    echo "Usage: $0 ENVIRONMENT MANIFEST DATASET_ROOT [--execute]" >&2
    exit 2
fi

workdir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
environment=$1
manifest=$2
dataset=$3
shift 3

source "$environment"
exec python -u "$workdir/download_files.py" "$manifest" --root "$dataset" "$@"
