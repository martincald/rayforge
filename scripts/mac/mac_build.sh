#!/usr/bin/env bash
set -euo pipefail

if [ "$(uname -s)" != Darwin ]; then
    echo "The Mac app, DMG and PKG can only be built on macOS." >&2
    exit 1
fi

DO_BUILD=0
DO_BUNDLE=0
DO_DMG=0
DO_RUN_APP=0
USE_PIXI=0
NON_INTERACTIVE=0
MACOS_MIN_VERSION="12.0"
PYINSTALLER_VERSION="6.22.3"
MACOS_NUMPY_VERSION="1.26.4"
MACOS_SCIPY_VERSION="1.11.4"
GREEN="\033[0;32m"
NC="\033[0m"

export MACOSX_DEPLOYMENT_TARGET="$MACOS_MIN_VERSION"

print_info() {
    local title=$1
    printf "${GREEN}%s${NC}\n" "$title"
}

while (($#)); do
    case "$1" in
        --pixi)
            # Build from the active pixi environment, which already
            # carries GTK 4, libadwaita and every Python dependency,
            # instead of the Homebrew + venv one mac_setup.sh prepares.
            USE_PIXI=1
            ;;
        --all)
            # Bundle and DMG without the menu, for `pixi run build-mac`.
            NON_INTERACTIVE=1
            DO_BUNDLE=1
            DO_DMG=1
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1
            ;;
    esac
    shift
done

echo ""
print_info "======================================"
print_info "    SwiftCut macOS Build Script"
print_info "======================================"
echo ""
if (( NON_INTERACTIVE == 0 )); then
echo "Select build option:"
echo "    1) Build"
echo "    2) Bundle (.app)"
echo "    3) Run bundled app"
echo "    4) Distribution package (.dmg)"
echo "    5) All of the above"
echo "    6) exit"
echo ""
read -r -p "Choice (1-6): " BUILD_CHOICE
case "$BUILD_CHOICE" in
    1)
        DO_BUILD=1
        ;;
    2)
        DO_BUNDLE=1
        ;;
    3)
        DO_RUN_APP=1
        ;;
    4)
        DO_DMG=1
        ;;
    5)
        DO_BUILD=1
        DO_BUNDLE=1
        DO_DMG=1
        ;;
    6)
        exit 0
        ;;
    *)
        exit 0
        ;;
esac
fi

if (( DO_RUN_APP == 1 )); then
    APP_BIN="./dist/SwiftCut.app/Contents/MacOS/SwiftCut"
    if [ ! -x "$APP_BIN" ]; then
        echo "$APP_BIN not found or not executable." >&2
        echo "Build the app bundle first (option 2)." >&2
        exit 1
    fi
    "$APP_BIN"
    exit 0
fi

# VERSION is the one source of the version (scripts/version.py): the
# check refuses one that is not newer than every release tag, unless
# this commit is that release, before any time goes into the build.
VERSION=$(python3 scripts/version.py check)
SWIFTCUT_BUILD_NUMBER=$(python3 scripts/version.py build-number)
export SWIFTCUT_VERSION="$VERSION" SWIFTCUT_BUILD_NUMBER
echo "Version $VERSION, build $SWIFTCUT_BUILD_NUMBER"

if (( USE_PIXI == 1 )); then
    if [ -z "${CONDA_PREFIX:-}" ]; then
        echo "--pixi needs the pixi environment: run 'pixi run build-mac'." >&2
        exit 1
    fi
    echo ""
    echo ""
    print_info "  Environment Setup (pixi)"
    print_info "--------------------------------------"
    echo ""
    # PyInstaller is the one build tool the pixi environment lacks. A
    # throwaway venv only supplies pip; PyInstaller lands in its own
    # directory and runs on the environment's interpreter, so it sees
    # conda-meta and analyses exactly what the app runs on.
    PIP_VENV=build/mac-pip-venv
    PYINSTALLER_DIR=build/mac-pyinstaller-$PYINSTALLER_VERSION
    if [ ! -d "$PYINSTALLER_DIR/PyInstaller" ]; then
        [ -x "$PIP_VENV/bin/python" ] || python -m venv "$PIP_VENV"
        "$PIP_VENV/bin/python" -m pip install --quiet \
            --disable-pip-version-check --target "$PYINSTALLER_DIR" \
            "pyinstaller==$PYINSTALLER_VERSION"
    fi
    export PYTHONPATH="$(pwd)/$PYINSTALLER_DIR${PYTHONPATH:+:$PYTHONPATH}"
    VENV_PY=python
    export GI_TYPELIB_PATH="$CONDA_PREFIX/lib/girepository-1.0"
