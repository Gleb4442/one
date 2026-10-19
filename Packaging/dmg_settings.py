# dmgbuild settings for the DiskPulse disk image (used by scripts/release.py).
# Values come in through `dmgbuild -D key=value`: app, background, icon.
# Layout must match scripts/make_dmg_background.swift (window 660×420, icons at y=215).
import os.path

defines = globals().get("defines") or {}   # injected by dmgbuild

application = defines["app"]          
appname = os.path.basename(application)

format = "ULFO"                          # LZFSE, opens on every macOS DiskPulse supports
filesystem = "HFS+"
size = None                              # computed from the contents
files = [application]
symlinks = {"Applications": "/Applications"}
hide_extensions = [appname]
icon = defines.get("icon")               # volume icon (the app icon)
badge_icon = None

background = defines["background"]       # .tiff with 1x + 2x
show_status_bar = False
show_tab_view = False
show_toolbar = False
show_pathbar = False
show_sidebar = False
sidebar_width = 0
window_rect = ((200, 160), (660, 420))
default_view = "icon-view"
show_icon_preview = False

arrange_by = None
grid_offset = (0, 0)
grid_spacing = 100
scroll_position = (0, 0)
label_pos = "bottom"
text_size = 13
icon_size = 112
icon_locations = {
    appname: (170, 215),
    "Applications": (490, 215),
}
