#!/bin/bash
# Sets Sam up on this Mac (Apple chip, M1 or newer), with a chat model that runs here. No password needed.
# Paste into Terminal:
#   curl -fsSL https://raw.githubusercontent.com/01shane89-jpg/axiom-ai-engine/main/team/install-mac.sh | bash
# Run it again to update. Chats and settings stay. To remove Sam, see team/README.md.
set -euo pipefail

stop() { printf '\nSam is not ready yet. %s\n' "$1" >&2; exit 1; }
step() { printf '\n%s\n' "$1"; }

main() {
  local ref="${AXIOM_SAM_REF:-main}"  # another version, for tests
  local root="$HOME/Library/Application Support/Sam"
  local uv="$root/uv/uv" python="$root/app/bin/python"
  local bundle="$HOME/Applications/Sam.app"

  [ "$(uname -s)" = Darwin ] || stop "This is the Mac setup."
  [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ] || stop "It needs a Mac with an Apple chip (M1 or newer). This one has an Intel chip."
  ! pgrep -f "$root/app/bin/python" >/dev/null || stop "Sam is open. Close Sam and paste the line again."
  mkdir -p "$root"

  step "Step 1 of 3: Python and the app"
  # Everything stays in Sam's own folder. Nothing is added to PATH.
  export UV_INSTALL_DIR="$root/uv" UV_NO_MODIFY_PATH=1 UV_CACHE_DIR="$root/cache" UV_PYTHON_INSTALL_DIR="$root/python"
  if [ ! -x "$uv" ]; then
    curl -LsSf https://astral.sh/uv/0.11.32/install.sh | sh || stop "Installing uv did not work."
  fi
  if [ ! -x "$python" ]; then
    "$uv" venv --quiet --managed-python --python cpython-3.12-macos-aarch64 "$root/app" || stop "Installing Python did not work."
  fi
  "$uv" pip install --quiet --python "$python" --refresh-package axiom-ai-engine --reinstall-package axiom-ai-engine \
    "axiom-ai-engine[window,voice,documents] @ https://github.com/01shane89-jpg/axiom-ai-engine/archive/$ref.zip" || stop "Installing the app did not work."

  step "Step 2 of 3: the chat model, the voice and a test"
  "$python" -m axiom_ai_engine.team_setup --parts "$root/parts" || stop "Read the message above, then paste the line again."

  step "Step 3 of 3: the Sam app"
  # A small app made on this Mac, so macOS doesn't treat it as a download.
  rm -rf "$bundle"
  mkdir -p "$bundle/Contents/MacOS" "$bundle/Contents/Resources"
  local logo
  logo="$("$python" -c 'import axiom_ai_engine.app as a; print(a.OWN_ICON.with_name("logo.png"))')"
  sips -s format icns "$logo" --out "$bundle/Contents/Resources/Sam.icns" >/dev/null 2>&1 || true
  cat > "$bundle/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Sam</string>
<key>CFBundleIdentifier</key><string>com.axiom-intelligence-systems.sam</string>
<key>CFBundleExecutable</key><string>Sam</string>
<key>CFBundleIconFile</key><string>Sam</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>1</string>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
  cat > "$bundle/Contents/MacOS/Sam" <<'RUN'
#!/bin/bash
cd "$HOME/Library/Application Support/Sam" || exit 1
exec "$PWD/app/bin/python" -m axiom_ai_engine >>app.log 2>&1
RUN
  chmod +x "$bundle/Contents/MacOS/Sam"
  rm -rf "$root/cache"
  printf '\nDone. Open Sam from the Applications folder in your home folder, or search for Sam with Command + Space.\n'
}

main "$@"