else
if [ ! -f .mac_env ]; then
    echo ".mac_env not found. Run scripts/mac/mac_setup.sh first." >&2
    exit 1
fi

source .mac_env

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 is required to build SwiftCut on macOS." >&2
    exit 1
fi

echo ""
echo ""
print_info "  Environment Setup"
print_info "--------------------------------------"
echo ""

VENV_PATH=${VENV_PATH:-.venv}
PYTHON_BOOTSTRAP=python3
if command -v python3.11 >/dev/null 2>&1; then
    PYTHON_BOOTSTRAP=python3.11
fi
if [ ! -d "$VENV_PATH" ]; then
    "$PYTHON_BOOTSTRAP" -m venv "$VENV_PATH"
fi

VENV_PY="$VENV_PATH/bin/python"
"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install --upgrade build pyinstaller
TMP_REQUIREMENTS=$(mktemp)
trap 'rm -f "$TMP_REQUIREMENTS" "$TMP_REQUIREMENTS.patched"' EXIT
grep -Evi '^(PyOpenGL_accelerate|opencv[_-]python)' \
    requirements.txt > "$TMP_REQUIREMENTS"

if [ "$(uname -s)" = "Darwin" ]; then
    awk \
        -v numpy_version="$MACOS_NUMPY_VERSION" \
        -v scipy_version="$MACOS_SCIPY_VERSION" '
        BEGIN { done_numpy = 0; done_scipy = 0 }
        /^numpy[=~><!]/ {
            print "numpy==" numpy_version
            done_numpy = 1
            next
        }
        /^scipy[=~><!]/ {
            print "scipy==" scipy_version
            done_scipy = 1
            next
        }
        { print }
        END {
            if (done_numpy == 0) {
                print "numpy==" numpy_version
            }
            if (done_scipy == 0) {
                print "scipy==" scipy_version
            }
        }
    ' "$TMP_REQUIREMENTS" > "$TMP_REQUIREMENTS.patched"
    mv "$TMP_REQUIREMENTS.patched" "$TMP_REQUIREMENTS"
fi

if [ "$(uname -s)" = "Darwin" ]; then
    echo "Installing pinned OpenCV wheel for macOS..."
    "$VENV_PY" -m pip install --only-binary=:all: \
        "opencv-python==4.10.0.84"
fi

"$VENV_PY" -m pip install -r "$TMP_REQUIREMENTS"
if [ "$(uname -s)" = "Darwin" ]; then
    "$VENV_PY" -m pip install --upgrade --force-reinstall \
        --only-binary=:all: \
        "numpy==$MACOS_NUMPY_VERSION" "scipy==$MACOS_SCIPY_VERSION"
fi
rm -f "$TMP_REQUIREMENTS"
trap - EXIT
"$VENV_PY" -m pip install PyOpenGL_accelerate==3.1.10 || \
    echo "PyOpenGL_accelerate install failed; continuing."

if [ "$(uname -s)" = "Darwin" ]; then
    "$VENV_PY" - "$MACOS_NUMPY_VERSION" \
        "$MACOS_SCIPY_VERSION" <<'PY'
import sys

import numpy
import scipy
from scipy.linalg import null_space
from scipy.ndimage import binary_dilation
from scipy.optimize import least_squares
from scipy.signal import fftconvolve

assert numpy.__version__ == sys.argv[1]
assert scipy.__version__ == sys.argv[2]
assert all((null_space, binary_dilation, least_squares, fftconvolve))
print("Verified SciPy modules used by SwiftCut.")
PY
fi
fi

bash scripts/update_translations.sh --compile-only

echo "$VERSION" > swiftcut/version.txt

