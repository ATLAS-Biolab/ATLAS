#!/bin/sh
# Fetch and verify the pinned EPAM Ketcher standalone static bundle for same-origin iframe hosting.
# Usage:
#   sh scripts/fetch-ketcher.sh [output_dir]
# Environment overrides:
#   KETCHER_VERSION    Pinned Ketcher version (default: 3.21.0)
#   KETCHER_SHA256     Expected SHA-256 digest of the zip archive (empty to skip verification)
#   KETCHER_DIST_URL   Custom mirror URL for ketcher-standalone-<version>.zip
#   KETCHER_LOCAL_ZIP  Use an already-downloaded local zip archive (offline builds)
#   FORCE_FETCH=1      Re-extract even if .version matches

set -eu

KETCHER_VERSION="${KETCHER_VERSION:-3.21.0}"
KETCHER_SHA256="${KETCHER_SHA256:-215f5ac6cd280342df3ba3a4f8347e9b72c40ec5cc1e1e9fc2751de5b3e5c73c}"
KETCHER_DIST_URL="${KETCHER_DIST_URL:-https://github.com/epam/ketcher/releases/download/v${KETCHER_VERSION}/ketcher-standalone-${KETCHER_VERSION}.zip}"
KETCHER_LOCAL_ZIP="${KETCHER_LOCAL_ZIP:-}"
FORCE_FETCH="${FORCE_FETCH:-0}"
OUT_DIR="${1:-web/public/vendor/ketcher}"

if [ "$FORCE_FETCH" != "1" ] && [ -f "$OUT_DIR/index.html" ] && [ -f "$OUT_DIR/.version" ]; then
  CURRENT="$(cat "$OUT_DIR/.version")"
  if [ "$CURRENT" = "$KETCHER_VERSION" ]; then
    echo "Ketcher standalone v${KETCHER_VERSION} already present at ${OUT_DIR}"
    exit 0
  fi
fi

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/atlas-ketcher.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT INT TERM

ZIP_PATH="$TMP_DIR/ketcher-standalone.zip"
if [ -n "$KETCHER_LOCAL_ZIP" ] && [ -f "$KETCHER_LOCAL_ZIP" ]; then
  echo "Using local Ketcher archive: $KETCHER_LOCAL_ZIP"
  cp "$KETCHER_LOCAL_ZIP" "$ZIP_PATH"
elif command -v curl >/dev/null 2>&1; then
  echo "Downloading Ketcher standalone v${KETCHER_VERSION} from ${KETCHER_DIST_URL}"
  curl -fsSL --retry 3 --retry-delay 2 -o "$ZIP_PATH" "$KETCHER_DIST_URL"
elif command -v wget >/dev/null 2>&1; then
  echo "Downloading Ketcher standalone v${KETCHER_VERSION} from ${KETCHER_DIST_URL}"
  wget -qO "$ZIP_PATH" "$KETCHER_DIST_URL"
else
  echo "Error: neither curl nor wget is available to fetch Ketcher" >&2
  exit 1
fi

if [ -n "$KETCHER_SHA256" ]; then
  if command -v sha256sum >/dev/null 2>&1; then
    ACTUAL="$(sha256sum "$ZIP_PATH" | awk '{print $1}')"
  elif command -v shasum >/dev/null 2>&1; then
    ACTUAL="$(shasum -a 256 "$ZIP_PATH" | awk '{print $1}')"
  else
    echo "Error: neither sha256sum nor shasum is available to verify archive" >&2
    exit 1
  fi
  if [ "$ACTUAL" != "$KETCHER_SHA256" ]; then
    echo "Error: Ketcher archive SHA-256 mismatch!" >&2
    echo "  expected: $KETCHER_SHA256" >&2
    echo "  actual:   $ACTUAL" >&2
    exit 1
  fi
fi

STAGE_DIR="$TMP_DIR/extracted"
mkdir -p "$STAGE_DIR"
if command -v unzip >/dev/null 2>&1; then
  unzip -q "$ZIP_PATH" -d "$STAGE_DIR"
elif command -v python3 >/dev/null 2>&1; then
  python3 -m zipfile -e "$ZIP_PATH" "$STAGE_DIR"
else
  echo "Error: neither unzip nor python3 is available to extract Ketcher" >&2
  exit 1
fi

# Some releases nest assets under standalone/
SRC_DIR="$STAGE_DIR"
if [ ! -f "$SRC_DIR/index.html" ] && [ -f "$STAGE_DIR/standalone/index.html" ]; then
  SRC_DIR="$STAGE_DIR/standalone"
fi

if [ ! -f "$SRC_DIR/index.html" ]; then
  echo "Error: index.html not found inside Ketcher standalone archive" >&2
  exit 1
fi

# Verify relative asset paths so hosting under /vendor/ketcher/ never 404s.
if grep -qE '(src|href)="/static/' "$SRC_DIR/index.html"; then
  echo "Error: index.html contains root-absolute /static/ paths" >&2
  exit 1
fi

# Prune unused multi-window demo bundles (~24 MB) while keeping main app and chunks intact.
rm -f \
  "$SRC_DIR/duo.html" \
  "$SRC_DIR/popup.html" \
  "$SRC_DIR/closable.html" \
  "$SRC_DIR/iframe.html" \
  "$SRC_DIR/serve.json" \
  "$SRC_DIR"/static/js/duo.* \
  "$SRC_DIR"/static/js/popup.* \
  "$SRC_DIR"/static/js/closable.* \
  "$SRC_DIR"/static/css/duo.* \
  "$SRC_DIR"/static/css/popup.* \
  "$SRC_DIR"/static/css/closable.*

printf '%s\n' "$KETCHER_VERSION" > "$SRC_DIR/.version"

PARENT_DIR="$(dirname "$OUT_DIR")"
mkdir -p "$PARENT_DIR"
rm -rf "$OUT_DIR"
mv "$SRC_DIR" "$OUT_DIR"

echo "Installed Ketcher standalone v${KETCHER_VERSION} -> ${OUT_DIR}"
