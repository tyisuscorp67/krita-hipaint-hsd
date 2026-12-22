# Krita HiPaint (.hsd) Import/Export Plugin

Standalone, zero-dependency Python plugin for Krita (Windows, Linux, macOS; PyQt5 & PyQt6) that exports and imports HiPaint `.hsd` projects with layers, nested folders/groups, Unicode names, opacity, visibility, clipping masks, alpha lock, and blend modes preserved.

## Installation

### Option 1: From ZIP (Recommended)
1. Download `krita-hipaint-hsd-plugin-v1.0.0.zip` from the latest Release.
2. In Krita, go to **Tools → Scripts → Import Python Plugin from File…**
3. Select the ZIP, click **Yes** to enable, and restart Krita.

### Option 2: Manual Install
Copy `export_hipaint_hsd.desktop` and the `export_hipaint_hsd/` folder into your `pykrita` folder:
- **Linux:** `~/.local/share/krita/pykrita/` (or `~/.var/app/org.kde.krita/data/krita/pykrita/` for Flatpak)
- **Windows:** `%APPDATA%\krita\pykrita\`
- **macOS:** `~/Library/Application Support/Krita/pykrita/`

Enable **HiPaint (.hsd) Import/Export** in **Settings → Configure Krita → Python Plugin Manager** and restart Krita.

## Usage
- **Tools → Scripts → Export to HiPaint (.hsd)...**
- **Tools → Scripts → Import from HiPaint (.hsd)...**

On Android, open exported `.hsd` files from your file manager via **Share / Open with → HiPaint** instead of HiPaint's in-app importer.

## License
Licensed under the Apache License 2.0. See `LICENSE`.
