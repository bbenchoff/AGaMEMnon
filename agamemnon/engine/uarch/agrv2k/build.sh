#!/usr/bin/env bash
# build.sh — build nextpnr-generic with the AGaMEMnon `agrv2k` Viaduct uarch overlaid in.
#
# Target toolchain: native Linux GCC/Clang or MSYS2 / mingw-w64. Produces a
# host-native nextpnr-generic executable for the AGaMEMnon flow.
#
# Model (see ../README.md): nextpnr is a PINNED upstream checkout; our uarch is an OVERLAY.
# This script applies the small reviewed upstream patches required by the uarch, copies the
# uarch and its router capability fixture, and registers both with CMake. Re-running is idempotent.
#
# Prerequisites (install once in the MINGW64 shell):
#   pacman -S --needed mingw-w64-x86_64-cmake mingw-w64-x86_64-ninja mingw-w64-x86_64-gcc \
#                      mingw-w64-x86_64-boost mingw-w64-x86_64-eigen3 git
#
# Usage:
#   ./build.sh                 # clone nextpnr (if absent) into ../../../third_party/nextpnr, then build
#   NEXTPNR=/path ./build.sh   # use an existing nextpnr checkout at $NEXTPNR
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"          # .../agamemnon/engine/uarch/agrv2k
AGAM_ROOT="$(cd "$HERE/../../../.." && pwd)"                   # repo root (AGaMEMnon/)
NEXTPNR="${NEXTPNR:-$AGAM_ROOT/third_party/nextpnr}"
# PINNED to the known-good upstream commit the agrv2k uarch was built + silicon-validated against
# (YosysHQ/nextpnr @ 2026-06-19). Override with NEXTPNR_PIN=<commit> to try another; empty to float.
NEXTPNR_REMOTE="https://github.com/YosysHQ/nextpnr.git"
NEXTPNR_PIN="${NEXTPNR_PIN:-2b560ad0ccc6e7e93ad8bd6cb0f88f925bbb314b}"   # reproducible build; set empty to float

# nextpnr has no list-uarches switch.  Asking for a deliberately unsupported
# uarch returns the registered Viaduct choices with the expected status 125.
# Accept only that protocol: a successful invocation, another failure code, or
# output without the exact enumeration must not certify a partial binary.
verify_uarch_registration() {
    local binary="$1"
    local output status choices candidate options_re

    set +e
    output="$("$binary" --uarch '?' 2>&1)"
    status=$?
    set -e
    if [ "$status" -ne 125 ]; then
        printf '%s\n' "$output" >&2
        echo "!! expected nextpnr uarch enumeration sentinel to exit 125; got $status" >&2
        return 1
    fi
    options_re="available[[:space:]]options:[[:space:]]'([^']*)'"
    if [[ ! "$output" =~ $options_re ]]; then
        printf '%s\n' "$output" >&2
        echo "!! nextpnr did not return its Viaduct available-options enumeration" >&2
        return 1
    fi
    choices="${BASH_REMATCH[1]}"
    IFS=',' read -r -a candidates <<< "$choices"
    for candidate in "${candidates[@]}"; do
        if [[ "$candidate" =~ ^[[:space:]]*agrv2k[[:space:]]*$ ]]; then
            printf '%s\n' "$output"
            echo "-- verified agrv2k uarch registration"
            return 0
        fi
    done
    printf '%s\n' "$output" >&2
    echo "!! built nextpnr does not register the agrv2k Viaduct uarch" >&2
    return 1
}

# Test-only entrypoint for the fail-closed registration protocol. It avoids a
# clone/configure/build while exercising the exact installed-shell helper.
if [ "${1:-}" = "--verify-uarch-registration" ]; then
    [ "$#" -eq 2 ] || { echo "usage: $0 --verify-uarch-registration <nextpnr>" >&2; exit 2; }
    verify_uarch_registration "$2"
    exit $?
fi

echo "== agrv2k build =="
echo "   uarch source : $HERE"
echo "   nextpnr tree : $NEXTPNR${NEXTPNR_PIN:+ (pin: $NEXTPNR_PIN)}"

# preflight: toolchain must be on PATH. In MSYS2 use the shell matching your installed packages:
#   MINGW64 for mingw-w64-x86_64-*, UCRT64 for mingw-w64-ucrt-x86_64-*.
for t in cmake git; do
    command -v "$t" >/dev/null || { echo "!! '$t' not on PATH — wrong MSYS2 shell, or deps not installed"; exit 1; }
done
command -v g++ >/dev/null || command -v gcc >/dev/null || { echo "!! no C/C++ compiler on PATH"; exit 1; }

# 1. acquire nextpnr (plain clone for now; convert to a git submodule of AGaMEMnon when we commit)
if [ ! -e "$NEXTPNR/.git" ]; then
    echo "-- cloning nextpnr ..."
    mkdir -p "$(dirname "$NEXTPNR")"
    git clone "$NEXTPNR_REMOTE" "$NEXTPNR"
fi
if [ -n "$NEXTPNR_PIN" ]; then
    # Rebuilding an already pinned checkout is intentionally offline-safe.
    # A copied worktree may retain a host-local origin that is not meaningful
    # inside WSL; fetching it is unnecessary when HEAD is already exact.
    current="$(git -C "$NEXTPNR" rev-parse HEAD 2>/dev/null || true)"
    if [ "$current" != "$NEXTPNR_PIN" ]; then
        git -C "$NEXTPNR" fetch --quiet origin "$NEXTPNR_PIN"
        git -C "$NEXTPNR" checkout --detach "$NEXTPNR_PIN"
    fi
    actual="$(git -C "$NEXTPNR" rev-parse HEAD)"
    [ "$actual" = "$NEXTPNR_PIN" ] \
        || { echo "!! expected nextpnr $NEXTPNR_PIN, got $actual"; exit 1; }