if (( DO_BUILD == 1 )); then
    echo ""
    echo ""
    print_info "  Build"
    print_info "--------------------------------------"
    echo ""
    "$VENV_PY" -m build
elif [ -d "dist/SwiftCut.app" ] && (( DO_BUNDLE == 0 )); then
    echo "Note: dist/SwiftCut.app exists but was not rebuilt." >&2
fi

if (( DO_BUNDLE == 1 )); then
    echo ""
    echo ""
    print_info "  .app Bundle"
    print_info "--------------------------------------"
    echo ""
    "$VENV_PY" - <<'PY'
import os
import shutil
import stat
from pathlib import Path

def _onerror(func, path, exc_info):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(path)
    except Exception:
        pass

for target in ("dist/SwiftCut", "dist/SwiftCut.app"):
    path = Path(target)
    if path.exists():
        shutil.rmtree(path, onerror=_onerror)
PY

    # Compile .icon → Assets.car (macOS 26+ Liquid Glass icon format).
    # Falls back to legacy .icns if swiftcut.icon is not present.
    ICON_SOURCE=""
    if (( USE_PIXI == 1 )); then
        # Always the .icns, rebuilt from the SVG with iconutil; a stale
        # Assets.car would make the spec pick the .icon instead.
        rm -f "Assets.car" "swiftcut.icns"
        ICON_SOURCE="icns"
    elif [ -d "swiftcut/resources/icons/swiftcut.icon" ]; then
        echo "Compiling swiftcut.icon → Assets.car..."
        rm -f "Assets.car"
        if ! xcrun actool swiftcut/resources/icons/swiftcut.icon \
                --compile "$(pwd)" \
               --app-icon swiftcut \
                --platform macosx \
                --target-device mac \
                --minimum-deployment-target "$MACOS_MIN_VERSION" \
            --output-partial-info-plist /dev/null || \
            [ ! -f "Assets.car" ]; then
            echo "actool failed; falling back to .icns if available." >&2
            ICON_SOURCE="icns"
        else
            echo "Assets.car compiled successfully."
            ICON_SOURCE="car"
        fi
    else
        echo "swiftcut.icon not found, using legacy .icns path."
        ICON_SOURCE="icns"
    fi

    if [ "$ICON_SOURCE" = "icns" ]; then
        if [ ! -f "swiftcut.icns" ] || \
           [ "swiftcut/resources/icons/org.ilab.SwiftCut.svg" -nt "swiftcut.icns" ]; then
            echo "Generating macOS icon..."
            bash scripts/mac/mac_create_icon.sh
        else
            echo "Icon is up to date, skipping generation."
        fi
    fi

    # The splash image swiftcut/splash.py shows, the same one the
    # Windows build makes. Without it the app starts with no splash
    # (never a stale one from an earlier build).
    rm -f swiftcut_splash.png
    "$VENV_PY" scripts/win/win_create_splash.py || \
        echo "Splash image failed; building without a splash." >&2

    "$VENV_PY" -m PyInstaller --clean --noconfirm SwiftCut.macos.spec

    APP_ROOT="dist/SwiftCut.app/Contents"
    FW_DIR="$APP_ROOT/Frameworks"
    BIN_DIR="$APP_ROOT/MacOS"
    RES_DIR="$APP_ROOT/Resources"

    chmod -R u+w "dist/SwiftCut.app" || true

    # Copy Assets.car into Resources and set CFBundleIconName in Info.plist.
    # This is what tells macOS to use the Liquid Glass .icon instead of .icns.
    if [ "$ICON_SOURCE" = "car" ] && [ -f "Assets.car" ]; then
        echo "Installing Assets.car into app bundle..."
        cp "Assets.car" "$RES_DIR/Assets.car"
        /usr/libexec/PlistBuddy -c "Delete :CFBundleIconFile" \
            "$APP_ROOT/Info.plist" 2>/dev/null || true
        /usr/libexec/PlistBuddy -c "Add :CFBundleIconName string swiftcut" \
            "$APP_ROOT/Info.plist" 2>/dev/null || \
        /usr/libexec/PlistBuddy -c "Set :CFBundleIconName swiftcut" \
            "$APP_ROOT/Info.plist" 2>/dev/null || true
    fi

    # Everything from here to the re-sign repairs a Homebrew build:
    # PyInstaller already collects the pixi environment's libraries
    # and rewrites their references into the bundle.
    if (( USE_PIXI == 0 )); then
    # Remove conflicting libiconv bundled by cv2.
    rm -f "$FW_DIR/libiconv.2.dylib"

    # Replace the launcher with a wrapper that sets env vars,
    # keeping the Mach-O as SwiftCut.bin.
    if [ -f "$BIN_DIR/SwiftCut" ] && [ ! -f "$BIN_DIR/SwiftCut.bin" ]; then
        if file "$BIN_DIR/SwiftCut" | grep -q "Mach-O"; then
            mv "$BIN_DIR/SwiftCut" "$BIN_DIR/SwiftCut.bin"
        else
            cp "$BIN_DIR/SwiftCut" "$BIN_DIR/SwiftCut.bin"
        fi
    fi
    if [ -f "$BIN_DIR/SwiftCut.bin" ]; then
        cat > "$BIN_DIR/SwiftCut" <<'SH'
