#!/bin/sh
set -eu

repo=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
sdk=/work/.tmp/agamemnon-sdk-linux-x64/tools

exec docker run --rm --network none --platform linux/amd64 \
  --user "$(id -u):$(id -g)" --volume "$repo:/work" --workdir /work \
  --env HOME=/tmp \
  --env AGAMEMNON_OSS="$sdk/oss-cad-suite" \
  --env AGAMEMNON_UARCH_NEXTPNR="$sdk/nextpnr/nextpnr-generic" \
  agamemnon-q32-oss:ubuntu26.04 "$@"