fi
echo "-- nextpnr @ $(git -C "$NEXTPNR" rev-parse --short HEAD) ($(git -C "$NEXTPNR" rev-parse --abbrev-ref HEAD))"
git -C "$NEXTPNR" submodule update --init --recursive

# 2. Apply every reviewed upstream patch needed by the uarch and probe. Keeping these as files
# beside the uarch makes a fresh clone reproduce the exact nextpnr logic used for qualification.
apply_nextpnr_patch() {
    local patch="$1"
    local label="$2"
    if git -C "$NEXTPNR" apply --reverse --check "$patch" >/dev/null 2>&1; then
        echo "-- $label already applied"
    elif git -C "$NEXTPNR" apply --check "$patch"; then
        git -C "$NEXTPNR" apply "$patch"
        echo "-- applied $label"
    else
        echo "!! nextpnr tree does not match $label"
        exit 1
    fi
}

apply_nextpnr_patch "$HERE/nextpnr-viaduct-timing.patch" "Viaduct timing/constant-source hook patch"
apply_nextpnr_patch "$HERE/nextpnr-viaduct-clusters.patch" "Viaduct cluster placement hook patch"
apply_nextpnr_patch "$HERE/nextpnr-router2-reservations.patch" "router2 reservation patch"
apply_nextpnr_patch "$HERE/nextpnr-router2-constant-ripup.patch" "router2 constant rip-up patch"
apply_nextpnr_patch "$HERE/nextpnr-router2-empty-net-bounds.patch" "router2 empty-net bounds patch"
apply_nextpnr_patch "$HERE/nextpnr-json-direction-failclosed.patch" \
    "fail-closed JSON port-direction diagnostic patch"
apply_nextpnr_patch "$HERE/nextpnr-generic-bel-diagnostic.patch" \
    "missing generic device BEL diagnostic patch"

# 3. Overlay our uarch source and the fully synthetic router2 capability fixture.
DEST="$NEXTPNR/generic/viaduct/agrv2k"
mkdir -p "$DEST"
cp "$HERE/agrv2k.cc" "$DEST/agrv2k.cc"
echo "-- overlaid agrv2k.cc -> $DEST"

PROBE_DEST="$NEXTPNR/generic/viaduct/agamemnon_router2_probe"
mkdir -p "$PROBE_DEST"
cp "$HERE/router2_probe_uarch/constids.inc" "$PROBE_DEST/constids.inc"
cp "$HERE/router2_probe_uarch/router2_probe.cc" "$PROBE_DEST/router2_probe.cc"
echo "-- overlaid synthetic router2 probe uarch -> $PROBE_DEST"

# 4. Patch generic/CMakeLists.txt SOURCES list idempotently.
CML="$NEXTPNR/generic/CMakeLists.txt"
if grep -q "viaduct/agrv2k/agrv2k.cc" "$CML"; then
    echo "-- CMakeLists already patched"
else
    # insert our source line right after the example uarch source
    sed -i 's#\(\s*\)viaduct/example/example.cc#&\n\1viaduct/agrv2k/agrv2k.cc#' "$CML"
    grep -q "viaduct/agrv2k/agrv2k.cc" "$CML" \
        || { echo "!! failed to patch $CML (the 'viaduct/example/example.cc' line was not found)"; exit 1; }
    echo "-- patched $CML"
fi

if grep -q "viaduct/agamemnon_router2_probe/router2_probe.cc" "$CML"; then
    echo "-- CMakeLists already registers the router2 probe uarch"
else
    sed -i '/viaduct\/example\/example.cc/a\    viaduct/agamemnon_router2_probe/constids.inc\n    viaduct/agamemnon_router2_probe/router2_probe.cc' "$CML"
    grep -q "viaduct/agamemnon_router2_probe/router2_probe.cc" "$CML" \
        || { echo "!! failed to register the router2 probe uarch in $CML"; exit 1; }
    echo "-- registered router2 probe uarch in $CML"
fi

# 5. configure + build (generic arch; Python/GUI off to minimise deps)
BUILD="$NEXTPNR/build"
JOBS="${JOBS:-$(nproc 2>/dev/null || echo 4)}"
GEN=(); command -v ninja >/dev/null 2>&1 && GEN=(-G Ninja)
# USE_IPO=OFF disables nextpnr's LTO. Its top-level CMakeLists gates -flto behind USE_IPO, and LTO is
# broken on this mingw/GCC 16 toolchain (cc1plus "out of memory" on heavy TUs despite free RAM + a
# bbasm link error: symbols in discarded sections). Non-LTO -O3 builds fine.
cmake -S "$NEXTPNR" -B "$BUILD" "${GEN[@]}" \
    -DARCH=generic -DCMAKE_BUILD_TYPE=Release -DBUILD_PYTHON=OFF -DBUILD_GUI=OFF \
    -DUSE_IPO=OFF
echo "-- building with -j $JOBS (LTO off; throttle with JOBS=N ./build.sh)"
cmake --build "$BUILD" -j "$JOBS"

BIN="$BUILD/nextpnr-generic.exe"; [ -f "$BIN" ] || BIN="$BUILD/nextpnr-generic"
echo
echo "== done =="
echo "   binary: $BIN"
verify_uarch_registration "$BIN"
echo "   graph-load smoke test:"
echo "     \"$BIN\" --uarch agrv2k -o chipdb=<dir with dev_*.csv> --json <design>.json --write <routed>.json"
