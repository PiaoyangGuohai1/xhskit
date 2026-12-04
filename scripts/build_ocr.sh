#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_BIN="${XHSKIT_OCR_BIN:-$HOME/.local/share/xhskit/bin/xhs-vision-ocr}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --out)
            OUT_BIN="$2"
            shift 2
            ;;
        -h|--help)
            echo "Usage: $(basename "$0") [--out <binary_path>]"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 2
            ;;
    esac
done

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "Error: Apple Vision OCR helper can only be built on macOS (Darwin)." >&2
    exit 1
fi

SWIFTC="$(command -v swiftc || echo "/usr/bin/swiftc")"
if [[ ! -x "$SWIFTC" ]]; then
    echo "Error: swiftc not found. Install Xcode Command Line Tools via: xcode-select --install" >&2
    exit 1
fi

ARCH="$(uname -m)"
SRC_FILE="$REPO_ROOT/macos/VisionOCR/main.swift"

# Prefer explicit XHSKIT_MACOS_SDK, then `xcrun --show-sdk-path`, with CLT 15.x / MacOSX.sdk fallbacks
# in case a newer default CLT SDK (e.g. 26.x) fails Swift Vision compilation.
CANDIDATE_SDKS=()
add_sdk_candidate() {
    local cand="$1"
    if [[ -n "$cand" && -d "$cand" ]]; then
        local resolved
        resolved="$(cd "$cand" && pwd -P)"
        local existing
        for existing in "${CANDIDATE_SDKS[@]+"${CANDIDATE_SDKS[@]}"}"; do
            if [[ "$(cd "$existing" && pwd -P)" == "$resolved" ]]; then
                return 0
            fi
        done
        CANDIDATE_SDKS+=("$cand")
    fi
}

add_sdk_candidate "${XHSKIT_MACOS_SDK:-}"
add_sdk_candidate "$(xcrun --show-sdk-path 2>/dev/null || true)"
add_sdk_candidate "/Library/Developer/CommandLineTools/SDKs/MacOSX15.5.sdk"
add_sdk_candidate "/Library/Developer/CommandLineTools/SDKs/MacOSX15.sdk"
add_sdk_candidate "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk"
add_sdk_candidate "/Library/Developer/CommandLineTools/SDKs/MacOSX14.sdk"

if [[ ${#CANDIDATE_SDKS[@]} -eq 0 ]]; then
    echo "Unable to locate any macOS SDK. Run: xcode-select --install" >&2
    exit 1
fi

mkdir -p "$(dirname "$OUT_BIN")"
TMP_BIN="$(mktemp "${OUT_BIN}.tmp.XXXXXX")"
ERR_LOG="$(mktemp "${TMPDIR:-/tmp}/xhskit-swiftc.XXXXXX")"
trap 'rm -f "$TMP_BIN" "$ERR_LOG"' EXIT

CHOSEN_SDK=""
for sdk in "${CANDIDATE_SDKS[@]}"; do
    if "$SWIFTC" \
        -sdk "$sdk" \
        -target "${ARCH}-apple-macosx13.0" \
        -swift-version 5 \
        -O \
        "$SRC_FILE" \
        -framework Foundation \
        -framework Vision \
        -framework CoreGraphics \
        -framework ImageIO \
        -o "$TMP_BIN" 2>"$ERR_LOG"; then
        CHOSEN_SDK="$sdk"
        break
    fi
done

if [[ -z "$CHOSEN_SDK" ]]; then
    echo "Failed to compile Apple Vision OCR helper across candidate SDKs:" >&2
    cat "$ERR_LOG" >&2 || true
    exit 1
fi

echo "==> SDK:  $CHOSEN_SDK"
echo "==> Arch: $ARCH"
echo "==> Out:  $OUT_BIN"

/usr/bin/xattr -cr "$TMP_BIN" 2>/dev/null || true
/usr/bin/codesign --force --sign - "$TMP_BIN" >/dev/null
chmod 755 "$TMP_BIN"
mv -f "$TMP_BIN" "$OUT_BIN"

echo "Built Apple Vision OCR helper: $OUT_BIN"
