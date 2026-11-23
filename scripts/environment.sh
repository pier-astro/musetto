# Source from the repository root: source scripts/environment.sh
# These settings apply to this shell and its child processes only.
export MUSETTO_SSD_ROOT="${MUSETTO_SSD_ROOT:-/Volumes/Pier-SSD}"
export OLLAMA_MODELS="$MUSETTO_SSD_ROOT/ai/models"
export UV_CACHE_DIR="$MUSETTO_SSD_ROOT/ai/cache/uv"
export MUSE_DATA_DIR="$MUSETTO_SSD_ROOT/data/muse"