#!/bin/bash
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
export DYLD_LIBRARY_PATH="$APP_DIR/Frameworks"
export DYLD_FALLBACK_LIBRARY_PATH="$APP_DIR/Frameworks"
export GI_TYPELIB_PATH="$APP_DIR/Resources/gi_typelibs"
export GIO_EXTRA_MODULES="$APP_DIR/Frameworks/gio_modules"
exec "$APP_DIR/MacOS/SwiftCut.bin" "$@"
SH
        chmod +x "$BIN_DIR/SwiftCut"
        install_name_tool -add_rpath @executable_path/../Frameworks \
            "$BIN_DIR/SwiftCut.bin" 2>/dev/null || true
    fi

    BREW_PREFIX=""
    if command -v brew >/dev/null 2>&1; then
        BREW_PREFIX=$(brew --prefix)
    fi
    if [ -z "$BREW_PREFIX" ]; then
        if [ -d "/opt/homebrew" ]; then
            BREW_PREFIX="/opt/homebrew"
        else
            BREW_PREFIX="/usr/local"
        fi
    fi

    # Ship critical libs from Homebrew and fix their IDs.
    for lib in \
        libpng16.16.dylib \
        libsharpyuv.0.dylib \
        libfontconfig.1.dylib \
        libfreetype.6.dylib \
        libintl.8.dylib \
        libvips.42.dylib \
        libvips-cpp.42.dylib \
        libOpenEXR-3_4.33.dylib \
        libOpenEXRCore-3_4.33.dylib \
        libIex-3_4.33.dylib \
        libIlmThread-3_4.33.dylib \
        libImath-3_2.30.dylib \
        libarchive.13.dylib \
        libcfitsio.10.dylib \
        libexif.12.dylib \
        libfftw3.3.dylib \
        libhwy.1.dylib \
        libopenjp2.7.dylib
    do
        if [ -f "$BREW_PREFIX/lib/$lib" ]; then
            rm -f "$FW_DIR/$lib"
            cp "$BREW_PREFIX/lib/$lib" "$FW_DIR/"
            install_name_tool -id "@rpath/$lib" "$FW_DIR/$lib"
        fi
    done
    copy_keg_lib() {
        local libname=$1
        shift
        if [ -f "$FW_DIR/$libname" ]; then
            return
        fi
        for lib_dir in "$@"; do
            if [ -f "$lib_dir/$libname" ]; then
                rm -f "$FW_DIR/$libname"
                cp "$lib_dir/$libname" "$FW_DIR/"
                install_name_tool -id "@rpath/$libname" "$FW_DIR/$libname"
                break
            fi
        done
    }
    copy_keg_lib libfontconfig.1.dylib \
        "$BREW_PREFIX/opt/fontconfig/lib" \
        "/usr/local/opt/fontconfig/lib" \
        "/opt/homebrew/opt/fontconfig/lib"
    copy_keg_lib libfreetype.6.dylib \
        "$BREW_PREFIX/opt/freetype/lib" \
        "/usr/local/opt/freetype/lib" \
        "/opt/homebrew/opt/freetype/lib"
    copy_keg_lib libsharpyuv.0.dylib \
        "$BREW_PREFIX/opt/webp/lib" \
        "/usr/local/opt/webp/lib" \
        "/opt/homebrew/opt/webp/lib"
    copy_keg_lib libintl.8.dylib \
        "$BREW_PREFIX/opt/gettext/lib" \
        "/usr/local/opt/gettext/lib" \
        "/opt/homebrew/opt/gettext/lib"
    copy_keg_lib libOpenEXR-3_4.33.dylib \
        "$BREW_PREFIX/opt/openexr/lib" \
        "/usr/local/opt/openexr/lib" \
        "/opt/homebrew/opt/openexr/lib"
    copy_keg_lib libOpenEXRCore-3_4.33.dylib \
        "$BREW_PREFIX/opt/openexr/lib" \
        "/usr/local/opt/openexr/lib" \
        "/opt/homebrew/opt/openexr/lib"
    copy_keg_lib libIex-3_4.33.dylib \
        "$BREW_PREFIX/opt/openexr/lib" \
        "/usr/local/opt/openexr/lib" \
        "/opt/homebrew/opt/openexr/lib"
    copy_keg_lib libIlmThread-3_4.33.dylib \
        "$BREW_PREFIX/opt/openexr/lib" \
        "/usr/local/opt/openexr/lib" \
        "/opt/homebrew/opt/openexr/lib"
    copy_keg_lib libImath-3_2.30.dylib \
        "$BREW_PREFIX/opt/imath/lib" \
        "/usr/local/opt/imath/lib" \
        "/opt/homebrew/opt/imath/lib"
    if [ ! -f "$FW_DIR/libpng16.16.dylib" ]; then
        for lib_dir in \
            "$BREW_PREFIX/opt/libpng/lib" \
            "/usr/local/opt/libpng/lib" \
            "/opt/homebrew/opt/libpng/lib"
        do
            if [ -f "$lib_dir/libpng16.16.dylib" ]; then
                rm -f "$FW_DIR/libpng16.16.dylib"
                cp "$lib_dir/libpng16.16.dylib" "$FW_DIR/"
                install_name_tool -id "@rpath/libpng16.16.dylib" \
                    "$FW_DIR/libpng16.16.dylib"
                break
            fi
        done
    fi
    if [ ! -f "$FW_DIR/libarchive.13.dylib" ]; then
        for lib_dir in \
            "$BREW_PREFIX/opt/libarchive/lib" \
            "/usr/local/opt/libarchive/lib" \
            "/opt/homebrew/opt/libarchive/lib"
        do
            if [ -f "$lib_dir/libarchive.13.dylib" ]; then
                rm -f "$FW_DIR/libarchive.13.dylib"
                cp "$lib_dir/libarchive.13.dylib" "$FW_DIR/"
                install_name_tool -id "@rpath/libarchive.13.dylib" \
                    "$FW_DIR/libarchive.13.dylib"
                break
            fi
        done
    fi

    copy_missing_deps() {
        local changed=0
        local dep
        local libname
        local candidate
        local search_dirs=("$BREW_PREFIX/lib" "/usr/local/lib" "/opt/homebrew/lib")

        while read -r dep; do
            libname=$(basename "$dep")
            if [ -f "$FW_DIR/$libname" ]; then
                continue
            fi
            candidate=""
            for base in "${search_dirs[@]}"; do
                if [ -f "$base/$libname" ]; then
                    candidate="$base/$libname"
                    break
                fi
            done
            if [ -z "$candidate" ]; then
                for base in "$BREW_PREFIX/opt" "/usr/local/opt" "/opt/homebrew/opt"; do
                    if [ -d "$base" ]; then
                        for opt_lib in "$base"/*/lib; do
                            if [ -f "$opt_lib/$libname" ]; then
                                candidate="$opt_lib/$libname"
                                break
                            fi
                        done
                    fi
                    if [ -n "$candidate" ]; then
                        break
                    fi
                done
            fi
            if [ -n "$candidate" ]; then
                rm -f "$FW_DIR/$libname"
                cp "$candidate" "$FW_DIR/"
                install_name_tool -id "@rpath/$libname" \
                    "$FW_DIR/$libname"
                changed=1
            fi
        done < <(otool -L "$BIN_DIR/SwiftCut.bin" \
            "$FW_DIR"/*.dylib 2>/dev/null | \
            awk '{print $1}' | \
            grep -E '^/usr/local/|^/opt/homebrew/|^@rpath/' | \
            sort -u || true)

        if (( changed == 1 )); then
            return 0
        fi
        return 1
    }

    # Iteratively pull in any Homebrew deps referenced by bundled binaries.
    for _ in 1 2 3; do
        copy_missing_deps || break
    done

    # Fix all library references to use @rpath instead of absolute paths
    echo "Fixing library references..."
    {
        chmod -R u+w "$FW_DIR" "$BIN_DIR" 2>/dev/null || true
        find "$FW_DIR" -name "*.dylib" -print0 | while IFS= read -r -d '' dylib; do
            otool -L "$dylib" | grep -E '/usr/local/|/opt/homebrew/' | \
                awk '{print $1}' | while read dep; do
                libname=$(basename "$dep")
                if [ -f "$FW_DIR/$libname" ]; then
                    install_name_tool -change "$dep" "@rpath/$libname" "$dylib" 2>/dev/null || true
                fi
            done || true
        done
        for bin in "$BIN_DIR/SwiftCut" "$BIN_DIR/SwiftCut.bin"; do
            [ -f "$bin" ] || continue
            if ! file "$bin" | grep -q "Mach-O"; then
                continue
            fi
            otool -L "$bin" | grep -E '/usr/local/|/opt/homebrew/' | \
                awk '{print $1}' | while read dep; do
                libname=$(basename "$dep")
                if [ -f "$FW_DIR/$libname" ]; then
                    install_name_tool -change "$dep" "@rpath/$libname" "$bin" 2>/dev/null || true
                fi
            done || true
        done

        # Force libpng references to @rpath to avoid runtime lookups in Homebrew.
        for target in "$FW_DIR"/*.dylib "$BIN_DIR/SwiftCut.bin"; do
            [ -f "$target" ] || continue
            otool -L "$target" | awk '{print $1}' | \
                grep -E '/opt/homebrew/opt/libpng/|/usr/local/opt/libpng/' | \
                while read dep; do
                    install_name_tool -change "$dep" "@rpath/libpng16.16.dylib" \
                        "$target" 2>/dev/null || true
                done || true
        done
        if [ -f "$FW_DIR/libfreetype.6.dylib" ]; then
            otool -L "$FW_DIR/libfreetype.6.dylib" | awk '{print $1}' | \
                grep -E '/opt/homebrew/opt/libpng/|/usr/local/opt/libpng/' | \
                while read dep; do
                    install_name_tool -change "$dep" "@rpath/libpng16.16.dylib" \
                        "$FW_DIR/libfreetype.6.dylib" 2>/dev/null || true
                done || true
        fi
        if [ -f "$FW_DIR/libfontconfig.1.dylib" ]; then
            if [ -f "$FW_DIR/libfreetype.6.dylib" ]; then
                otool -L "$FW_DIR/libfontconfig.1.dylib" | awk '{print $1}' | \
                    grep -E '/opt/homebrew/opt/freetype/|/usr/local/opt/freetype/' | \
                    while read dep; do
                        install_name_tool -change "$dep" "@rpath/libfreetype.6.dylib" \
                            "$FW_DIR/libfontconfig.1.dylib" 2>/dev/null || true
                    done || true
            fi
            if [ -f "$FW_DIR/libintl.8.dylib" ]; then
                otool -L "$FW_DIR/libfontconfig.1.dylib" | awk '{print $1}' | \
                    grep -E '/opt/homebrew/opt/gettext/|/usr/local/opt/gettext/' | \
                    while read dep; do
                        install_name_tool -change "$dep" "@rpath/libintl.8.dylib" \
                            "$FW_DIR/libfontconfig.1.dylib" 2>/dev/null || true
                    done || true
            fi
        fi
    } || true

    # Refresh cv2 dylib symlinks to the parent copies.
    if [ -d "$FW_DIR/cv2/__dot__dylibs" ]; then
        pushd "$FW_DIR/cv2/__dot__dylibs" >/dev/null
        for lib in libpng16.16.dylib libfontconfig.1.dylib \
            libfreetype.6.dylib libintl.8.dylib
        do
            ln -sf ../../"$lib" "$lib"
        done
        popd >/dev/null
    fi

    fi

    if (( USE_PIXI == 1 )); then
        # The opencv-python and Pillow wheels ship their own older
        # copies of libraries the pixi environment also provides (glib,
        # harfbuzz, ...), and PyInstaller keeps one file per name - the
        # wheel's. GTK then dies on symbols its own glib has and cv2's
        # lacks (g_string_copy). Put the environment's copy back at the
        # top of Frameworks, where every @rpath reference resolves, and
        # point the wheel's copy at it, as the Homebrew path does below.
        for top in "$FW_DIR"/*.dylib; do
            [ -L "$top" ] || continue
            case "$(readlink "$top")" in
                */.dylibs/*) ;;
                *) continue ;;
            esac
            name=$(basename "$top")
            [ -f "$CONDA_PREFIX/lib/$name" ] || continue
            wheel_copy="$FW_DIR/$(readlink "$top")"
            rm -f "$top"
            cp "$CONDA_PREFIX/lib/$name" "$top"
            chmod u+w "$top"
            rm -f "$wheel_copy"
            ln -s "$(python -c 'import os,sys; print(os.path.relpath(*sys.argv[1:]))' \
                "$top" "$(dirname "$wheel_copy")")" "$wheel_copy"
            echo "Using the environment's $name"
        done
        # A swapped-in library can need libraries the wheel's copy did
        # not (the environment's libX11 wants libxcb.1.dylib), so pull
        # in whatever the bundle now references and still lacks.
        for _ in 1 2 3 4 5; do
            missing=$(find "$FW_DIR" -name "*.dylib" -type f -print0 | \
                xargs -0 otool -L 2>/dev/null | \
                awk '$1 ~ /^@rpath\// {sub("@rpath/", "", $1); print $1}' | \
                sort -u | while read -r dep; do
                    [ -e "$FW_DIR/$dep" ] || \
                        { [ -f "$CONDA_PREFIX/lib/$dep" ] && echo "$dep"; }
                done)
            [ -n "$missing" ] || break
            for dep in $missing; do
                cp "$CONDA_PREFIX/lib/$dep" "$FW_DIR/$dep"
                chmod u+w "$FW_DIR/$dep"
                echo "Adding the environment's $dep"
            done
        done
    fi

    # The addon manager recompiles any .mo not newer than its .po, and
    # PyInstaller's copy leaves them level - so the first launch wrote
    # into the signed bundle and broke its seal. Make every .mo newer.
    find "$APP_ROOT" -name "*.mo" -exec touch {} +

    # Note: GTK4 typelibs are automatically bundled by PyInstaller to Resources/gi_typelibs

    # With a Developer ID (DEVELOPER_ID_APP, the identity's name in
    # the keychain), every Mach-O inside is signed first, then the
    # bundle and its main executable with the entitlements, all with
    # the hardened runtime and a secure timestamp, as notarization
    # requires. scripts/mac/mac_pkg.sh then signs the package.
    if [ -n "${DEVELOPER_ID_APP:-}" ]; then
        APP_BUNDLE="$(pwd)/dist/SwiftCut.app"
        echo "Signing app bundle with $DEVELOPER_ID_APP..."
        rm -rf "$APP_BUNDLE/Contents/_CodeSignature"
        find "$APP_BUNDLE/Contents" -type f \
            ! -path "$APP_BUNDLE/Contents/MacOS/SwiftCut" -print0 | \
            while IFS= read -r -d '' bin; do
                file -b "$bin" | grep -q '^Mach-O' || continue
                codesign --force --timestamp --options runtime \
                    --sign "$DEVELOPER_ID_APP" "$bin"
            done
        codesign --force --timestamp --options runtime \
            --entitlements scripts/mac/entitlements.plist \
            --sign "$DEVELOPER_ID_APP" "$APP_BUNDLE"
        codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE"
    # Re-sign after install_name_tool and dylib rewrites to keep
    # macOS code-signing validation valid on Apple Silicon.
    elif [ "$(uname -m)" = "arm64" ]; then
        APP_BUNDLE="$(pwd)/dist/SwiftCut.app"
        echo "Re-signing app bundle..."
        if [ ! -d "$APP_BUNDLE" ]; then
            echo "App bundle not found at $APP_BUNDLE" >&2
            exit 1
        fi
        rm -rf "$APP_BUNDLE/Contents/_CodeSignature"
        if ! codesign --force --deep --sign - "$APP_BUNDLE"; then
            echo "Initial deep re-sign failed, retrying..." >&2
            sleep 1
            codesign --force --deep --sign - "$APP_BUNDLE"
        fi
        if ! codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE"; then
            echo "Warning: codesign verification failed for $APP_BUNDLE" >&2
        fi
    fi

    # TODO: Bundle vips modules and gdk-pixbuf loaders when vips is installed with SVG support
    # if [ -d "/usr/local/lib/vips-modules-8.17" ]; then
    #     cp -r "/usr/local/lib/vips-modules-8.17" "$FW_DIR/" || true
    # fi
    # if [ -d "/usr/local/lib/gdk-pixbuf-2.0" ]; then
    #     cp -r "/usr/local/lib/gdk-pixbuf-2.0" "$FW_DIR/" || true
    # fi

    # Make sure the plist still points to the wrapper.
    /usr/libexec/PlistBuddy -c "Set :CFBundleExecutable SwiftCut" \
        "$APP_ROOT/Info.plist" 2>/dev/null || true

    BUNDLE_VERSION=$(/usr/libexec/PlistBuddy \
        -c "Print :CFBundleShortVersionString" "$APP_ROOT/Info.plist")
    if [ "$BUNDLE_VERSION" != "$VERSION" ]; then
        echo "The bundle says $BUNDLE_VERSION, VERSION says $VERSION." >&2
        exit 1
    fi

    echo "Cleaning dist/*.whl and dist/*.gz after app bundle..."
    rm -f dist/*.whl dist/*.gz dist/*.tar.gz
fi

if (( DO_DMG == 1 )); then
    echo ""
    echo ""
    print_info "  .dmg Distribution package"
    print_info "--------------------------------------"
    echo ""
    echo "Creating DMG..."
    if [ ! -d "dist/SwiftCut.app" ]; then
        echo "dist/SwiftCut.app not found.\nBuild the app bundle first." >&2
        exit 1
    fi
    # The app beside an Applications link, so installing is one drag.
    DMG_PATH="dist/SwiftCut.dmg"
    DMG_STAGING="build/dmg"
    rm -rf "$DMG_STAGING" "$DMG_PATH"
    mkdir -p "$DMG_STAGING"
    ditto "dist/SwiftCut.app" "$DMG_STAGING/SwiftCut.app"
    ln -s /Applications "$DMG_STAGING/Applications"
    hdiutil create -volname "SwiftCut by Martín Calderón" -srcfolder "$DMG_STAGING" \
        -ov -format UDZO "$DMG_PATH"
    rm -rf "$DMG_STAGING"
fi

if (( DO_BUILD == 1 )) && (( DO_BUNDLE == 1 )) && (( DO_DMG == 1 )); then
    echo "Build artifacts created in dist/, dist/*.whl, dist/SwiftCut.app, and dist/SwiftCut.dmg"
elif (( DO_BUILD == 1 )) && (( DO_BUNDLE == 1 )); then
    echo "Build artifacts created in dist/, dist/*.whl, and dist/SwiftCut.app"
elif (( DO_BUILD == 1 )); then
    echo "Build artifacts created in dist/ and dist/*.whl"
elif (( DO_BUNDLE == 1 )); then
    echo "App bundle created in dist/SwiftCut.app"
elif (( DO_DMG == 1 )); then
    echo "DMG created in dist/SwiftCut.dmg"
fi

echo ""
echo ""
print_info "  Finished!"
echo ""
