#!/usr/bin/env bash
# Sync books from Google Drive into the SPOOK Reader inbox.
# Some books on Drive have NO extension, so filtering by "*.pdf" missed them.
# Strategy: copy everything from the folders into a staging area, sniff the
# real type (PDF/EPUB by magic bytes) and only import real books into the inbox
# with the correct extension. Everything else is discarded from staging.
set -euo pipefail

LOCK="/tmp/spook_books_sync.lock"
exec 9>"$LOCK"
flock -n 9 || exit 0

INBOX="/home/umbrel/spook-relay/data/reader/inbox"
STAGE="/home/umbrel/spook-books-stage"
REMOTE="gdrive_taylor"
mkdir -p "$INBOX" "$STAGE"

# label:Google Drive folder
FOLDERS=(
  "brain:🧠"
  "dev:👨‍💻"
  "misc:☠️"
  "studies:🎓"
)

importar() {
  # $1 = staged file, $2 = destination dir
  local src="$1" dest="$2"
  local ext
  ext="$(python3 - "$src" <<'PY'
import sys, zipfile
p = sys.argv[1]
with open(p, "rb") as f:
    head = f.read(8)
if head.startswith(b"%PDF"):
    print("pdf")
elif head.startswith(b"PK"):
    try:
        with zipfile.ZipFile(p) as z:
            if b"epub" in z.read("mimetype"):
                print("epub")
    except Exception:
        pass
PY
)"
  if [ -z "$ext" ]; then
    rm -f "$src"
    return 0
  fi
  local base alvo
  base="$(basename "$src")"
  case "$base" in
    *.pdf|*.PDF|*.epub|*.EPUB) base="${base%.*}" ;;
  esac
  alvo="$dest/$base.$ext"
  if [ -e "$alvo" ]; then
    if [ "$(stat -c %s "$alvo")" = "$(stat -c %s "$src")" ]; then
      rm -f "$src"   # mesmo livro ja importado
      return 0
    fi
    n=1
    while [ -e "$alvo" ]; do
      alvo="$dest/$base-$n.$ext"
      n=$((n + 1))
    done
  fi
  mv "$src" "$alvo"
  echo "[books] imported: $(basename "$alvo")"
}

for entry in "${FOLDERS[@]}"; do
  label="${entry%%:*}"
  folder="${entry#*:}"
  dest="$INBOX/$label"
  stage="$STAGE/$label"
  mkdir -p "$dest" "$stage"
  echo "[books] syncing $folder -> $stage"
  rclone copy "$REMOTE:$folder" "$stage" \
    --transfers 2 --checkers 4 \
    --tpslimit 4 --tpslimit-burst 8 \
    --contimeout 30s --timeout 10m \
    --retries 5 --low-level-retries 10 --retries-sleep 20s \
    --stats 30s --stats-one-line \
    --log-level INFO || echo "[books] sync failed for $folder (continuing)"
  while IFS= read -r -d '' arq; do
    importar "$arq" "$dest"
  done < <(find "$stage" -type f -print0)
  rmdir -p --ignore-fail-on-non-empty "$stage" 2>/dev/null || true
done

count=$(find "$INBOX" -type f \( -iname '*.pdf' -o -iname '*.epub' \) | wc -l)
echo "[books] done: $count books, $(du -sh "$INBOX" | cut -f1)"
