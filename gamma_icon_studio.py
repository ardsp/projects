import copy
import difflib
import json
import re
import shutil
import subprocess
import sys
import struct
import time
import tempfile
from collections import OrderedDict
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path

try:
    from PIL import Image, ImageTk, ImageChops, ImageStat
except ImportError:
    Image = ImageTk = ImageChops = ImageStat = None

APP_TITLE = 'GAMMA Icon Studio'
DEFAULT_THEME_PRESET = 'Default'
TEXTURE_EXTENSIONS = {'.dds', '.png', '.tga', '.bmp', '.jpg', '.jpeg', '.webp'}
CONFIG_EXTENSIONS = {'.ltx', '.ini', '.cfg', '.xml', '.txt', '.script'}


def ltx_texture_value(value):
    """Return a game-facing icons_texture path, defaulting bare atlas names to ui\\."""
    value = str(value or '').strip().replace('/', '\\')
    if not value:
        return value

    # Path() on Windows treats backslashes as separators, but keeping this
    # operation string-based also makes exports deterministic on other OSes.
    directory, separator, filename = value.rpartition('\\')
    filename = Path(filename if separator else value).stem
    if separator:
        return directory + '\\' + filename
    return 'ui\\' + filename


def blend_hex_colors(first, second):
    """Return the channel-wise midpoint between two #RRGGBB colors."""
    try:
        a = tuple(int(first[i:i + 2], 16) for i in (1, 3, 5))
        b = tuple(int(second[i:i + 2], 16) for i in (1, 3, 5))
        return '#%02X%02X%02X' % tuple(round((x + y) / 2) for x, y in zip(a, b))
    except (TypeError, ValueError, IndexError):
        return '#35D05B'


# Optional GPU viewport. Without PyOpenGL, the existing Tk Canvas renderer remains available.
try:
    from OpenGL import GL as _GL
    from OpenGL.Tk import GLFrame as _GLFrame
    OPENGL_AVAILABLE = True
except Exception:
    _GL = _GLFrame = None
    OPENGL_AVAILABLE = False


if OPENGL_AVAILABLE:
    class OpenGLTextureCanvas(_GLFrame):
        """OpenGL texture viewport exposing the small Canvas API used by the editor."""
        is_opengl_view = True

        def __init__(self, master, image, zoom):
            super().__init__(master, width=640, height=480, profile='legacy')
            self._image, self._zoom = image, float(zoom)
            self._content_width = max(1, round(image.width * zoom))
            self._content_height = max(1, round(image.height * zoom))
            self._image_width, self._image_height = self._content_width, self._content_height
            self._sx = self._sy = 0.0
            self._xcommand = self._ycommand = None
            self._scan = None
            self._view = None
            self._ready = False
            self._texture = self._preview_texture = 0
            self._preview_image_id = None
            self._render_after = None
            self.bind('<Configure>', self._resized, add='+')

        def set_view(self, view):
            self._view = view
            view['gl_texture_dirty'] = True
            self.request_render()

        def set_image(self, image):
            if image is not self._image and self._view is not None:
                self._view['gl_texture_dirty'] = True
            self._image = image
            self.set_content_size(image.width * self._zoom, image.height * self._zoom)

        def set_zoom(self, zoom):
            self._zoom = float(zoom)
            self.request_render()

        def set_scroll_callbacks(self, xcommand, ycommand):
            self._xcommand, self._ycommand = xcommand, ycommand
            self._notify_scrollbars()

        def set_content_size(self, width, height):
            # Keep a viewport-sized virtual area when the texture is smaller
            # than the canvas, allowing it to be centered without scrollbars.
            vw, vh = max(1, self.winfo_width()), max(1, self.winfo_height())
            self._image_width, self._image_height = max(1, int(width)), max(1, int(height))
            self._content_width = max(vw, self._image_width)
            self._content_height = max(vh, self._image_height)
            self._notify_scrollbars()
            self.request_render()

        def _center_offset(self):
            return (max(0.0, (self.winfo_width() - self._image_width) / 2.0),
                    max(0.0, (self.winfo_height() - self._image_height) / 2.0))

        def _max_x(self): return max(0.0, self._content_width - max(1, self.winfo_width()))
        def _max_y(self): return max(0.0, self._content_height - max(1, self.winfo_height()))

        def _notify_scrollbars(self):
            w, h = max(1, self._content_width), max(1, self._content_height)
            vw, vh = max(1, self.winfo_width()), max(1, self.winfo_height())
            # Scrollbars remain bounded indicators even when middle-button
            # panning moves the image beyond its original edges.
            x0 = max(0.0, min(1.0, self._sx / w))
            y0 = max(0.0, min(1.0, self._sy / h))
            x1 = max(x0, min(1.0, (self._sx + vw) / w))
            y1 = max(y0, min(1.0, (self._sy + vh) / h))
            if self._xcommand: self._xcommand(x0, x1)
            if self._ycommand: self._ycommand(y0, y1)

        def canvasx(self, x=0): return float(x) + self._sx - self._center_offset()[0]
        def canvasy(self, y=0): return float(y) + self._sy - self._center_offset()[1]

        def xview(self, *args):
            if args:
                if args[0] == 'moveto': self.xview_moveto(float(args[1]))
                elif args[0] == 'scroll':
                    step = 40 if args[2] == 'units' else max(1, self.winfo_width() - 40)
                    self._sx = max(0.0, min(self._max_x(), self._sx + float(args[1]) * step))
                    self._notify_scrollbars(); self.request_render()
            else:
                w = max(1, self._content_width)
                return self._sx / w, min(1.0, (self._sx + self.winfo_width()) / w)

        def yview(self, *args):
            if args:
                if args[0] == 'moveto': self.yview_moveto(float(args[1]))
                elif args[0] == 'scroll':
                    step = 40 if args[2] == 'units' else max(1, self.winfo_height() - 40)
                    self._sy = max(0.0, min(self._max_y(), self._sy + float(args[1]) * step))
                    self._notify_scrollbars(); self.request_render()
            else:
                h = max(1, self._content_height)
                return self._sy / h, min(1.0, (self._sy + self.winfo_height()) / h)

        def xview_moveto(self, fraction):
            self._sx = max(0.0, min(self._max_x(), max(0.0, float(fraction)) * self._content_width))
            self._notify_scrollbars(); self.request_render()

        def yview_moveto(self, fraction):
            self._sy = max(0.0, min(self._max_y(), max(0.0, float(fraction)) * self._content_height))
            self._notify_scrollbars(); self.request_render()

        def set_view_origin(self, x, y):
            """Set an unrestricted viewport origin, including beyond image edges."""
            self._sx, self._sy = float(x), float(y)
            self._notify_scrollbars()
            self.request_render()

        def scan_mark(self, x, y): self._scan = (x, y, self._sx, self._sy)
        def scan_dragto(self, x, y, gain=1):
            if self._scan:
                ox, oy, sx, sy = self._scan
                # Deliberately do not clamp: the user can move the texture
                # completely away from any canvas edge and inspect any region.
                self._sx = sx - (x - ox) * gain
                self._sy = sy - (y - oy) * gain
                self._notify_scrollbars(); self.request_render()

        def invalidate_texture(self):
            if self._view is not None: self._view['gl_texture_dirty'] = True
            self.request_render()

        def request_render(self):
            if self._render_after is None:
                try: self._render_after = self.after_idle(self._render_idle)
                except tk.TclError: self._render_after = None

        def _render_idle(self):
            self._render_after = None
            if self._ready and self.winfo_exists() and self.winfo_ismapped():
                try:
                    self.render()
                except Exception as exc:
                    if self._view is not None:
                        self._view['gl_error'] = str(exc)
                        status = self._view.get('status_widget')
                        if status is not None:
                            status.configure(text=f'OpenGL viewport error: {exc}')

        def _resized(self, _event=None):
            # Recompute virtual dimensions as the viewport changes so the
            # image remains centered when it is smaller than the new canvas.
            self._content_width = max(max(1, self.winfo_width()), self._image_width)
            self._content_height = max(max(1, self.winfo_height()), self._image_height)
            self._notify_scrollbars()
            self.request_render()

        def initgl(self):
            _GL.glClearColor(0.0, 0.0, 0.0, 1.0)
            _GL.glDisable(_GL.GL_DEPTH_TEST)
            _GL.glEnable(_GL.GL_BLEND)
            _GL.glBlendFunc(_GL.GL_SRC_ALPHA, _GL.GL_ONE_MINUS_SRC_ALPHA)
            _GL.glPixelStorei(_GL.GL_UNPACK_ALIGNMENT, 1)
            self._texture = _GL.glGenTextures(1)
            self._preview_texture = _GL.glGenTextures(1)
            self._ready = True
            self.request_render()

        def _upload(self, texture, image):
            rgba = image.convert('RGBA')
            _GL.glBindTexture(_GL.GL_TEXTURE_2D, texture)
            _GL.glTexParameteri(_GL.GL_TEXTURE_2D, _GL.GL_TEXTURE_MIN_FILTER, _GL.GL_NEAREST)
            _GL.glTexParameteri(_GL.GL_TEXTURE_2D, _GL.GL_TEXTURE_MAG_FILTER, _GL.GL_NEAREST)
            _GL.glTexParameteri(_GL.GL_TEXTURE_2D, _GL.GL_TEXTURE_WRAP_S, _GL.GL_CLAMP)
            _GL.glTexParameteri(_GL.GL_TEXTURE_2D, _GL.GL_TEXTURE_WRAP_T, _GL.GL_CLAMP)
            _GL.glTexImage2D(_GL.GL_TEXTURE_2D, 0, _GL.GL_RGBA, rgba.width, rgba.height,
                             0, _GL.GL_RGBA, _GL.GL_UNSIGNED_BYTE, rgba.tobytes())

        def _quad(self, texture, x1, y1, x2, y2, alpha=1.0):
            _GL.glEnable(_GL.GL_TEXTURE_2D)
            _GL.glBindTexture(_GL.GL_TEXTURE_2D, texture)
            _GL.glColor4f(1.0, 1.0, 1.0, alpha)
            _GL.glBegin(_GL.GL_QUADS)
            # Pillow rows are top-down; map v=0 to the top edge.
            _GL.glTexCoord2f(0, 0); _GL.glVertex2f(x1, y1)
            _GL.glTexCoord2f(1, 0); _GL.glVertex2f(x2, y1)
            _GL.glTexCoord2f(1, 1); _GL.glVertex2f(x2, y2)
            _GL.glTexCoord2f(0, 1); _GL.glVertex2f(x1, y2)
            _GL.glEnd()

        def _outline(self, rect, color, line_width=3):
            if not rect: return
            x1, y1, x2, y2 = rect
            _GL.glDisable(_GL.GL_TEXTURE_2D)
            _GL.glColor4f(*color)
            _GL.glLineWidth(line_width)
            _GL.glBegin(_GL.GL_LINE_LOOP)
            for x, y in ((x1,y1),(x2,y1),(x2,y2),(x1,y2)): _GL.glVertex2f(x,y)
            _GL.glEnd()

        def redraw(self):
            if not self._ready: return
            vw, vh = max(1, self.winfo_width()), max(1, self.winfo_height())
            _GL.glViewport(0, 0, vw, vh)
            view = self._view
            bg = (view or {}).get('settings', {}).get('background_color', '#000000')
            try:
                br, bgc, bb = (int(bg[i:i+2], 16) / 255.0 for i in (1, 3, 5))
                _GL.glClearColor(br, bgc, bb, 1.0)
            except (ValueError, TypeError):
                _GL.glClearColor(0.0, 0.0, 0.0, 1.0)
            _GL.glClear(_GL.GL_COLOR_BUFFER_BIT)
            _GL.glMatrixMode(_GL.GL_PROJECTION); _GL.glLoadIdentity()
            _GL.glOrtho(self._sx, self._sx + vw, self._sy + vh, self._sy, -1, 1)
            _GL.glMatrixMode(_GL.GL_MODELVIEW); _GL.glLoadIdentity()
            ox, oy = self._center_offset()
            _GL.glTranslatef(ox, oy, 0.0)
            view, image = self._view, self._image
            if view is None or image is None: return
            image = view.get('display_image', image)
            if view.get('gl_texture_dirty', True):
                self._upload(self._texture, image)
                view['gl_texture_dirty'] = False
            z = self._zoom
            self._quad(self._texture, 0, 0, image.width*z, image.height*z)

            settings = view.get('settings', {})
            tile = max(1, int(settings.get('tile_size', 50)))
            if settings.get('show_grid', True):
                cols, rows = max(1, int(settings.get('columns',20))), max(1, int(settings.get('rows',20)))
                grid_color = settings.get('grid_color', '#1A1A1A')
                try:
                    gr, gg, gb = (int(grid_color[i:i+2], 16) / 255.0 for i in (1, 3, 5))
                except (ValueError, TypeError):
                    gr, gg, gb = .10, .10, .10
                _GL.glDisable(_GL.GL_TEXTURE_2D); _GL.glColor4f(gr, gg, gb, 1.0)
                _GL.glLineWidth(1); _GL.glBegin(_GL.GL_LINES)
                for col in range(cols+1):
                    x=col*tile*z
                    if x <= image.width*z:
                        _GL.glVertex2f(x,0); _GL.glVertex2f(x,min(rows*tile,image.height)*z)
                for row in range(rows+1):
                    y=row*tile*z
                    if y <= image.height*z:
                        _GL.glVertex2f(0,y); _GL.glVertex2f(min(cols*tile,image.width)*z,y)
                _GL.glEnd()

            ov = view.get('selection_overlay', {})
            tile_color = settings.get('selected_tile_color', '#36A8FF')
            entry_color = settings.get('selected_entry_color', '#FFDF4D')
            try:
                tile_rgba = tuple(int(tile_color[i:i+2], 16) / 255.0 for i in (1, 3, 5)) + (1.0,)
                entry_rgba = tuple(int(entry_color[i:i+2], 16) / 255.0 for i in (1, 3, 5)) + (1.0,)
                overlap_hex = blend_hex_colors(tile_color, entry_color)
                overlap_rgba = tuple(int(overlap_hex[i:i+2], 16) / 255.0 for i in (1, 3, 5)) + (1.0,)
            except (ValueError, TypeError, IndexError):
                tile_rgba, entry_rgba, overlap_rgba = (.21,.66,1,1), (1,.87,.30,1), (.21,.82,.36,1)
            self._outline(ov.get('selection'), tile_rgba)
            self._outline(ov.get('entry'), entry_rgba)
            if ov.get('overlaps'):
                _GL.glDisable(_GL.GL_TEXTURE_2D); _GL.glColor4f(*overlap_rgba)
                _GL.glLineWidth(4); _GL.glBegin(_GL.GL_LINES)
                for x1,y1,x2,y2 in ov['overlaps']:
                    _GL.glVertex2f(x1,y1); _GL.glVertex2f(x2,y2)
                _GL.glEnd()

            preview = view.get('move_overlay')
            if preview:
                source = preview.get('image')
                if source is not None and id(source) != self._preview_image_id:
                    self._upload(self._preview_texture, source)
                    self._preview_image_id = id(source)
                if source is not None:
                    self._quad(self._preview_texture, preview['left'], preview['top'],
                               preview['right'], preview['bottom'], .55)
                self._outline(preview.get('rect'), (.21,.82,.36,1))
            _GL.glFlush()


class IconStudio:
    def __init__(self, root):
        self.root = root
        root.title(APP_TITLE)
        root.geometry('1320x860')
        root.minsize(1000, 680)

        # In a PyInstaller one-file build, keep settings beside the executable
        # rather than inside the temporary extraction directory.
        settings_base = Path(sys.executable).resolve() if getattr(sys, 'frozen', False) else Path(__file__).resolve()
        self.settings_path = settings_base.with_name('settings.json')
        self.settings = self._load_settings()
        if self.settings.get('grid_color') == '#1A1A1A':
            self.settings['grid_color'] = '#9D9D9D'
        if self.settings.get('background_color') == '#000000':
            self.settings['background_color'] = '#F2F2F2'
        self.settings.setdefault('grid_color', '#9D9D9D')
        self.settings.setdefault('background_color', '#F2F2F2')
        self.settings.setdefault('selected_entry_color', '#FFDF4D')
        self.settings.setdefault('selected_tile_color', '#36A8FF')
        self.settings.setdefault('icon_color', '#FFFFFF')
        self.settings.setdefault('icon_opacity', 0)
        self.settings.setdefault('icon_color_opacity', 0)
        self.settings.setdefault('theme_presets', {})
        self.settings['theme_presets'][DEFAULT_THEME_PRESET] = {'grid_color':'#9D9D9D','background_color':'#F2F2F2','selected_entry_color':'#FFDF4D','selected_tile_color':'#36A8FF','icon_color':'#FFFFFF','icon_opacity':0,'icon_color_opacity':0}
        self.texture_dir = tk.StringVar(value=self.settings.get('texture_directory', ''))
        self.config_dir = tk.StringVar(value=self.settings.get('config_directory', ''))
        self.texture_dir_locked = tk.BooleanVar(value=True)
        self.config_dir_locked = tk.BooleanVar(value=True)
        self._directory_drag_state = {}

        self._entries_store = {}
        self._entry_sources_store = {}
        self.editor_config_paths = set()
        self.config_documents = {}
        self.texture_views = {}
        # Keep recently used decoded textures across tab closes/reopens.
        self.texture_image_cache = OrderedDict()
        self.texture_image_cache_limit = 8
        self.texture_tab_headers = {}
        self.config_tab_headers = {}
        self.active_texture_path = None
        self.active_view = None
        self._selected_name_store = None
        self._tile_matches_store = []
        self._shared_tile_matches_store = []
        self.shared_tile_matches = []
        self.track_entry = tk.BooleanVar(value=bool(self.settings.get('track_entry', False)))
        self._syncing_entry_lists = False
        self.drag_start = None
        self.tile_clipboard = None
        self.move_preview = None
        self.move_preview_photo = None
        self._pending_zoom = None
        self._pending_zoom_event = None
        self._zoom_after_id = None
        self._zoom_save_after_id = None
        self._history_busy = False
        self._loading_view_settings = False
        self._entries_modified_store = False

        self.zoom = 0.75
        self.tile = tk.IntVar(value=50)
        self.grid_cols = tk.IntVar(value=20)
        self.grid_rows = tk.IntVar(value=20)
        self.grid_visible = tk.BooleanVar(value=True)
        self.section = tk.StringVar()
        self.texture = tk.StringVar()
        self.config_file = tk.StringVar()
        self.current_editor_config_path = None
        self.x = tk.IntVar(value=0)
        self.y = tk.IntVar(value=0)
        self.w = tk.IntVar(value=1)
        self.h = tk.IntVar(value=1)
        self.entry_x = tk.IntVar(value=0)
        self.entry_y = tk.IntVar(value=0)
        self.entry_w = tk.IntVar(value=1)
        self.entry_h = tk.IntVar(value=1)

        self._build_ui()
        self._install_tooltips()
        for variable in (self.tile, self.grid_cols, self.grid_rows, self.grid_visible):
            variable.trace_add('write', self._on_view_settings_changed)
        self.track_entry.trace_add('write', lambda *_args: self._save_settings())
        self.root.protocol('WM_DELETE_WINDOW', self._on_application_close)
        self.root.bind_all('<Control-c>', self._shortcut_copy_tiles, add='+')
        self.root.bind_all('<Control-C>', self._shortcut_copy_tiles, add='+')
        self.root.bind_all('<Control-x>', self._shortcut_cut_tiles, add='+')
        self.root.bind_all('<Control-X>', self._shortcut_cut_tiles, add='+')
        self.root.bind_all('<Control-v>', self._shortcut_paste_tiles, add='+')
        self.root.bind_all('<Control-V>', self._shortcut_paste_tiles, add='+')
        self.root.bind_all('<Control-z>', self._shortcut_undo, add='+')
        self.root.bind_all('<Control-Z>', self._shortcut_undo, add='+')
        self.root.bind_all('<Control-y>', self._shortcut_redo, add='+')
        self.root.bind_all('<Control-Y>', self._shortcut_redo, add='+')
        self.root.bind_all('<Control-w>', self._shortcut_close_tab, add='+')
        self.root.bind_all('<Control-W>', self._shortcut_close_tab, add='+')
        self.root.bind_all('<Escape>', self._cancel_text_input_or_move, add='+')
        self.root.bind_all('<Button-1>', self._cancel_text_input_on_outside_click, add='+')
        self._refresh_directory_lists()
        self._refresh_entry_list()
        self._restore_texture_tabs()

    @property
    def entries(self):
        return self.active_view.setdefault('entries', {}) if self.active_view else self._entries_store
    @entries.setter
    def entries(self, value):
        if self.active_view is not None: self.active_view['entries'] = value
        else: self._entries_store = value

    @property
    def entry_sources(self):
        return self.active_view.setdefault('entry_sources', {}) if self.active_view else self._entry_sources_store
    @entry_sources.setter
    def entry_sources(self, value):
        if self.active_view is not None: self.active_view['entry_sources'] = value
        else: self._entry_sources_store = value

    @property
    def selected_name(self):
        return self.active_view.get('selected_name') if self.active_view else self._selected_name_store
    @selected_name.setter
    def selected_name(self, value):
        if self.active_view is not None: self.active_view['selected_name'] = value
        else: self._selected_name_store = value

    @property
    def tile_matches(self):
        return self.active_view.setdefault('tile_matches', []) if self.active_view else self._tile_matches_store
    @tile_matches.setter
    def tile_matches(self, value):
        if self.active_view is not None: self.active_view['tile_matches'] = value
        else: self._tile_matches_store = value

    @property
    def _entries_modified(self):
        return self.active_view.get('entries_modified', False) if self.active_view else self._entries_modified_store
    @_entries_modified.setter
    def _entries_modified(self, value):
        if self.active_view is not None: self.active_view['entries_modified'] = bool(value)
        else: self._entries_modified_store = bool(value)

    def _valid_int(self, value, default, minimum, maximum):
        try:
            return max(minimum, min(maximum, int(value)))
        except (TypeError, ValueError):
            return default

    def _valid_float(self, value, default, minimum, maximum):
        try:
            return max(minimum, min(maximum, float(value)))
        except (TypeError, ValueError):
            return default

    def _restore_texture_tabs(self):
        saved_tabs = self.settings.get('open_texture_tabs', [])
        saved_config_tabs = self.settings.get('open_config_tabs', [])
        config_paths_to_restore = []
        self._restoring_tab_settings = {}
        self._restoring_tabs = True
        if isinstance(saved_tabs, list):
            for item in saved_tabs:
                if not isinstance(item, dict) or not item.get('path'):
                    continue
                path = Path(item['path'])
                if path.is_file():
                    key = str(path.resolve()).casefold()
                    self._restoring_tab_settings[key] = item
                    self.open_texture(path)
                    # Keep assigned configs open in Data as well as restoring
                    # their Editor-side entry data.
                    for field in ('config_path', 'current_editor_config_path'):
                        saved_config = item.get(field)
                        if saved_config:
                            config_paths_to_restore.append(saved_config)
                    config_path = Path(item['config_path']) if item.get('config_path') else None
                    if config_path and config_path.is_file() and 'entries' not in item:
                        self.import_config_paths(config_path, key)

        # Restore every previously open Data config tab, including unassigned
        # documents. Include assigned config paths for older settings files
        # that predate the explicit open_config_tabs list.
        if isinstance(saved_config_tabs, list):
            config_paths_to_restore.extend(saved_config_tabs)
        seen_config_paths = set()
        for saved_path in config_paths_to_restore:
            try:
                config_path = Path(saved_path).resolve()
                config_key = str(config_path).casefold()
                if config_key in seen_config_paths or not config_path.is_file():
                    continue
                seen_config_paths.add(config_key)
                self.open_config_document(config_path)
            except (OSError, TypeError, ValueError):
                continue

        self._restoring_tabs = False
        self._restoring_tab_settings = {}
        if self.texture_tabs.tabs():
            self.texture_tabs.select(self.texture_tabs.tabs()[0])
            key = self.texture_views_by_tab_index(0)
            if key:
                self._activate_texture(key)
        if self.config_tabs.tabs():
            self.config_tabs.select(self.config_tabs.tabs()[0])
            self._sync_file_tab_headers(self.config_tabs, self.config_tab_headers)
        elif hasattr(self, 'override_tabs') and self.override_tabs.tabs():
            self.override_tabs.select(self.override_tabs.tabs()[0])
            self._sync_file_tab_headers(self.override_tabs, self.override_tab_headers)

    def _apply_theme(self, theme):
        """Permanently apply and save the four editor color settings."""
        color_keys = ('grid_color', 'background_color',
                      'selected_entry_color', 'selected_tile_color')
        self._preview_theme_colors(theme)
        for key in color_keys:
            value = str(theme.get(key, self.settings.get(key, '#000000'))).strip()
            if re.fullmatch(r'#[0-9A-Fa-f]{6}', value):
                self.settings[key] = value.upper()
        self.settings['icon_color'] = str(theme.get('icon_color', '#FFFFFF')).upper()
        self.settings['icon_opacity'] = max(0, min(100, int(theme.get('icon_opacity', 0))))
        self.settings['icon_color_opacity'] = max(0, min(100, int(theme.get('icon_color_opacity', 0))))
        self._save_settings()

    def _apply_icon_color_filter(self, image, color, opacity, color_opacity=0):
        """Tint only the viewport image; never mutate the source used by DDS export."""
        if opacity <= 0:
            return image
        try:
            import colorsys
            rgb = tuple(int(color[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
            hue, saturation, brightness = colorsys.rgb_to_hsv(*rgb)
            source = image.convert('RGBA')
            alpha = source.getchannel('A')
            hsv = source.convert('RGB').convert('HSV')
            _h, _s, value = hsv.split()
            tint = Image.merge('HSV', (
                Image.new('L', source.size, round(hue * 255) % 256),
                Image.new('L', source.size, round(saturation * 255)),
                value.point(lambda channel: round(channel * brightness)),
            )).convert('RGB')
            solid = Image.new('RGB', source.size, tuple(round(channel * 255) for channel in rgb))
            tint = Image.blend(tint, solid, max(0.0, min(1.0, color_opacity / 100.0)))
            result = Image.blend(source.convert('RGB'), tint, max(0.0, min(1.0, opacity / 100.0)))
            result.putalpha(alpha)
            return result
        except Exception:
            return image

    def _refresh_viewport_filter(self, view, force=False):
        if not view or view.get('image') is None:
            return
        settings = view.get('settings', {})
        color = settings.get('icon_color', self.settings.get('icon_color', '#FFFFFF'))
        opacity = max(0, min(100, int(settings.get('icon_opacity', self.settings.get('icon_opacity', 0)))))
        color_opacity = max(0, min(100, int(settings.get('icon_color_opacity', self.settings.get('icon_color_opacity', 0)))))
        cache_key = (id(view['image']), color, opacity, color_opacity)
        if not force and view.get('display_filter_key') == cache_key and view.get('display_image') is not None:
            return
        view['display_image'] = self._apply_icon_color_filter(view['image'], color, opacity, color_opacity)
        view['display_filter_key'] = cache_key
        self._invalidate_render_cache(view)

    def _preview_theme_colors(self, theme):
        color_keys = ('grid_color', 'background_color', 'selected_entry_color',
                      'selected_tile_color', 'icon_color')
        colors = {}
        for key in color_keys:
            fallback = self.settings.get(key, '#FFFFFF' if key == 'icon_color' else '#000000')
            value = str(theme.get(key, fallback)).strip()
            colors[key] = value.upper() if re.fullmatch(r'#[0-9A-Fa-f]{6}', value) else fallback
        opacity = max(0, min(100, int(theme.get('icon_opacity', self.settings.get('icon_opacity', 0)))))
        color_opacity = max(0, min(100, int(theme.get('icon_color_opacity', self.settings.get('icon_color_opacity', 0)))))
        for view in self.texture_views.values():
            for key in color_keys:
                view['settings'][key] = colors[key]
            view['settings']['icon_opacity'] = opacity
            view['settings']['icon_color_opacity'] = color_opacity
            canvas = view['canvas']
            if not getattr(canvas, 'is_opengl_view', False):
                canvas.configure(background=colors['background_color'])
                for item in view.get('grid_vertical_items', []) + view.get('grid_horizontal_items', []):
                    canvas.itemconfigure(item, fill=colors['grid_color'])
            self._refresh_viewport_filter(view)
        if self.active_view:
            self.redraw()
            self.update_selection_rect()

    def open_theme_dialog(self):
        import colorsys
        from PIL import Image, ImageTk

        keys = (
            ('grid_color', 'Grid color'),
            ('background_color', 'Background color'),
            ('selected_entry_color', 'Selected entry color'),
            ('selected_tile_color', 'Selected tile color'),
            ('icon_color', 'Icon color'),
        )
        defaults = {'grid_color': '#9D9D9D', 'background_color': '#F2F2F2',
                    'selected_entry_color': '#FFDF4D', 'selected_tile_color': '#36A8FF', 'icon_color': '#FFFFFF'}
        draft = {key: self.settings.get(key, defaults[key]) for key, _label in keys}
        draft['icon_opacity'] = int(self.settings.get('icon_opacity', 0))
        draft['icon_color_opacity'] = int(self.settings.get('icon_color_opacity', 0))
        states = {}
        image_refs = {}

        dialog = tk.Toplevel(self.root)
        dialog.title('Theme')
        dialog.transient(self.root)
        dialog.resizable(False, False)

        outer = ttk.Frame(dialog, padding=12)
        outer.pack(fill='both', expand=True)
        body = ttk.Frame(outer)
        body.pack(fill='both', expand=True)

        selector_panel = ttk.Frame(body)
        selector_panel.pack(side='left', fill='y', padx=(0, 12))
        property_panel = ttk.Frame(selector_panel)
        property_panel.pack(fill='x', pady=(0, 8))
        selected_key = tk.StringVar(value=keys[0][0])
        property_buttons = {}
        for key, label in keys:
            button = ttk.Radiobutton(
                property_panel, text=label, value=key, variable=selected_key,
                command=lambda color_key=key: select_property(color_key))
            button.pack(anchor='w', fill='x', pady=2)
            property_buttons[key] = button

        hex_row = ttk.Frame(selector_panel)
        hex_row.pack(fill='x', pady=(0, 7))
        hex_var = tk.StringVar()
        hex_entry = ttk.Entry(hex_row, textvariable=hex_var, width=10)
        hex_entry.pack(side='left', anchor='w')
        sliders_row = ttk.Frame(hex_row)
        sliders_row.pack(side='left', padx=(8, 0), fill='x', expand=True)
        transparency_var = tk.DoubleVar(value=100 - draft['icon_opacity'])
        transparency_group = ttk.Frame(sliders_row)
        transparency_group.pack(side='left', fill='x', expand=True, padx=(0, 6))
        ttk.Label(transparency_group, text='Transparency').pack(anchor='w')
        transparency_scale = ttk.Scale(transparency_group, from_=0, to=100, variable=transparency_var,
                                       command=lambda value: change_opacity(value))
        transparency_scale.pack(fill='x')
        color_opacity_var = tk.DoubleVar(value=draft['icon_color_opacity'])
        color_opacity_group = ttk.Frame(sliders_row)
        color_opacity_group.pack(side='left', fill='x', expand=True)
        ttk.Label(color_opacity_group, text='Opacity').pack(anchor='w')
        color_opacity_scale = ttk.Scale(color_opacity_group, from_=0, to=100, variable=color_opacity_var,
                                        command=lambda value: change_color_opacity(value))
        color_opacity_scale.pack(fill='x')

        picker_panel = ttk.Frame(selector_panel)
        picker_panel.pack(fill='x')
        picker_row = ttk.Frame(picker_panel)
        picker_row.pack(anchor='w')
        sv_canvas = tk.Canvas(picker_row, width=256, height=180, highlightthickness=1,
                              highlightbackground='#777777', cursor='crosshair')
        sv_canvas.pack(side='left')
        hue_canvas = tk.Canvas(picker_row, width=18, height=180, highlightthickness=1,
                               highlightbackground='#777777', cursor='hand2')
        hue_canvas.pack(side='left', padx=(2, 0))

        preset_panel = ttk.Frame(body)
        preset_panel.pack(side='left', fill='y')
        preset_toolbar = ttk.Frame(preset_panel)
        preset_toolbar.pack(side='top', fill='x', pady=(0, 6))
        preset_list = tk.Listbox(preset_panel, width=22, height=14, exportselection=False)
        preset_list.pack(side='top', fill='both', expand=True)
        presets = self.settings.setdefault('theme_presets', {})
        presets[DEFAULT_THEME_PRESET] = {'grid_color':'#9D9D9D','background_color':'#F2F2F2','selected_entry_color':'#FFDF4D','selected_tile_color':'#36A8FF','icon_color':'#FFFFFF','icon_opacity':0,'icon_color_opacity':0}
        for name in sorted((n for n in presets if n != DEFAULT_THEME_PRESET), key=str.casefold):
            preset_list.insert('end', name)
        preset_list.insert('end', DEFAULT_THEME_PRESET)

        def current_key():
            return selected_key.get()

        def color_from_state(state):
            red, green, blue = colorsys.hsv_to_rgb(
                state['hue'], state['saturation'], state['value'])
            return '#%02X%02X%02X' % tuple(round(channel * 255) for channel in (red, green, blue))

        def draw_hue_slider():
            hue_image = Image.new('RGB', (18, 180))
            pixels = hue_image.load()
            for y_pos in range(180):
                rgb = colorsys.hsv_to_rgb((179 - y_pos) / 180, 1.0, 1.0)
                color = tuple(round(channel * 255) for channel in rgb)
                for x_pos in range(18):
                    pixels[x_pos, y_pos] = color
            photo = ImageTk.PhotoImage(hue_image)
            image_refs['hue'] = photo
            hue_canvas.delete('all')
            hue_canvas.create_image(0, 0, image=photo, anchor='nw')
            hue_canvas.create_rectangle(0, 0, 18, 180, outline='#777777')

        def draw_sv_box():
            hue = states[current_key()]['hue']
            pure = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
            sv_image = Image.new('RGB', (256, 180))
            pixels = sv_image.load()
            for y_pos in range(180):
                value = 1.0 - y_pos / 179
                for x_pos in range(256):
                    saturation = x_pos / 255
                    rgb = tuple((1.0 - saturation) + saturation * channel for channel in pure)
                    pixels[x_pos, y_pos] = tuple(round(channel * value * 255) for channel in rgb)
            photo = ImageTk.PhotoImage(sv_image)
            image_refs['sv'] = photo
            sv_canvas.delete('all')
            sv_canvas.create_image(0, 0, image=photo, anchor='nw')
            sv_canvas.create_rectangle(0, 0, 256, 180, outline='#777777')
            state = states[current_key()]
            marker_x = state['saturation'] * 255
            marker_y = (1.0 - state['value']) * 179
            sv_canvas.create_oval(marker_x - 5, marker_y - 5, marker_x + 5, marker_y + 5,
                                  outline='black', width=2)
            sv_canvas.create_oval(marker_x - 4, marker_y - 4, marker_x + 4, marker_y + 4,
                                  outline='white', width=1)
            hue_y = (1.0 - state['hue']) * 179
            hue_canvas.delete('marker')
            hue_canvas.create_line(0, hue_y, 18, hue_y, fill='white', width=3, tags='marker')
            hue_canvas.create_line(0, hue_y, 18, hue_y, fill='black', width=1, tags='marker')

        def update_selected_color(update_app=True):
            key = current_key()
            color = color_from_state(states[key])
            draft[key] = color
            hex_var.set(color)
            draw_sv_box()
            if update_app:
                self._preview_theme_colors(draft)

        def set_color_from_hex(color_key, value):
            rgb = tuple(int(value[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
            hue, saturation, brightness = colorsys.rgb_to_hsv(*rgb)
            old_hue = states.get(color_key, {}).get('hue', 0.0)
            # Preserve the last useful hue when the selected color is neutral.
            states[color_key] = {
                'hue': hue if saturation > 1e-6 else old_hue,
                'saturation': saturation,
                'value': brightness,
            }
            draft[color_key] = value.upper()

        def select_property(color_key):
            hex_var.set(draft[color_key])
            transparency_scale.state(['!disabled'] if color_key == 'icon_color' else ['disabled'])
            color_opacity_scale.state(['!disabled'] if color_key == 'icon_color' else ['disabled'])
            draw_sv_box()

        def change_opacity(value):
            if current_key() == 'icon_color':
                draft['icon_opacity'] = 100 - max(0, min(100, round(float(value))))
                self._preview_theme_colors(draft)

        def change_color_opacity(value):
            if current_key() == 'icon_color':
                draft['icon_color_opacity'] = max(0, min(100, round(float(value))))
                self._preview_theme_colors(draft)

        def change_sv(event):
            state = states[current_key()]
            state['saturation'] = max(0.0, min(1.0, event.x / 255.0))
            state['value'] = 1.0 - max(0.0, min(1.0, event.y / 179.0))
            update_selected_color()

        def change_hue(event):
            states[current_key()]['hue'] = 1.0 - max(0.0, min(1.0, event.y / 179.0))
            update_selected_color()

        def parse_hex(_event=None):
            value = hex_var.get().strip()
            if not value.startswith('#'):
                value = '#' + value
            if not re.fullmatch(r'#[0-9A-Fa-f]{6}', value):
                hex_entry.configure(foreground='#CC3333')
                return
            hex_entry.configure(foreground='')
            set_color_from_hex(current_key(), value)
            hex_var.set(value.upper())
            draw_sv_box()
            self._preview_theme_colors(draft)

        def apply_preset(_event=None):
            selected = preset_list.curselection()
            if not selected:
                return
            name = preset_list.get(selected[0])
            preset = self.settings.get('theme_presets', {}).get(name, {})
            for key, _label in keys:
                value = preset.get(key, defaults[key])
                if re.fullmatch(r'#[0-9A-Fa-f]{6}', str(value or '')):
                    set_color_from_hex(key, value)
            draft['icon_opacity'] = max(0, min(100, int(preset.get('icon_opacity', 0))))
            transparency_var.set(100 - draft['icon_opacity'])
            draft['icon_color_opacity'] = max(0, min(100, int(preset.get('icon_color_opacity', 0))))
            color_opacity_var.set(draft['icon_color_opacity'])
            hex_var.set(draft[current_key()])
            draw_sv_box()
            self._preview_theme_colors(draft)

        def delete_preset():
            selected = preset_list.curselection()
            if not selected:
                messagebox.showinfo('No preset selected', 'Select a preset to delete.', parent=dialog)
                return
            name = preset_list.get(selected[0])
            if name == DEFAULT_THEME_PRESET:
                return
            if not messagebox.askyesno('Delete preset', f'Delete the preset "{name}"?', parent=dialog):
                return
            self.settings.get('theme_presets', {}).pop(name, None)
            self._save_settings()
            preset_list.delete(selected[0])

        def save_preset():
            name_dialog = tk.Toplevel(dialog)
            name_dialog.title('Save preset')
            name_dialog.transient(dialog)
            name_dialog.resizable(False, False)
            name_dialog.grab_set()
            content = ttk.Frame(name_dialog, padding=12)
            content.pack(fill='both', expand=True)
            ttk.Label(content, text='Preset name:').pack(anchor='w')
            name_var = tk.StringVar()
            name_entry = ttk.Entry(content, textvariable=name_var, width=36)
            name_entry.pack(fill='x', pady=(5, 12))
            buttons = ttk.Frame(content)
            buttons.pack(anchor='center')

            def save():
                name = name_var.get().strip()
                if name == DEFAULT_THEME_PRESET:
                    messagebox.showwarning('Reserved preset name', 'That name is reserved for the built-in Default preset.', parent=name_dialog)
                    return
                if not name:
                    messagebox.showwarning('Preset name required', 'Enter a name for the preset.', parent=name_dialog)
                    return
                self.settings.setdefault('theme_presets', {})[name] = dict(draft)
                self._save_settings()
                names = list(preset_list.get(0, 'end'))
                if name not in names:
                    preset_list.insert('end', name)
                # Keep the immutable Default preset at the very bottom.
                current_names = list(preset_list.get(0, 'end'))
                if DEFAULT_THEME_PRESET in current_names:
                    preset_list.delete(current_names.index(DEFAULT_THEME_PRESET))
                    preset_list.insert('end', DEFAULT_THEME_PRESET)
                index = list(preset_list.get(0, 'end')).index(name)
                preset_list.selection_clear(0, 'end')
                preset_list.selection_set(index)
                preset_list.see(index)
                name_dialog.destroy()

            ttk.Button(buttons, text='Cancel', command=name_dialog.destroy).pack(side='left', padx=6)
            ttk.Button(buttons, text='Save', command=save).pack(side='left', padx=6)
            self._center_dialog(name_dialog)
            name_entry.focus_set()
            name_dialog.bind('<Return>', lambda _event: save())
            name_dialog.bind('<Escape>', lambda _event: name_dialog.destroy())

        ttk.Button(preset_toolbar, text='Save', command=save_preset).pack(side='left', padx=(0, 4))
        ttk.Button(preset_toolbar, text='Delete', command=delete_preset).pack(side='left', padx=4)

        for key, _label in keys:
            rgb = tuple(int(draft[key][i:i + 2], 16) / 255.0 for i in (1, 3, 5))
            hue, saturation, brightness = colorsys.rgb_to_hsv(*rgb)
            states[key] = {'hue': hue, 'saturation': saturation, 'value': brightness}

        draw_hue_slider()
        sv_canvas.bind('<Button-1>', change_sv)
        sv_canvas.bind('<B1-Motion>', change_sv)
        hue_canvas.bind('<Button-1>', change_hue)
        hue_canvas.bind('<B1-Motion>', change_hue)
        hex_entry.bind('<Return>', parse_hex)
        hex_entry.bind('<FocusOut>', parse_hex)
        preset_list.bind('<<ListboxSelect>>', apply_preset)
        select_property(current_key())

        def close_theme():
            self._apply_theme(draft)
            dialog.destroy()

        dialog.bind('<Escape>', lambda _event: close_theme())
        dialog.protocol('WM_DELETE_WINDOW', close_theme)
        dialog.update_idletasks()
        self._center_dialog(dialog)
        dialog.grab_set()

    def _schedule_zoom_settings_save(self):
        """Debounce persistence while the user is rapidly zooming."""
        if self._zoom_save_after_id is not None:
            try:
                self.root.after_cancel(self._zoom_save_after_id)
            except tk.TclError:
                pass
        self._zoom_save_after_id = self.root.after(250, self._flush_zoom_settings_save)

    def _flush_zoom_settings_save(self):
        self._zoom_save_after_id = None
        if not self.active_view:
            return
        self._save_active_view_settings()
        self._save_settings()

    def _on_application_close(self):
        config_dirty_docs = [doc for doc in self.config_documents.values()
                             if doc['editor'].edit_modified()]
        if config_dirty_docs:
            answer = messagebox.askyesnocancel(
                'Unsaved config edits',
                f'{len(config_dirty_docs)} config tab(s) have unsaved text changes. Save them before exiting?\n\n'
                'Yes = Save, No = Discard, Cancel = Stay in the application.')
            if answer is None:
                return
            if answer:
                for doc in config_dirty_docs:
                    self._select_config_document(doc)
                    self.save_active_config()
                    if doc['editor'].edit_modified():
                        return
        editor_dirty = any(view.get('entries_modified', False) or view.get('image_modified', False)
                           for view in self.texture_views.values())
        if editor_dirty and not messagebox.askyesno(
                'Exit GAMMA Icon Studio?',
                'One or more Editor tabs have unsaved texture or configured-entry changes. Exit and discard them?'):
            return
        if self._zoom_save_after_id is not None:
            try:
                self.root.after_cancel(self._zoom_save_after_id)
            except tk.TclError:
                pass
            self._zoom_save_after_id = None
        self._save_active_view_settings()
        self._save_settings()
        self.root.destroy()

    def _on_view_settings_changed(self, *_):
        """Persist and redraw when the active texture's grid settings change."""
        if self._loading_view_settings or not self.active_view:
            return

        settings = self.active_view['settings']
        settings.update({
            'tile_size': self._valid_int(self.tile.get(), 50, 1, 512),
            'columns': self._valid_int(self.grid_cols.get(), 20, 1, 200),
            'rows': self._valid_int(self.grid_rows.get(), 20, 1, 200),
            'show_grid': bool(self.grid_visible.get()),
            'zoom': self.zoom,
        })
        self._save_settings()
        self.redraw()

    def _load_settings(self):
        try:
            data = json.loads(self.settings_path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_settings(self):
        data = {
            'texture_directory': self.texture_dir.get().strip(),
            'config_directory': self.config_dir.get().strip(),
            'texconv_path': self.settings.get('texconv_path', ''),
            'grid_color': self.settings.get('grid_color', '#9D9D9D'),
            'background_color': self.settings.get('background_color', '#F2F2F2'),
            'selected_entry_color': self.settings.get('selected_entry_color', '#FFDF4D'),
            'selected_tile_color': self.settings.get('selected_tile_color', '#36A8FF'),
            'icon_color': self.settings.get('icon_color', '#FFFFFF'),
            'icon_opacity': self.settings.get('icon_opacity', 0),
            'icon_color_opacity': self.settings.get('icon_color_opacity', 0),
            'theme_presets': self.settings.get('theme_presets', {}),
            'track_entry': bool(self.track_entry.get()),
            'open_config_tabs': [
                str(doc['path'].resolve())
                for doc in self.config_documents.values()
            ],
            'open_texture_tabs': [
                {
                    'path': str(view['path']),
                    'tile_size': view['settings']['tile_size'],
                    'columns': view['settings']['columns'],
                    'rows': view['settings']['rows'],
                    'show_grid': view['settings']['show_grid'],
                    'zoom': view['settings']['zoom'],
                    'config_path': str(view['config_path']) if view.get('config_path') else None,
                    'current_editor_config_path': str(view['current_editor_config_path']) if view.get('current_editor_config_path') else None,
                    'entries': view.get('entries', {}),
                    'entry_sources': {name: sorted(sources) for name, sources in view.get('entry_sources', {}).items()},
                    'selected_name': view.get('selected_name'),
                    'selection': list(view.get('selection', (0, 0, 1, 1))),
                    'entry_fields': view.get('entry_fields', {'name': '', 'x': 0, 'y': 0, 'w': 1, 'h': 1}),
                    'entries_modified': bool(view.get('entries_modified', False)),
                }
                for view in self.texture_views.values()
            ],
        }
        try:
            self.settings_path.write_text(json.dumps(data, indent=4) + '\n', encoding='utf-8')
            self.settings = data
        except OSError as exc:
            messagebox.showerror('Could not save settings', str(exc))

    def _load_ui_icon(self, filename, size=20):
        """Load a local PNG icon and retain its Tk image reference."""
        if not hasattr(self, '_ui_icon_images'):
            self._ui_icon_images = {}
        if filename in self._ui_icon_images:
            return self._ui_icon_images[filename]
        icon_path = Path(r'E:\STALKER GAMMA\_tools\CairoSVG\_myicons') / filename
        try:
            if Image is not None and ImageTk is not None:
                with Image.open(icon_path) as source:
                    rendered = source.convert('RGBA')
                    rendered.thumbnail((size, size), Image.Resampling.LANCZOS)
                    icon = ImageTk.PhotoImage(rendered, master=self.root)
            else:
                icon = tk.PhotoImage(master=self.root, file=str(icon_path))
                largest = max(icon.width(), icon.height())
                if largest > size:
                    factor = max(1, (largest + size - 1) // size)
                    icon = icon.subsample(factor, factor)
            self._ui_icon_images[filename] = icon
            return icon
        except (OSError, tk.TclError) as exc:
            self._append_log(f'Could not load icon {filename}: {exc}')
            return None

    def _append_log(self, message):
        """Append a timestamped application event to the collapsible log."""
        text = str(message).strip()
        if not text or not hasattr(self, 'log_text'):
            return
        try:
            self.log_text.configure(state='normal')
            self.log_text.insert('end', f'[{time.strftime("%H:%M:%S")}] {text}\n')
            self.log_text.see('end')
            self.log_text.configure(state='disabled')
        except tk.TclError:
            pass

    def _set_status(self, message):
        """Update the status bar and retain the same event in the log."""
        self.status.configure(text=message)
        self._append_log(message)

    def _toggle_log(self):
        self.log_expanded = not self.log_expanded
        if self.log_expanded:
            self.log_body.pack(fill='both', expand=False, padx=4, pady=(0, 4))
            icon = self._load_ui_icon('chevrons-down.png', 18)
            self.log_toggle.configure(image=icon, text='' if icon else '⌄')
            self.log_toggle._tooltip_text = 'Collapse log'
        else:
            self.log_body.pack_forget()
            icon = self._load_ui_icon('chevrons-up.png', 18)
            self.log_toggle.configure(image=icon, text='' if icon else '⌃')
            self.log_toggle._tooltip_text = 'Expand log'

    def _install_tooltips(self):
        """Install one delayed tooltip handler for every ttk button and menu button."""
        self._tooltip_delay_ms = 1500
        self._tooltip_after_ids = {}
        self._tooltip_window = None
        for widget_class in ('TButton', 'TMenubutton'):
            self.root.bind_class(widget_class, '<Enter>', self._on_tooltip_enter, add='+')
            self.root.bind_class(widget_class, '<Leave>', self._on_tooltip_leave, add='+')
            self.root.bind_class(widget_class, '<ButtonPress>', self._on_tooltip_leave, add='+')

    def _on_tooltip_enter(self, event):
        widget = event.widget
        tooltip = getattr(widget, '_tooltip_text', '')
        if not tooltip:
            try:
                tooltip = widget.cget('text')
            except tk.TclError:
                tooltip = ''
        tooltip = str(tooltip).strip()
        if not tooltip or tooltip == '×':
            return
        self._on_tooltip_leave(event)
        try:
            after_id = self.root.after(
                self._tooltip_delay_ms,
                lambda w=widget, t=tooltip, x=event.x_root, y=event.y_root:
                    self._show_tooltip(w, t, x, y))
            self._tooltip_after_ids[widget] = after_id
        except tk.TclError:
            pass

    def _on_tooltip_leave(self, event):
        widget = event.widget
        after_id = self._tooltip_after_ids.pop(widget, None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except tk.TclError:
                pass
        self._hide_tooltip()

    def _show_tooltip(self, widget, tooltip, x, y):
        self._tooltip_after_ids.pop(widget, None)
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return
            self._hide_tooltip()
            window = tk.Toplevel(self.root)
            window.wm_overrideredirect(True)
            window.attributes('-topmost', True)
            label = tk.Label(
                window, text=tooltip, justify='left',
                background='#FFF9D9', foreground='#202020',
                relief='solid', borderwidth=1,
                font=('Segoe UI', 9), padx=6, pady=3)
            label.pack()
            window.geometry(f'+{x + 14}+{y + 18}')
            self._tooltip_window = window
        except tk.TclError:
            self._hide_tooltip()

    def _hide_tooltip(self):
        window = getattr(self, '_tooltip_window', None)
        self._tooltip_window = None
        if window is not None:
            try:
                window.destroy()
            except tk.TclError:
                pass

    def _build_ui(self):
        # Reserve a dedicated footer row before the expanding notebook. Packing
        # the expanding notebook first can consume the footer's space on Tk.
        self.footer = ttk.Frame(self.root)
        self.footer.pack(fill='x', side='bottom')

        status_text = ('Ready — OpenGL GPU viewport' if OPENGL_AVAILABLE else
                       'Ready — Tk Canvas fallback; install PyOpenGL for GPU rendering')
        self.status = ttk.Label(
            self.footer, text=status_text, relief='sunken', anchor='w', padding=4)
        self.status.pack(fill='x', side='bottom')

        self.log_expanded = False
        self.log_frame = ttk.Frame(self.footer)
        self.log_header = ttk.Frame(self.log_frame)
        self.log_header.pack(fill='x')
        initial_log_icon = self._load_ui_icon('chevrons-up.png', 18)
        self.log_toggle = ttk.Button(
            self.log_header, text='' if initial_log_icon else '⌃',
            image=initial_log_icon, width=3, command=self._toggle_log,
            takefocus=False)
        self.log_toggle.pack(side='left', padx=4, pady=1)
        self.log_toggle._tooltip_text = 'Expand log'
        self.log_body = ttk.Frame(self.log_frame)
        self.log_text = tk.Text(
            self.log_body, height=10, wrap='word', state='disabled',
            font=('Consolas', 9), padx=6, pady=4)
        self.log_scroll = ttk.Scrollbar(
            self.log_body, orient='vertical', command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=self.log_scroll.set)
        self.log_text.pack(side='left', fill='both', expand=True)
        self.log_scroll.pack(side='right', fill='y')
        self.log_frame.pack(fill='x', side='top')
        self._append_log(status_text)

        style = ttk.Style(self.root)
        style.layout('Hidden.TNotebook', [('Notebook.client', {'sticky': 'nswe'})])
        style.layout('Hidden.TNotebook.Tab', [])
        style.layout('MainHidden.TNotebook', [('Notebook.client', {'sticky': 'nswe'})])
        style.layout('MainHidden.TNotebook.Tab', [])
        navigation = ttk.Frame(self.root)
        navigation.pack(fill='both', expand=True, padx=8, pady=8)

        # A dedicated tab strip keeps File, Editor, and Data aligned together.
        # The native notebook tabs are hidden below and driven by these controls.
        self.main_tab_bar = ttk.Frame(navigation)
        self.main_tab_bar.pack(fill='x', side='top')
        self.file_menu_button = ttk.Menubutton(
            self.main_tab_bar, text='File ▾', style='TNotebook.Tab', direction='below')
        self.file_menu_button._tooltip_text = 'Open textures and export files'
        self.file_menu = tk.Menu(self.file_menu_button, tearoff=False)
        self.file_menu.add_command(label='Open texture...', command=self.open_texture_dialog)
        self.file_menu.add_command(
            label='Open texture and assign config file...',
            command=self.open_texture_and_assign_config)
        self.file_menu.add_separator()
        self.file_menu.add_command(label='Export texture...', command=self.export_dds_dialog)
        self.file_menu.add_command(
            label='Export loaded config files...', command=self.export_configs)
        self.file_menu_button.configure(menu=self.file_menu)

        self.file_menu_button.pack(side='left', padx=(0, 3), pady=(1, 0))

        self.main_tabs = ttk.Notebook(navigation, style='MainHidden.TNotebook')
        self.main_tabs.pack(fill='both', expand=True)
        self.editor_page = ttk.Frame(self.main_tabs)
        self.data_page = ttk.Frame(self.main_tabs)
        self.main_tabs.add(self.editor_page, text='Editor')
        self.main_tabs.add(self.data_page, text='Data')

        self.editor_tab_button = ttk.Button(
            self.main_tab_bar, text='Editor', style='TNotebook.Tab',
            command=lambda: self._select_main_tab(self.editor_page))
        self.data_tab_button = ttk.Button(
            self.main_tab_bar, text='Data', style='TNotebook.Tab',
            command=lambda: self._select_main_tab(self.data_page))
        self.editor_tab_button.pack(side='left', padx=(0, 2), pady=(1, 0))
        self.data_tab_button.pack(side='left', padx=(0, 2), pady=(1, 0))
        self.editor_tab_button._tooltip_text = 'Editor workspace'
        self.data_tab_button._tooltip_text = 'Data and config files'
        self.main_tabs.bind('<<NotebookTabChanged>>', self._on_main_tab_changed)

        self._build_editor_page()
        self._build_data_page()
        self._on_main_tab_changed()

    def _select_main_tab(self, page):
        self.main_tabs.select(page)
        self._on_main_tab_changed()

    def _on_main_tab_changed(self, _event=None):
        selected = self.main_tabs.select()
        for button, page in ((self.editor_tab_button, self.editor_page),
                             (self.data_tab_button, self.data_page)):
            if selected == str(page):
                button.state(['selected'])
            else:
                button.state(['!selected'])

    def _build_editor_page(self):
        editor_layout = ttk.Frame(self.editor_page)
        editor_layout.pack(fill='both', expand=True)
        self.editor_command_bar = ttk.Frame(editor_layout)
        self.editor_command_bar.pack(side='left', fill='y', padx=(0, 4), pady=4)
        self.sidebar_icon_buttons = []
        sidebar_actions = (
            ('clipboard-copy.png', self.copy_selected_tiles, 'Copy selected tiles'),
            ('clipboard-paste.png', self.paste_tiles, 'Paste tiles'),
            ('scissors-line-dashed.png', self.cut_selected_tiles, 'Cut selected tiles'),
            ('move.png', self.begin_move_tiles, 'Move selected tiles'),
            ('undo.png', self.undo, 'Undo'),
            ('redo.png', self.redo, 'Redo'),
        )
        for icon_name, command, tooltip in sidebar_actions:
            icon = self._load_ui_icon(icon_name, 18)
            button = ttk.Button(
                self.editor_command_bar, image=icon, text='' if icon else tooltip[:1],
                command=command, width=3, takefocus=False)
            button.pack(fill='x', pady=1)
            button._toolbar_icon = icon
            button._tooltip_text = tooltip
            self.sidebar_icon_buttons.append(button)

        top_and_body = ttk.Frame(editor_layout)
        top_and_body.pack(side='left', fill='both', expand=True)

        body = ttk.Panedwindow(top_and_body, orient='horizontal')
        body.pack(fill='both', expand=True, padx=8, pady=(0, 8))
        left = ttk.Frame(body, padding=5)
        right = ttk.Frame(body, padding=8, width=500)
        body.add(left, weight=4)
        body.add(right, weight=2)

        # Keep the normal texture tabs and their close buttons in a dedicated
        # strip. The chevron dropdown is a separate control at the far right.
        texture_tab_bar = ttk.Frame(left)
        texture_tab_bar.pack(fill='x', pady=(0, 3))
        self.texture_tab_menu = tk.Menu(texture_tab_bar, tearoff=False)
        tab_icon = self._load_ui_icon('chevrons-right.png', 18)
        self.texture_tab_selector = ttk.Button(
            texture_tab_bar, text='', image=tab_icon,
            command=self._show_texture_tab_menu, takefocus=False)
        self.texture_tab_selector._toolbar_icon = tab_icon
        self.texture_tab_selector._tooltip_text = 'Select an open texture tab'
        self.texture_tab_selector.pack(side='right', padx=(4, 0))

        # Clip the visible tab headers to the space left of the selector.
        # Additional tabs remain available through the chevron menu.
        self.texture_tab_canvas = tk.Canvas(
            texture_tab_bar, height=30, highlightthickness=0, bd=0,
            xscrollincrement=24)
        self.texture_tab_canvas.pack(side='left', fill='x', expand=True)
        self.texture_tab_header_bar = ttk.Frame(self.texture_tab_canvas)
        self.texture_tab_window_id = self.texture_tab_canvas.create_window(
            (0, 0), window=self.texture_tab_header_bar, anchor='nw')
        self.texture_tab_header_bar.bind(
            '<Configure>',
            lambda _event: self._update_tab_scrollregion(
                self.texture_tab_canvas, self.texture_tab_headers))
        self.texture_tab_canvas.bind(
            '<Configure>',
            lambda _event: self._update_tab_scrollregion(
                self.texture_tab_canvas, self.texture_tab_headers))
        # Bind globally so wheel input also works over the embedded tab buttons.
        # The handler checks the pointer location and ignores the rest of the UI.
        self.root.bind_all('<MouseWheel>', self._on_texture_tab_mousewheel, add='+')
        self.root.bind_all('<Button-4>', self._on_texture_tab_mousewheel, add='+')
        self.root.bind_all('<Button-5>', self._on_texture_tab_mousewheel, add='+')

        self.texture_tabs = ttk.Notebook(left, style='Hidden.TNotebook')
        self.texture_tabs.pack(fill='both', expand=True)
        self.texture_tabs.bind('<<NotebookTabChanged>>', self.on_texture_tab_changed)

        right.columnconfigure(0, weight=3, uniform='editor_diagnostics')
        right.columnconfigure(1, weight=3, uniform='editor_diagnostics')
        right.rowconfigure(2, weight=1)

        # File information spans the full workspace, ending at the diagnostics
        # column's right edge without overlapping its controls below.
        definition_frame = ttk.Frame(right)
        definition_frame.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 6))
        definition_frame.columnconfigure(0, weight=1)
        ttk.Label(definition_frame, text='Icon definition',
                  font=('Segoe UI', 12, 'bold')).grid(
            row=0, column=0, sticky='w', pady=(0, 5))
        ttk.Label(definition_frame, text='Texture file').grid(
            row=1, column=0, sticky='w')
        ttk.Entry(definition_frame, textvariable=self.texture, state='disabled',
                  width=50).grid(row=2, column=0, sticky='ew', pady=(2, 4))
        ttk.Label(definition_frame, text='Config file').grid(
            row=3, column=0, sticky='w')
        ttk.Entry(definition_frame, textvariable=self.config_file, state='disabled',
                  width=50).grid(row=4, column=0, sticky='ew', pady=(2, 5))
        ttk.Separator(definition_frame).grid(
            row=5, column=0, sticky='ew', pady=2)

        editor_workspace = ttk.Frame(right)
        editor_workspace.grid(row=1, column=0, columnspan=2, sticky='nsew', pady=(2, 4))
        # Keep the coordinate controls at their natural width. The diagnostics
        # column receives the remaining space and sits immediately beside them.
        editor_workspace.columnconfigure(0, weight=0)
        editor_workspace.columnconfigure(1, weight=1)
        editor_workspace.rowconfigure(0, weight=0)
        editor_workspace.rowconfigure(1, weight=0)
        editor_workspace.rowconfigure(2, weight=0)

        controls_frame = ttk.Frame(editor_workspace)
        controls_frame.grid(row=0, column=0, sticky='nsew', padx=(0, 6))
        controls_frame.columnconfigure(0, weight=1)

        coordinate_column = ttk.Frame(controls_frame)
        coordinate_column.grid(row=0, column=0, sticky='nw')
        ttk.Label(coordinate_column, text='Selected grid coordinates').pack(
            anchor='w', pady=(0, 5))
        coords = ttk.Frame(coordinate_column)
        coords.pack(anchor='w')
        for label, var, col in [('X', self.x, 0), ('Y', self.y, 1),
                                ('Width', self.w, 2), ('Height', self.h, 3)]:
            cell = ttk.Frame(coords)
            cell.grid(row=0, column=col, padx=(0, 4), sticky='w')
            ttk.Label(cell, text=label).pack(anchor='w')
            ttk.Spinbox(cell, from_=0, to=99999, width=4, textvariable=var,
                        command=self.update_selection_from_fields).pack(anchor='w')
        for var in (self.x, self.y, self.w, self.h):
            var.trace_add('write', lambda *_: self.update_selection_from_fields())

        ttk.Label(coordinate_column, text='Entry grid coordinates').pack(
            anchor='w', pady=(9, 5))
        entry_coords = ttk.Frame(coordinate_column)
        entry_coords.pack(anchor='w')
        for label, var, col in [('X', self.entry_x, 0), ('Y', self.entry_y, 1),
                                ('Width', self.entry_w, 2), ('Height', self.entry_h, 3)]:
            cell = ttk.Frame(entry_coords)
            cell.grid(row=0, column=col, padx=(0, 4), sticky='w')
            ttk.Label(cell, text=label).pack(anchor='w')
            ttk.Label(cell, textvariable=var, width=4, relief='sunken',
                      anchor='center').pack(anchor='w')

        settings_heading = ttk.Label(
            editor_workspace, text='Entry settings',
            font=('Segoe UI', 10, 'bold'))
        settings_heading.grid(row=1, column=0, columnspan=2, sticky='w',
                              pady=(5, 3))

        entry_actions = ttk.Frame(editor_workspace)
        entry_actions.grid(row=2, column=0, columnspan=2, sticky='ew',
                           pady=(7, 0))
        entry_actions.columnconfigure(0, weight=0)
        entry_actions.columnconfigure(1, weight=1)
        entry_actions.columnconfigure(2, weight=3)
        entry_actions.columnconfigure(3, weight=1)
        entry_actions.columnconfigure(4, weight=1)
        entry_actions.columnconfigure(5, weight=1)
        ttk.Label(entry_actions, text='Name').grid(
            row=0, column=0, sticky='w', padx=(0, 4))
        ttk.Entry(entry_actions, textvariable=self.section, width=18).grid(
            row=0, column=1, sticky='ew', padx=(0, 6))
        ttk.Button(
            entry_actions, text='Transfer selected coordinates',
            command=self.match_selected_entry_to_grid
        ).grid(row=0, column=2, sticky='ew', padx=(0, 4))
        ttk.Button(entry_actions, text='New entry',
                   command=self.create_entry).grid(
                       row=0, column=3, sticky='ew', padx=(0, 4))
        ttk.Button(entry_actions, text='Rename entry',
                   command=self.rename_selected_entry).grid(
                       row=0, column=4, sticky='ew', padx=(0, 4))
        ttk.Button(entry_actions, text='Remove entry',
                   command=self.remove_entry).grid(
                       row=0, column=5, sticky='ew')

        diagnostics_frame = ttk.Frame(editor_workspace, padding=0)
        diagnostics_frame.grid(row=0, column=1, rowspan=2, sticky='nsew',
                               padx=(4, 0))
        diagnostics_frame.columnconfigure(0, weight=1)
        diagnostics_frame.rowconfigure(1, weight=1)
        self.check_entries_button = ttk.Button(
            diagnostics_frame, text='Check entries', command=self.check_editor_entries)
        self.check_entries_button.grid(row=0, column=0, sticky='ew', pady=(0, 5))
        diagnostic_list_frame = ttk.Frame(diagnostics_frame)
        diagnostic_list_frame.grid(row=1, column=0, sticky='nsew')
        self.diagnostic_list = tk.Listbox(
            diagnostic_list_frame, activestyle='dotbox', exportselection=False,
            height=5)
        diagnostic_scroll = ttk.Scrollbar(
            diagnostic_list_frame, orient='vertical',
            command=self.diagnostic_list.yview)
        self.diagnostic_list.configure(yscrollcommand=diagnostic_scroll.set)
        self.diagnostic_list.pack(side='left', fill='both', expand=True)
        diagnostic_scroll.pack(side='right', fill='y')
        self.diagnostic_list.bind('<ButtonRelease-1>', self._navigate_diagnostic_issue)
        self.diagnostic_list.bind('<Return>', self._navigate_diagnostic_issue)
        self._diagnostic_issues = []
        self._diagnostic_line_navigator = None

        lists_frame = ttk.Frame(right)
        lists_frame.grid(row=2, column=0, columnspan=2, sticky='nsew', pady=(4, 4))
        lists_frame.rowconfigure(0, weight=1)
        for column in range(3):
            lists_frame.columnconfigure(column, weight=1, uniform='entry_lists')

        configured_frame = ttk.LabelFrame(lists_frame, text='Configured entries', padding=5)
        configured_frame.grid(row=0, column=0, sticky='nsew', padx=(0, 3))
        entry_frame = ttk.Frame(configured_frame)
        entry_frame.pack(fill='both', expand=True)
        self.entry_list = tk.Listbox(entry_frame, height=10, activestyle='dotbox',
                                     selectbackground='#ffdf4d', selectforeground='#202020',
                                     exportselection=False)
        entry_scroll = ttk.Scrollbar(entry_frame, orient='vertical', command=self.entry_list.yview)
        self.entry_list.configure(yscrollcommand=entry_scroll.set)
        self.entry_list.pack(side='left', fill='both', expand=True)
        entry_scroll.pack(side='right', fill='y')
        self.entry_list.bind('<<ListboxSelect>>', self.on_entry_select)

        shared_frame = ttk.LabelFrame(
            lists_frame, text='Entries sharing tiles with this entry', padding=5)
        shared_frame.grid(row=0, column=1, sticky='nsew', padx=3)
        shared_list_frame = ttk.Frame(shared_frame)
        shared_list_frame.pack(fill='both', expand=True)
        self.shared_tile_list = tk.Listbox(
            shared_list_frame, height=10, activestyle='dotbox', exportselection=False)
        shared_scroll = ttk.Scrollbar(
            shared_list_frame, orient='vertical', command=self.shared_tile_list.yview)
        self.shared_tile_list.configure(yscrollcommand=shared_scroll.set)
        self.shared_tile_list.pack(side='left', fill='both', expand=True)
        shared_scroll.pack(side='right', fill='y')
        self.shared_tile_list.bind('<<ListboxSelect>>', self.on_shared_tile_entry_select)

        matches_frame = ttk.LabelFrame(
            lists_frame, text='Entries using selected tiles', padding=5)
        matches_frame.grid(row=0, column=2, sticky='nsew', padx=(3, 0))
        match_frame = ttk.Frame(matches_frame)
        match_frame.pack(fill='both', expand=True)
        self.tile_match_list = tk.Listbox(
            match_frame, height=10, activestyle='dotbox', exportselection=False)
        match_scroll = ttk.Scrollbar(
            match_frame, orient='vertical', command=self.tile_match_list.yview)
        self.tile_match_list.configure(yscrollcommand=match_scroll.set)
        self.tile_match_list.pack(side='left', fill='both', expand=True)
        match_scroll.pack(side='right', fill='y')
        self.tile_match_list.bind('<<ListboxSelect>>', self.on_tile_entry_select)


    def _build_data_page(self):
        dirs = ttk.Frame(self.data_page, padding=(8, 8, 8, 8))
        dirs.pack(fill='x')
        texture_row = ttk.Frame(dirs)
        texture_row.pack(fill='x', pady=(0, 5))
        ttk.Label(texture_row, text='Default texture directory:', width=25).pack(side='left')
        self.texture_dir_entry = ttk.Entry(texture_row, textvariable=self.texture_dir, width=100,
                                            state='disabled')
        self.texture_dir_entry.pack(side='left', padx=(0, 5))
        self.texture_dir_lock_button = ttk.Button(
            texture_row, text='🔒', width=3,
            command=lambda: self._toggle_directory_lock('texture'))
        self.texture_dir_lock_button.pack(side='left', padx=(0, 4))
        ttk.Button(texture_row, text='...', width=4, command=self.choose_texture_directory).pack(side='left')
        config_row = ttk.Frame(dirs)
        config_row.pack(fill='x')
        ttk.Label(config_row, text='Default config directory:', width=25).pack(side='left')
        self.config_dir_entry = ttk.Entry(config_row, textvariable=self.config_dir, width=100,
                                           state='disabled')
        self.config_dir_entry.pack(side='left', padx=(0, 5))
        self.config_dir_lock_button = ttk.Button(
            config_row, text='🔒', width=3,
            command=lambda: self._toggle_directory_lock('config'))
        self.config_dir_lock_button.pack(side='left', padx=(0, 4))
        ttk.Button(config_row, text='...', width=4, command=self.choose_config_directory).pack(side='left')
        for entry in (self.texture_dir_entry, self.config_dir_entry):
            entry.bind('<FocusIn>', self._clear_directory_entry_selection, add='+')
            entry.bind('<ButtonPress-1>', self._start_directory_text_drag, add='+')
            entry.bind('<B1-Motion>', self._track_directory_text_drag, add='+')
            entry.bind('<ButtonRelease-1>', self._stop_directory_text_drag, add='+')
        self.texture_dir.trace_add('write', self._on_directory_changed)
        self.config_dir.trace_add('write', self._on_directory_changed)

        ttk.Label(dirs, text='Icon definition', font=('Segoe UI', 12, 'bold')).pack(
            anchor='w', pady=(8, 0))
        ttk.Label(dirs, text='Texture file').pack(anchor='w')
        ttk.Entry(dirs, textvariable=self.texture, state='disabled', width=100).pack(
            anchor='w', pady=(2, 6))
        ttk.Label(dirs, text='Config file').pack(anchor='w')
        ttk.Entry(dirs, textvariable=self.config_file, state='disabled', width=100).pack(
            anchor='w', pady=(2, 8))

        panes = ttk.Panedwindow(dirs, orient='horizontal')
        panes.pack(fill='both', expand=True)
        tex_panel = ttk.Frame(panes, padding=5)
        cfg_panel = ttk.Frame(panes, padding=5)
        panes.add(tex_panel, weight=1)
        panes.add(cfg_panel, weight=1)

        ttk.Label(tex_panel, text='Readable texture files', font=('Segoe UI', 10, 'bold')).pack(anchor='w')
        tex_list_frame = ttk.Frame(tex_panel)
        tex_list_frame.pack(fill='both', expand=True, pady=(4, 0))
        self.texture_file_list = tk.Listbox(tex_list_frame, activestyle='dotbox', selectmode='extended', exportselection=False)
        tex_scroll = ttk.Scrollbar(tex_list_frame, orient='vertical', command=self.texture_file_list.yview)
        self.texture_file_list.configure(yscrollcommand=tex_scroll.set)
        self.texture_file_list.pack(side='left', fill='both', expand=True)
        tex_scroll.pack(side='right', fill='y')
        self.texture_file_list.bind('<Double-Button-1>', self.open_selected_texture)
        self.texture_file_list.bind('<Return>', self.open_selected_texture)
        self.texture_file_list.bind('<Control-a>', self.select_all_texture_files)
        self.texture_file_list.bind('<Control-A>', self.select_all_texture_files)

        ttk.Label(cfg_panel, text='Readable config files', font=('Segoe UI', 10, 'bold')).pack(anchor='w')
        cfg_list_frame = ttk.Frame(cfg_panel)
        cfg_list_frame.pack(fill='both', expand=True, pady=(4, 0))
        self.config_file_list = tk.Listbox(cfg_list_frame, activestyle='dotbox', selectmode='extended', exportselection=False)
        cfg_scroll = ttk.Scrollbar(cfg_list_frame, orient='vertical', command=self.config_file_list.yview)
        self.config_file_list.configure(yscrollcommand=cfg_scroll.set)
        self.config_file_list.pack(side='left', fill='both', expand=True)
        cfg_scroll.pack(side='right', fill='y')
        self.config_file_list.bind('<Double-Button-1>', self.open_selected_config)
        self.config_file_list.bind('<Return>', self.open_selected_config)
        self.config_file_list.bind('<Control-a>', self.select_all_config_files)
        self.config_file_list.bind('<Control-A>', self.select_all_config_files)

        editor_frame = ttk.LabelFrame(self.data_page, text='Config file editor', padding=6)
        editor_frame.pack(fill='both', expand=True, padx=8, pady=(0, 8))
        self.config_tab_canvas = tk.Canvas(editor_frame, height=34, highlightthickness=0, bd=0)
        self.config_tab_canvas.pack(fill='x')
        self.config_tab_bar = ttk.Frame(self.config_tab_canvas)
        self.config_tab_canvas.create_window((0, 0), window=self.config_tab_bar, anchor='nw')
        self.config_tab_bar.bind('<Configure>', self._update_config_tab_scrollregion)

        self.config_tab_actions = ttk.Frame(editor_frame)
        self.config_tab_actions.pack(fill='x', pady=(1, 2))
        self.config_tab_action_group = ttk.Frame(self.config_tab_actions)
        self.config_tab_action_group.pack(anchor='center')
        self.assign_texture_button = ttk.Button(
            self.config_tab_action_group, text='Assign texture...',
            command=self._assign_texture_to_selected_config)
        self.reload_config_button = ttk.Button(
            self.config_tab_action_group, text='Reload config',
            command=self._reload_selected_config_document)
        self.assign_texture_button.pack(side='left', padx=3)
        self.reload_config_button.pack(side='left', padx=3)

        self.config_tab_scroll = ttk.Scrollbar(
            editor_frame, orient='horizontal', command=self.config_tab_canvas.xview)
        self.config_tab_scroll.pack(fill='x')
        self.config_tab_canvas.configure(xscrollcommand=self.config_tab_scroll.set)
        self.config_tabs = ttk.Notebook(editor_frame, style='Hidden.TNotebook')
        self.config_tabs.bind('<<NotebookTabChanged>>', self._on_config_tab_changed)
        savebar = ttk.Frame(editor_frame)
        savebar.pack(fill='x', pady=(6, 0))
        ttk.Button(savebar, text='Save config', command=self.save_active_config).pack(side='right')
        self.config_tabs.pack(fill='both', expand=True)

    def _refresh_directory_lists(self):
        self.texture_file_list.delete(0, 'end')
        self.config_file_list.delete(0, 'end')
        tdir = Path(self.texture_dir.get()) if self.texture_dir.get() else None
        cdir = Path(self.config_dir.get()) if self.config_dir.get() else None
        if tdir and tdir.is_dir():
            for path in sorted((p for p in tdir.iterdir() if p.is_file() and p.suffix.lower() in TEXTURE_EXTENSIONS), key=lambda p: p.name.casefold()):
                if self._texture_readable(path):
                    self.texture_file_list.insert('end', path.name)
        if cdir and cdir.is_dir():
            for path in sorted((p for p in cdir.iterdir() if p.is_file() and p.suffix.lower() in CONFIG_EXTENSIONS), key=lambda p: p.name.casefold()):
                try:
                    path.read_text(encoding='utf-8-sig')
                except (OSError, UnicodeError):
                    continue
                self.config_file_list.insert('end', path.name)

    def _get_cached_texture(self, path):
        """Return a decoded texture, loading it only when it is not cached."""
        key = str(Path(path).resolve()).casefold()
        image = self.texture_image_cache.get(key)
        if image is not None:
            self.texture_image_cache.move_to_end(key)
            return image, True
        image = Image.open(path).convert('RGBA')
        self.texture_image_cache[key] = image
        self.texture_image_cache.move_to_end(key)
        while len(self.texture_image_cache) > self.texture_image_cache_limit:
            self.texture_image_cache.popitem(last=False)
        return image, False

    def _texture_readable(self, path):
        if Image is None:
            return False
        try:
            with Image.open(path) as img:
                img.verify()
            return True
        except Exception:
            return False

    @staticmethod
    def _is_text_input_widget(widget):
        return isinstance(widget, (tk.Entry, ttk.Entry, tk.Text, ttk.Spinbox,
                                   tk.Spinbox, ttk.Combobox))

    def _cancel_text_input_on_outside_click(self, event=None):
        clicked = getattr(event, 'widget', None)
        if clicked is None or self._is_text_input_widget(clicked):
            return
        try:
            focused = self.root.focus_get()
        except tk.TclError:
            focused = None
        if focused is None or not self._is_text_input_widget(focused):
            return

        # Defer until Tk has processed the click, then move focus to the
        # clicked control (or its window) so typing no longer targets the
        # previous entry/text editor.
        def clear_focus():
            try:
                if clicked.winfo_exists():
                    clicked.focus_set()
                else:
                    self.root.focus_set()
            except tk.TclError:
                try:
                    self.root.focus_set()
                except tk.TclError:
                    pass

        try:
            self.root.after_idle(clear_focus)
        except tk.TclError:
            pass

    def _cancel_text_input_or_move(self, event=None):
        try:
            focused = self.root.focus_get()
        except tk.TclError:
            focused = None
        if focused is not None and self._is_text_input_widget(focused):
            try:
                focused.winfo_toplevel().focus_set()
            except tk.TclError:
                try:
                    self.root.focus_set()
                except tk.TclError:
                    pass
            return 'break'
        return self._shortcut_cancel_move(event)

    def _clear_directory_entry_selection(self, event=None):
        # Clear any automatic focus selection synchronously. Deferring this
        # until idle can interfere with the user's immediate mouse selection.
        entry = getattr(event, 'widget', None)
        if entry is not None:
            try:
                entry.selection_clear()
            except tk.TclError:
                pass

    def _start_directory_text_drag(self, event):
        entry = event.widget
        try:
            self._stop_directory_text_drag(event)
            self._directory_drag_state[entry] = {
                'anchor': entry.index(f'@{event.x}'),
                'x': event.x,
                'direction': 0,
                'after_id': None,
            }
        except tk.TclError:
            pass

    def _track_directory_text_drag(self, event):
        entry = event.widget
        state = self._directory_drag_state.get(entry)
        if state is None:
            return
        state['x'] = event.x
        width = max(1, entry.winfo_width())
        edge = 12
        direction = -1 if event.x <= edge else (1 if event.x >= width - edge else 0)
        state['direction'] = direction
        if direction and state['after_id'] is None:
            self._directory_text_drag_scroll(entry)

    def _directory_text_drag_scroll(self, entry):
        state = self._directory_drag_state.get(entry)
        if state is None or not state['direction']:
            return
        try:
            before = entry.xview()
            entry.xview_scroll(state['direction'], 'units')
            after = entry.xview()
            endpoint_x = 1 if state['direction'] < 0 else max(1, entry.winfo_width() - 2)
            endpoint = entry.index(f'@{endpoint_x}')
            entry.selection_range(state['anchor'], endpoint)
            if before == after:
                state['after_id'] = None
                return
            state['after_id'] = self.root.after(
                30, lambda widget=entry: self._directory_text_drag_scroll(widget))
        except tk.TclError:
            self._directory_drag_state.pop(entry, None)

    def _stop_directory_text_drag(self, event):
        entry = getattr(event, 'widget', None)
        state = self._directory_drag_state.pop(entry, None)
        if state and state.get('after_id') is not None:
            try:
                self.root.after_cancel(state['after_id'])
            except tk.TclError:
                pass

    def _toggle_directory_lock(self, kind):
        if kind == 'texture':
            locked_var = self.texture_dir_locked
            entry = self.texture_dir_entry
            button = self.texture_dir_lock_button
        else:
            locked_var = self.config_dir_locked
            entry = self.config_dir_entry
            button = self.config_dir_lock_button
        locked = not locked_var.get()
        locked_var.set(locked)
        entry.configure(state='disabled' if locked else 'normal')
        button.configure(text='🔒' if locked else '🔓')
        if not locked:
            entry.focus_set()
            entry.icursor('end')
            entry.selection_clear()

    def _on_directory_changed(self, *_):
        self._save_settings()
        self._refresh_directory_lists()

    def choose_texture_directory(self):
        path = filedialog.askdirectory(title='Choose default texture directory', initialdir=self.texture_dir.get() or None)
        if path:
            self.texture_dir.set(path)
            self._save_settings()
            self._refresh_directory_lists()

    def choose_config_directory(self):
        path = filedialog.askdirectory(title='Choose default config directory', initialdir=self.config_dir.get() or None)
        if path:
            self.config_dir.set(path)
            self._save_settings()
            self._refresh_directory_lists()

    def select_all_texture_files(self, event=None):
        self.texture_file_list.selection_set(0, 'end')
        if self.texture_file_list.size():
            self.texture_file_list.see(self.texture_file_list.size() - 1)
        return 'break'

    def select_all_config_files(self, event=None):
        self.config_file_list.selection_set(0, 'end')
        if self.config_file_list.size():
            self.config_file_list.see(self.config_file_list.size() - 1)
        return 'break'

    def _start_file_batch(self, kind, paths):
        if kind == 'texture' and Image is None:
            messagebox.showerror('Missing dependency', 'Pillow is required. Install it with: pip install Pillow')
            return
        # Keep already-open tabs untouched; only staged files are committed after
        # every selected file has been read/decoded successfully.
        unique_paths = []
        seen = set()
        for path in paths:
            path = Path(path).resolve()
            key = str(path).casefold()
            if key not in seen:
                seen.add(key)
                unique_paths.append(path)
        if not unique_paths:
            return
        if kind == 'texture':
            unique_paths = [p for p in unique_paths if str(p).casefold() not in self.texture_views]
        else:
            unique_paths = [p for p in unique_paths if str(p).casefold() not in self.config_documents]
        if not unique_paths:
            # Selecting already-open files simply focuses the last selected one.
            path = Path(paths[-1]).resolve()
            key = str(path).casefold()
            if kind == 'texture' and key in self.texture_views:
                self.texture_tabs.select(self.texture_views[key]['frame'])
            elif kind == 'config' and key in self.config_documents:
                self._select_config_document(self.config_documents[key])
            return

        dialog = tk.Toplevel(self.root)
        dialog.title('Loading')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.protocol('WM_DELETE_WINDOW', lambda: cancel_batch())
        prompt = 'Loading textures...' if kind == 'texture' else 'Loading configs...'
        label = ttk.Label(dialog, text=prompt, padding=(22, 12))
        label.pack()
        detail = ttk.Label(dialog, text=f'0 / {len(unique_paths)}', padding=(12, 0, 12, 8))
        detail.pack()
        state = {'cancelled': False, 'index': 0, 'staged': [], 'after_id': None,
                 'new_cache_keys': set()}
        button = ttk.Button(dialog, text='Cancel')
        button.pack(pady=(0, 12))

        def cancel_batch():
            if state['cancelled']:
                return
            state['cancelled'] = True
            if state['after_id'] is not None:
                try:
                    self.root.after_cancel(state['after_id'])
                except tk.TclError:
                    pass
                state['after_id'] = None
            if kind == 'texture':
                for cache_key in state['new_cache_keys']:
                    self.texture_image_cache.pop(cache_key, None)
            state['staged'].clear()
            try:
                dialog.destroy()
            except tk.TclError:
                pass
            self._set_status('File loading cancelled; no new tabs were opened')

        button.configure(command=cancel_batch)
        self.root.update_idletasks()
        dialog.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry(f'+{x}+{y}')
        dialog.grab_set()

        def finish_batch():
            if state['cancelled']:
                return
            try:
                if kind == 'texture':
                    for path, image in state['staged']:
                        self._create_texture_view(path, image)
                else:
                    for path, content in state['staged']:
                        self.open_config_document(path, content=content)
            except Exception as exc:
                # A commit-time UI error should not leave a partially opened batch.
                if kind == 'texture':
                    for path, _image in state['staged']:
                        key = str(path).casefold()
                        view = self.texture_views.get(key)
                        if view:
                            self.close_texture_tab(key, view['frame'])
                else:
                    for path, _content in state['staged']:
                        key = str(path).casefold()
                        doc = self.config_documents.get(key)
                        if doc:
                            self.close_config_tab(doc)
                if kind == 'texture':
                    for cache_key in state['new_cache_keys']:
                        self.texture_image_cache.pop(cache_key, None)
                dialog.destroy()
                messagebox.showerror('Could not finish loading files', str(exc))
                return
            dialog.destroy()
            self._set_status(f'Loaded {len(state["staged"])} { "texture(s)" if kind == "texture" else "config(s)" }')

        def load_next():
            state['after_id'] = None
            if state['cancelled']:
                return
            if state['index'] >= len(unique_paths):
                finish_batch()
                return
            path = unique_paths[state['index']]
            cache_key = str(path).casefold()
            try:
                if kind == 'texture':
                    was_cached = cache_key in self.texture_image_cache
                    image, _ = self._get_cached_texture(path)
                    if not was_cached:
                        state['new_cache_keys'].add(cache_key)
                    state['staged'].append((path, image))
                else:
                    content = path.read_text(encoding='utf-8-sig')
                    state['staged'].append((path, content))
            except Exception as exc:
                cancel_batch()
                messagebox.showerror('Could not open file', f'{path}\n{exc}')
                return
            state['index'] += 1
            detail.configure(text=f'{state["index"]} / {len(unique_paths)}')
            state['after_id'] = self.root.after(10, load_next)

        state['after_id'] = self.root.after(10, load_next)

    def open_selected_texture(self, event=None):
        selection = list(self.texture_file_list.curselection())
        if event is not None and getattr(event, 'type', None) == tk.EventType.ButtonPress:
            clicked = self.texture_file_list.nearest(event.y)
            if clicked not in selection:
                self.texture_file_list.selection_clear(0, 'end')
                self.texture_file_list.selection_set(clicked)
                selection = [clicked]
        if not selection:
            return 'break'
        paths = [Path(self.texture_dir.get()) / self.texture_file_list.get(index) for index in selection]
        self._start_file_batch('texture', paths)
        return 'break'

    def open_texture_dialog(self):
        if Image is None:
            messagebox.showerror('Missing dependency', 'Pillow is required. Install it with: pip install Pillow')
            return
        path = filedialog.askopenfilename(title='Open texture', initialdir=self.texture_dir.get() or None,
            filetypes=[('Textures', '*.dds *.png *.tga *.bmp *.jpg *.jpeg *.webp'), ('All files', '*.*')])
        if path:
            self.open_texture(Path(path))

    def open_texture_and_assign_config(self):
        if Image is None:
            messagebox.showerror('Missing dependency', 'Pillow is required. Install it with: pip install Pillow')
            return
        path = filedialog.askopenfilename(
            title='Open texture and assign config file',
            initialdir=self.texture_dir.get() or None,
            filetypes=[('Textures', '*.dds *.png *.tga *.bmp *.jpg *.jpeg *.webp'),
                       ('All files', '*.*')])
        if not path:
            return
        texture_path = Path(path).resolve()
        self.open_texture(texture_path)
        texture_key = str(texture_path).casefold()
        if texture_key in self.texture_views:
            # Reuse the existing assignment workflow: it validates replacement,
            # protects unsaved entries, and opens the config in the Data tab.
            self.import_config_dialog(texture_key)

    def close_all_files(self):
        self.close_all_texture_tabs()
        # A cancelled texture-close prompt leaves tabs open; do not proceed to
        # close Data documents in that case.
        if self.texture_tabs.tabs():
            return
        self.close_all_config_tabs()

    def open_texture(self, path):
        if Image is None:
            messagebox.showerror('Missing dependency', 'Pillow is required. Install it with: pip install Pillow')
            return
        path = Path(path).resolve()
        key = str(path).casefold()
        if key in self.texture_views:
            self.texture_tabs.select(self.texture_views[key]['frame'])
            return

        loading = None
        try:
            # Build the dialog while withdrawn so Windows never paints an empty
            # white Toplevel before its label and final geometry are ready.
            loading = tk.Toplevel(self.root)
            loading.withdraw()
            loading.title('Loading')
            loading.transient(self.root)
            loading.resizable(False, False)
            ttk.Label(loading, text='Loading texture...', padding=(22, 14)).pack()
            self.root.update_idletasks()
            loading.update_idletasks()
            width = loading.winfo_reqwidth()
            height = loading.winfo_reqheight()
            x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
            y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 2
            loading.geometry(f'{width}x{height}+{x}+{y}')
            loading.deiconify()
            loading.update_idletasks()
            loading.update()
            img, _was_cached = self._get_cached_texture(path)
            self._create_texture_view(path, img)
        except Exception as exc:
            messagebox.showerror('Could not open texture', f'{path}\n{exc}')
        finally:
            if loading is not None:
                try:
                    loading.destroy()
                except tk.TclError:
                    pass

    def _create_texture_view(self, path, img):
        global OPENGL_AVAILABLE
        path = Path(path).resolve()
        key = str(path).casefold()
        if key in self.texture_views:
            return
        frame = ttk.Frame(self.texture_tabs)
        saved = getattr(self, '_restoring_tab_settings', {}).get(key, {})

        tile_size = self._valid_int(saved.get('tile_size'), 50, 1, 512)
        cols = self._valid_int(saved.get('columns'), max(1, img.width // tile_size), 1, 200)
        rows = self._valid_int(saved.get('rows'), max(1, img.height // tile_size), 1, 200)
        zoom = self._valid_float(saved.get('zoom'), 0.75, 0.15, 3.0)
        view_settings = {'tile_size': tile_size, 'columns': cols, 'rows': rows,
                         'show_grid': bool(saved.get('show_grid', True)), 'zoom': zoom,
                         'grid_color': self.settings.get('grid_color', '#9D9D9D'),
                         'background_color': self.settings.get('background_color', '#F2F2F2'),
                         'icon_color': self.settings.get('icon_color', '#FFFFFF'),
                         'icon_opacity': self.settings.get('icon_opacity', 0),
            'icon_color_opacity': self.settings.get('icon_color_opacity', 0),
                         'selected_entry_color': self.settings.get('selected_entry_color', '#FFDF4D'),
                         'selected_tile_color': self.settings.get('selected_tile_color', '#36A8FF')}
        viewbar = ttk.Frame(frame, padding=(5, 2, 5, 5))
        viewbar.pack(fill='x')
        ttk.Label(viewbar, text='Tile size:').pack(side='left')
        ttk.Spinbox(viewbar, from_=1, to=512, width=5, textvariable=self.tile, command=self.redraw).pack(side='left', padx=(4, 10))
        ttk.Label(viewbar, text='Columns:').pack(side='left')
        ttk.Spinbox(viewbar, from_=1, to=200, width=5, textvariable=self.grid_cols, command=self.redraw).pack(side='left', padx=4)
        ttk.Label(viewbar, text='Rows:').pack(side='left')
        ttk.Spinbox(viewbar, from_=1, to=200, width=5, textvariable=self.grid_rows, command=self.redraw).pack(side='left', padx=4)
        ttk.Label(viewbar, text='Zoom:').pack(side='left', padx=(12, 3))
        ttk.Button(viewbar, text='−', width=3, command=lambda: self.set_zoom(self.zoom / 1.2)).pack(side='left')
        ttk.Button(viewbar, text='+', width=3, command=lambda: self.set_zoom(self.zoom * 1.2)).pack(side='left', padx=3)
        zoom_label = ttk.Label(viewbar, text=f'{round(zoom * 100)}%')
        zoom_label.pack(side='left')
        ttk.Checkbutton(viewbar, text='Show grid', variable=self.grid_visible, command=self.redraw).pack(side='left', padx=(12, 0))
        self.assign_config_button = ttk.Button(
            viewbar, text='Assign config...',
            command=self._assign_config_to_selected_texture)
        self.assign_config_button.pack(side='left', padx=(12, 3))
        self.reload_texture_button = ttk.Button(
            viewbar, text='Reload texture', command=self._reload_selected_texture)
        self.reload_texture_button.pack(side='left', padx=3)
        self.reload_config_button = ttk.Button(
            viewbar, text='Reload config', command=self._reload_selected_config)
        self.reload_config_button.pack(side='left', padx=3)
        self.close_all_files_button = ttk.Button(
            viewbar, text='Close all tabs', command=self.close_all_files)
        self.close_all_files_button.pack(side='left', padx=3)
        ttk.Button(viewbar, text='Theme', command=self.open_theme_dialog).pack(side='left', padx=(8, 2))
        canvas_frame = ttk.Frame(frame)
        canvas_frame.pack(fill='both', expand=True)
        if OPENGL_AVAILABLE:
            try:
                canvas = OpenGLTextureCanvas(canvas_frame, img, zoom)
                canvas.configure(cursor='crosshair')
            except Exception as exc:
                OPENGL_AVAILABLE = False
                canvas = tk.Canvas(canvas_frame, background=view_settings['background_color'],
                                   highlightthickness=0, cursor='crosshair')
                if hasattr(self, 'status'):
                    self._set_status(f'OpenGL initialization failed; using Tk Canvas: {exc}')
        else:
            canvas = tk.Canvas(canvas_frame, background=view_settings['background_color'],
                               highlightthickness=0, cursor='crosshair')
        sx = ttk.Scrollbar(canvas_frame, orient='horizontal', command=canvas.xview)
        sy = ttk.Scrollbar(canvas_frame, orient='vertical', command=canvas.yview)
        if getattr(canvas, 'is_opengl_view', False):
            canvas.set_scroll_callbacks(sx.set, sy.set)
        else:
            canvas.configure(xscrollcommand=sx.set, yscrollcommand=sy.set)
        canvas.grid(row=0, column=0, sticky='nsew')
        sy.grid(row=0, column=1, sticky='ns')
        sx.grid(row=1, column=0, sticky='ew')
        canvas_frame.rowconfigure(0, weight=1)
        canvas_frame.columnconfigure(0, weight=1)
        canvas.bind('<ButtonPress-1>', self.on_press)
        canvas.bind('<B1-Motion>', self.on_drag)
        canvas.bind('<ButtonRelease-1>', self.on_release)
        canvas.bind('<Motion>', self.on_canvas_motion)
        canvas.bind('<MouseWheel>', self.on_canvas_mousewheel)
        canvas.bind('<Button-4>', self.on_canvas_mousewheel)
        canvas.bind('<Button-5>', self.on_canvas_mousewheel)
        canvas.bind('<ButtonPress-2>', self.on_canvas_pan_start)
        canvas.bind('<Double-Button-2>', self.on_canvas_fit)
        canvas.bind('<B2-Motion>', self.on_canvas_pan_motion)
        canvas.bind('<ButtonRelease-2>', self.on_canvas_pan_end)
    
        self.texture_tabs.add(frame, text='')
        self.texture_views[key] = {'path': path, 'image': img, 'photo': None, 'photo_zoom': None, 'frame': frame,
                                   'canvas': canvas,
                                   'tile_photo_cache': OrderedDict(), 'visible_tile_items': {},
                                   'grid_vertical_items': [], 'grid_horizontal_items': [],
                                   'viewport_render_after_id': None,
                                   'selection': tuple(saved.get('selection', (0, 0, 1, 1))),
                                   'config_path': Path(saved['config_path']) if saved.get('config_path') else None,
                                   'current_editor_config_path': Path(saved['current_editor_config_path']) if saved.get('current_editor_config_path') else None,
                                   'settings': view_settings, 'zoom_label': zoom_label,
                                   'entries': dict(saved.get('entries', {})),
                                   'entry_sources': {name: set(sources) for name, sources in saved.get('entry_sources', {}).items()},
                                   'selected_name': saved.get('selected_name'), 'tile_matches': [],
                                   'entries_modified': bool(saved.get('entries_modified', False)),
                                   'image_modified': False,
                                   'history': [], 'history_index': 0,
                                   'base_entries_modified': bool(saved.get('entries_modified', False)),
                                   'saved_entries_snapshot': copy.deepcopy(saved.get('entries', {})),
                                   'entry_fields': dict(saved.get('entry_fields', {'name': '', 'x': 0, 'y': 0, 'w': 1, 'h': 1}))}
        view = self.texture_views[key]
        view['assign_config_button'] = self.assign_config_button
        view['reload_texture_button'] = self.reload_texture_button
        view['reload_config_button'] = self.reload_config_button
        view['close_all_files_button'] = self.close_all_files_button
        view['status_widget'] = self.status
        if getattr(canvas, 'is_opengl_view', False):
            canvas.set_view(view)
            canvas.set_scroll_callbacks(
                lambda *args, c=sx, v=view: self._on_canvas_xscroll(v, c, *args),
                lambda *args, c=sy, v=view: self._on_canvas_yscroll(v, c, *args))
        else:
            canvas.configure(
                xscrollcommand=lambda *args, c=sx, v=view: self._on_canvas_xscroll(v, c, *args),
                yscrollcommand=lambda *args, c=sy, v=view: self._on_canvas_yscroll(v, c, *args))
        canvas.bind('<Configure>', lambda _event, v=view: self._schedule_viewport_render(v))
        self._create_file_tab_header(
            self.texture_tab_header_bar, self.texture_tab_headers, key, path.name, frame,
            lambda k=key: self.reload_texture_tab(k),
            lambda k=key: self.close_texture_tab(k))
        self.texture_tabs.select(frame)
        self._sync_file_tab_headers(self.texture_tabs, self.texture_tab_headers)
        self._activate_texture(key)
        self._update_texture_tab_actions()
        self._set_status(f'Loaded {path.name} — {img.width}×{img.height}' +
                              (' — OpenGL GPU' if getattr(canvas, 'is_opengl_view', False) else
                               ' — Tk Canvas renderer'))
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()
    
    def on_texture_tab_changed(self, event=None):
        if not self.texture_tabs.tabs():
            self.active_texture_path = None
            self.active_view = None
            self.current_editor_config_path = None
            self.config_file.set('')
            self._sync_file_tab_headers(self.texture_tabs, self.texture_tab_headers)
            self._update_texture_tab_actions()
            return
        selected = self.texture_tabs.select()
        for key, view in self.texture_views.items():
            if str(view['frame']) == selected:
                self._activate_texture(key)
                break
        self._sync_file_tab_headers(self.texture_tabs, self.texture_tab_headers)
        self._update_texture_tab_actions()

    def _create_file_tab_header(self, parent, registry, key, title, frame, reload_command, close_command,
                                action_commands=None):
        """Create a compact tab with native ttk notebook-tab styling."""
        header = ttk.Frame(parent)
        select_button = ttk.Button(
            header, text=title, style='TNotebook.Tab',
            command=lambda: self._select_file_tab(frame))
        select_button.pack(side='left', fill='y')
        close_icon = self._load_ui_icon('x.png', 14) if registry is self.texture_tab_headers else None
        close_button = ttk.Button(
            header, text='' if close_icon else '×', image=close_icon,
            width=2, style='Toolbutton', command=close_command, takefocus=False)
        close_button._toolbar_icon = close_icon
        close_button.pack(side='left', fill='y')
        select_button._tooltip_text = f'Select {title}'
        close_button._tooltip_text = f'Close {title}'
        header.pack(side='left', padx=(0, 2), pady=1)
        registry[key] = {
            'frame': frame, 'header': header,
            'select_button': select_button, 'close_button': close_button,
            'action_buttons': [],
        }

    def _set_tab_action_label(self, registry, key, index, label):
        item = registry.get(key)
        if item:
            buttons = item.get('action_buttons', [])
            if index < len(buttons):
                buttons[index].configure(text=label)

    def _update_texture_tab_selector(self):
        """Refresh the chevron dropdown with the currently open texture tabs."""
        if not hasattr(self, 'texture_tab_menu'):
            return
        self.texture_tab_menu.delete(0, 'end')
        selected = self.texture_tabs.select()
        active_name = None
        for key, view in self.texture_views.items():
            label = Path(key).name
            if str(view['frame']) == selected:
                active_name = label
            self.texture_tab_menu.add_command(
                label=label,
                command=lambda frame=view['frame']: self._select_texture_from_menu(frame))
        self.texture_tab_selector._tooltip_text = (
            f'Select texture tab (current: {active_name})'
            if active_name else 'Select an open texture tab')

    def _show_texture_tab_menu(self):
        """Open the texture selector menu directly beneath the chevron button."""
        if not self.texture_views:
            return
        try:
            x = self.texture_tab_selector.winfo_rootx()
            y = self.texture_tab_selector.winfo_rooty() + self.texture_tab_selector.winfo_height()
            self.texture_tab_menu.tk_popup(x, y)
        finally:
            self.texture_tab_menu.grab_release()

    def _on_texture_tab_mousewheel(self, event):
        """Scroll texture tabs horizontally only while the pointer is over their strip."""
        try:
            widget = self.root.winfo_containing(event.x_root, event.y_root)
            while widget is not None and widget is not self.texture_tab_canvas:
                widget = getattr(widget, 'master', None)
            if widget is not self.texture_tab_canvas:
                return

            if getattr(event, 'num', None) == 4:
                steps = -2
            elif getattr(event, 'num', None) == 5:
                steps = 2
            else:
                delta = getattr(event, 'delta', 0)
                steps = -int(delta / 120) * 2
                if steps == 0 and delta:
                    steps = -1 if delta > 0 else 1
            if steps:
                self.texture_tab_canvas.xview_scroll(steps, 'units')
            return 'break'
        except (tk.TclError, AttributeError):
            return

    def _ensure_texture_tab_visible(self, frame):
        """Reveal a selected texture tab, right-aligning it only when needed."""
        try:
            item = next(
                (entry for entry in self.texture_tab_headers.values()
                 if entry['frame'] is frame),
                None,
            )
            if item is None:
                return

            canvas = self.texture_tab_canvas
            canvas.update_idletasks()
            header = item['header']
            left = header.winfo_x()
            right = left + header.winfo_width()
            viewport_width = max(1, canvas.winfo_width())
            current_left = canvas.canvasx(0)
            current_right = current_left + viewport_width

            # Keep the current position if the entire tab is already visible.
            # Otherwise, align its right edge immediately before the chevron.
            if left >= current_left and right <= current_right:
                return

            bounds = canvas.bbox('all')
            if not bounds:
                return
            total_width = max(1, bounds[2] - bounds[0])
            target_left = max(0, right - viewport_width)
            target_left = min(target_left, max(0, total_width - viewport_width))
            canvas.xview_moveto(target_left / total_width)
        except tk.TclError:
            return

    def _select_texture_from_menu(self, frame):
        try:
            if str(frame) in self.texture_tabs.tabs():
                self.texture_tabs.select(frame)
                self.on_texture_tab_changed()
                self._ensure_texture_tab_visible(frame)
        except tk.TclError:
            pass

    def _update_texture_tab_actions(self):
        self._update_texture_tab_selector()
        key = self._selected_texture_key()
        view = self.texture_views.get(key) if key else None
        if not view:
            return
        assigned = bool(view.get('config_path'))
        self.assign_config_button.configure(
            text='Reassign config...' if assigned else 'Assign config...', state='normal')
        self.reload_texture_button.configure(state='normal')
        self.reload_config_button.configure(state='normal' if assigned else 'disabled')
        self.close_all_files_button.configure(state='normal')

    def _selected_texture_key(self):
        selected = self.texture_tabs.select()
        if not selected:
            return None
        return next((key for key, view in self.texture_views.items()
                     if str(view['frame']) == selected), None)

    def _assign_config_to_selected_texture(self):
        key = self._selected_texture_key()
        if key:
            self.import_config_dialog(key)

    def _reload_selected_texture(self):
        key = self._selected_texture_key()
        if key:
            self.reload_texture_tab(key)

    def _reload_selected_config(self):
        key = self._selected_texture_key()
        if key:
            self.reload_assigned_config(key)

    def _update_config_tab_scrollregion(self, event=None):
        self._update_tab_scrollregion(self.config_tab_canvas, self.config_tab_headers)

    def _update_tab_scrollregion(self, canvas, registry):
        if not registry:
            width = max(1, canvas.winfo_width())
            height = max(1, canvas.winfo_height())
            canvas.configure(scrollregion=(0, 0, width, height))
            canvas.xview_moveto(0)
            return
        bounds = canvas.bbox('all')
        if bounds:
            canvas.configure(scrollregion=bounds)

    def _forget_tab_frame(self, notebook, frame):
        """Remove a tab even if its registry entry has already gone stale."""
        try:
            if str(frame) in notebook.tabs():
                notebook.forget(frame)
        except tk.TclError:
            pass
        try:
            if frame.winfo_exists():
                frame.destroy()
        except (tk.TclError, AttributeError):
            pass

    def _select_file_tab(self, frame):
        notebook = self.texture_tabs if frame in [v['frame'] for v in self.texture_views.values()] else self.config_tabs
        notebook.select(frame)

    def _sync_file_tab_headers(self, notebook, registry):
        selected = notebook.select()
        for item in registry.values():
            active = str(item['frame']) == selected
            if active:
                item['select_button'].state(['selected'])
            else:
                item['select_button'].state(['!selected'])

    def _on_config_tab_changed(self, event=None):
        self._sync_file_tab_headers(self.config_tabs, self.config_tab_headers)
        self._update_config_tab_actions()

    def _assign_texture_to_selected_config(self):
        selected = self.config_tabs.select()
        doc = next((item for item in self.config_documents.values()
                    if str(item['frame']) == selected), None)
        if doc:
            self.assign_config_to_editor_tab(doc)

    def _reload_selected_config_document(self):
        selected = self.config_tabs.select()
        doc = next((item for item in self.config_documents.values()
                    if str(item['frame']) == selected), None)
        if doc:
            self.reload_config_tab(doc)

    def _update_config_tab_actions(self):
        selected = self.config_tabs.select()
        doc = next((item for item in self.config_documents.values()
                    if str(item['frame']) == selected), None)
        if not doc:
            self.assign_texture_button.configure(text='Assign texture...', state='disabled')
            self.reload_config_button.configure(state='disabled')
            return
        assigned = bool(self._views_assigned_to_config(doc['path']))
        self.assign_texture_button.configure(
            text='Reassign texture...' if assigned else 'Assign texture...', state='normal')
        self.reload_config_button.configure(state='normal')

    def texture_views_by_tab_index(self, index):
        try:
            frame = self.texture_tabs.nametowidget(self.texture_tabs.tabs()[index])
        except (IndexError, tk.TclError):
            return None
        return next((key for key, view in self.texture_views.items() if view['frame'] == frame), None)

    def config_document_by_tab_index(self, index):
        try:
            frame = self.config_tabs.nametowidget(self.config_tabs.tabs()[index])
        except (IndexError, tk.TclError):
            return None
        return next((doc for doc in self.config_documents.values() if doc['frame'] == frame), None)

    def _save_active_view_settings(self):
        if not self.active_view:
            return
        self.active_view['selection'] = (self.x.get(), self.y.get(), self.w.get(), self.h.get())
        self.active_view['entry_fields'] = {'name': self.section.get(), 'x': self.entry_x.get(),
                                            'y': self.entry_y.get(), 'w': self.entry_w.get(), 'h': self.entry_h.get()}
        self.active_view['settings'].update({
            'tile_size': self._valid_int(self.tile.get(), 50, 1, 512),
            'columns': self._valid_int(self.grid_cols.get(), 20, 1, 200),
            'rows': self._valid_int(self.grid_rows.get(), 20, 1, 200),
            'show_grid': bool(self.grid_visible.get()),
            'zoom': self.zoom,
        })

    def _confirm_discard_entry_changes(self, title, view=None):
        target = view if view is not None else self.active_view
        if not target:
            return True
        image_dirty = bool(target.get('image_modified', False))
        entries_dirty = bool(target.get('entries_modified', False))
        if not image_dirty and not entries_dirty:
            return True
        changes = []
        if image_dirty:
            changes.append('texture pixel edits')
        if entries_dirty:
            changes.append('configured-entry changes')
        return messagebox.askyesno(
            title,
            'This Editor tab has unsaved ' + ' and '.join(changes) + '.\n\n'
            'Do you want to discard these changes and continue?'
        )

    def close_all_texture_tabs(self):
        # The notebook is the source of truth: remove every actual tab, including
        # any orphaned frame left behind by an earlier failed close operation.
        if not self.texture_tabs.tabs() and not self.texture_views and not self.texture_tab_headers:
            self._reset_editor_after_all_tabs_closed()
            return
        if any(view.get('entries_modified', False) or view.get('image_modified', False)
               for view in self.texture_views.values()) and not messagebox.askyesno(
                'Close all texture tabs?',
                'One or more Editor tabs have unsaved texture or configured-entry changes. Close all tabs and discard those changes?'):
            return
        self._save_active_view_settings()
        for tab_id in list(self.texture_tabs.tabs()):
            try:
                frame = self.texture_tabs.nametowidget(tab_id)
                self._forget_tab_frame(self.texture_tabs, frame)
            except tk.TclError:
                try:
                    self.texture_tabs.forget(tab_id)
                except tk.TclError:
                    pass
        for item in list(self.texture_tab_headers.values()):
            try:
                item['header'].destroy()
            except tk.TclError:
                pass
        self.texture_tab_headers.clear()
        self.texture_views.clear()
        self._refresh_config_assignment_labels()
        self.active_texture_path = None
        self.active_view = None
        self._entries_store = {}
        self._entry_sources_store = {}
        self._selected_name_store = None
        self._tile_matches_store = []
        self._entries_modified_store = False
        self.image = self.photo = self.canvas = self.image_path = None
        self._reset_editor_after_all_tabs_closed()
        self._update_texture_tab_actions()
        self._update_config_tab_actions()
        self._save_settings()
        self._set_status('Closed all texture tabs')

    def _reset_editor_after_all_tabs_closed(self):
        self.section.set('')
        self.texture.set('')
        self.config_file.set('')
        self.current_editor_config_path = None
        self.tile_match_list.delete(0, 'end')
        self.entry_list.delete(0, 'end')
        self.shared_tile_list.delete(0, 'end')
        self.shared_tile_matches = []
        self.entry_x.set(0)
        self.entry_y.set(0)
        self.entry_w.set(1)
        self.entry_h.set(1)
        self.x.set(0)
        self.y.set(0)
        self.w.set(1)
        self.h.set(1)
        self.drag_start = None
        self.root.update_idletasks()

    def close_texture_tab(self, key, frame=None):
        view = self.texture_views.get(key)
        header = self.texture_tab_headers.pop(key, None)
        target_frame = view['frame'] if view else (frame or (header.get('frame') if header else None))
        if target_frame is None:
            return
        if view and not self._confirm_discard_entry_changes(f'Close {view["path"].name}?', view):
            # Restore the header registry when the user cancels the close.
            if header:
                self.texture_tab_headers[key] = header
            return
        if header:
            try:
                header['header'].destroy()
            except tk.TclError:
                pass
        if self.active_texture_path == key and view:
            self._save_active_view_settings()
        self._forget_tab_frame(self.texture_tabs, target_frame)
        if view:
            self.texture_views.pop(key, None)
            if view.get('config_path'):
                config_key = str(view['config_path'].resolve()).casefold()
                if not self._views_assigned_to_config(view['config_path']):
                    self._set_tab_action_label(
                        self.config_tab_headers, config_key, 0, 'Assign texture...')
        if self.active_texture_path == key:
            self.active_texture_path = None
            self.active_view = None
            self.image = self.photo = self.canvas = self.image_path = None
        remaining = self.texture_tabs.tabs()
        if remaining:
            # Prefer the notebook's selected tab; if it has no matching view,
            # select the first valid workspace instead.
            selected = self.texture_tabs.select()
            next_key = next((k for k, v in self.texture_views.items()
                             if str(v['frame']) == selected), None)
            if next_key is None:
                next_key = next(iter(self.texture_views), None)
                if next_key:
                    self.texture_tabs.select(self.texture_views[next_key]['frame'])
            if next_key:
                self.on_texture_tab_changed()
            else:
                # Remove any remaining orphaned notebook pages.
                for tab_id in list(self.texture_tabs.tabs()):
                    self._forget_tab_frame(self.texture_tabs, self.texture_tabs.nametowidget(tab_id))
                self._reset_editor_after_all_tabs_closed()
        else:
            self._reset_editor_after_all_tabs_closed()
        self._update_texture_tab_actions()
        self._update_config_tab_actions()
        self._save_settings()
        self._set_status('Closed texture tab')

    def reload_texture_tab(self, key):
        view = self.texture_views.get(key)
        if not view:
            return
        if view.get('image_modified', False) and not messagebox.askyesno(
                f'Reload {view["path"].name}?',
                'This tab has unsaved texture pixel edits. Reloading will discard those edits. Continue?'):
            return

        loading = tk.Toplevel(self.root)
        loading.title('Reloading')
        loading.transient(self.root)
        loading.resizable(False, False)
        ttk.Label(loading, text='Reloading texture...', padding=(22, 14)).pack()
        self.root.update_idletasks()
        loading.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - loading.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - loading.winfo_reqheight()) // 2
        loading.geometry(f'+{x}+{y}')
        loading.update()

        try:
            with Image.open(view['path']) as source:
                image = source.convert('RGBA')
        except Exception as exc:
            try:
                loading.destroy()
            except tk.TclError:
                pass
            messagebox.showerror('Could not reload texture', f"{view['path']}\n{exc}")
            return
        try:
            loading.destroy()
        except tk.TclError:
            pass

        cache_key = str(view['path'].resolve()).casefold()
        self.texture_image_cache.pop(cache_key, None)
        self.texture_image_cache[cache_key] = image
        self.texture_image_cache.move_to_end(cache_key)
        while len(self.texture_image_cache) > self.texture_image_cache_limit:
            self.texture_image_cache.popitem(last=False)

        pending = view.get('viewport_render_after_id')
        if pending is not None:
            try:
                self.root.after_cancel(pending)
            except tk.TclError:
                pass
        view['viewport_render_after_id'] = None
        canvas = view['canvas']
        if getattr(canvas, 'is_opengl_view', False):
            if canvas._render_after is not None:
                try:
                    canvas.after_cancel(canvas._render_after)
                except tk.TclError:
                    pass
                canvas._render_after = None
            canvas.set_image(image)
            canvas._preview_image_id = None
            canvas._sx = canvas._sy = 0.0
            canvas._scan = None
        else:
            canvas.delete('all')
            canvas.configure(scrollregion=(0, 0, 0, 0))
            canvas.xview_moveto(0)
            canvas.yview_moveto(0)

        view['image'] = image
        view['photo'] = None
        view['photo_zoom'] = None
        view['tile_photo_cache'].clear()
        view['visible_tile_items'].clear()
        view['grid_vertical_items'].clear()
        view['grid_horizontal_items'].clear()
        view['selection_overlay'] = {}
        view['move_overlay'] = None
        view['gl_texture_dirty'] = True
        view['display_filter_key'] = None
        view['display_image'] = image
        self._refresh_viewport_filter(view)

        applied_history = view.get('history', [])[:view.get('history_index', 0)]
        view['history'] = [item for item in applied_history if item.get('kind') != 'image']
        view['history_index'] = len(view['history'])
        view['image_modified'] = False
        self._refresh_history_dirty_state(view)

        if self.active_texture_path == key:
            self.image = image
            self.photo = None
            self.canvas = canvas
            self.image_path = view['path']
            if not getattr(canvas, 'is_opengl_view', False):
                canvas.configure(background=view['settings'].get('background_color', '#F2F2F2'))
            self.redraw()
            self.update_selection_rect()
            self.show_entries_for_selection()
            self._set_status(f'Reloaded {view["path"].name} — {image.width}×{image.height}')
        else:
            self._set_status(f'Reloaded {view["path"].name}')
        self._save_settings()

    def assign_config_to_editor_tab(self, doc):
        assigned = self._views_assigned_to_config(doc['path'])
        if assigned and not messagebox.askyesno(
                'Reassign texture?',
                f'{doc["path"].name} is already assigned to {len(assigned)} Editor tab(s).\n\n'
                'Choose another texture to assign this config to?'):
            return
        path = filedialog.askopenfilename(
            title=f'Assign texture to {doc["path"].name}',
            initialdir=self.texture_dir.get() or None,
            filetypes=[('Textures', '*.dds *.png *.tga *.bmp *.jpg *.jpeg *.webp'),
                       ('All files', '*.*')])
        if not path:
            return
        self.open_texture(Path(path))
        texture_key_value = str(Path(path).resolve()).casefold()
        if texture_key_value in self.texture_views:
            self._assign_config_to_editor_view(
                doc, texture_key_value, destination_page=self.editor_page)

    def _views_assigned_to_config(self, path):
        target = Path(path).resolve()
        return [(key, view) for key, view in self.texture_views.items()
                if view.get('config_path') and view['config_path'].resolve() == target]

    def _refresh_config_assignment_labels(self):
        for key, doc in self.config_documents.items():
            label = ('Reassign texture...' if self._views_assigned_to_config(doc['path'])
                     else 'Assign texture...')
            self._set_tab_action_label(self.config_tab_headers, key, 0, label)

    def _assign_config_to_editor_view(self, doc, texture_key_value, destination_page=None,
                                      confirm_replacement=True, confirm_entries=True):
        view = self.texture_views.get(texture_key_value)
        if not view:
            return
        current = view.get('config_path')
        if confirm_replacement and current and current.resolve() != doc['path'].resolve():
            if not messagebox.askyesno(
                    'Replace assigned config?',
                    f'{view["path"].name} already has {current.name} assigned.\n\n'
                    f'Replace it with {doc["path"].name}?'):
                return
        if confirm_entries and view.get('entries_modified', False) and not messagebox.askyesno(
                'Replace unsaved entry changes?',
                f'{view["path"].name} has unsaved configured-entry changes.\n\n'
                'Assigning this config will replace those entry changes. Continue?'):
            return
        previous_assignments = self._views_assigned_to_config(doc['path'])
        previous_texture_tab = self.texture_tabs.select()
        content = doc['editor'].get('1.0', 'end-1c')
        try:
            self.texture_tabs.select(view['frame'])
            self.on_texture_tab_changed()
            if not self.import_config_paths(doc['path'], texture_key_value, content=content):
                return
        finally:
            # Assigning a config may need the target workspace active internally,
            # but it must not steal the user's current Editor-tab focus.
            if previous_texture_tab and previous_texture_tab in self.texture_tabs.tabs():
                self.texture_tabs.select(previous_texture_tab)
                self.on_texture_tab_changed()
        # A config has one matching texture. Detach any previous texture only
        # after the new assignment succeeds, preserving its already-loaded entries.
        for previous_key, previous_view in previous_assignments:
            if previous_key == texture_key_value:
                continue
            previous_view['config_path'] = None
            previous_view['current_editor_config_path'] = None
            self._set_tab_action_label(self.texture_tab_headers, previous_key, 0, 'Assign config...')
            if self.active_texture_path == previous_key:
                self.current_editor_config_path = None
                self.config_file.set('')
        if current and current.resolve() != doc['path'].resolve():
            old_doc_key = str(current.resolve()).casefold()
            if not self._views_assigned_to_config(current):
                self._set_tab_action_label(self.config_tab_headers, old_doc_key, 0, 'Assign texture...')
        self._set_tab_action_label(self.texture_tab_headers, texture_key_value, 0, 'Reassign config...')
        doc_key = str(doc['path'].resolve()).casefold()
        self._set_tab_action_label(self.config_tab_headers, doc_key, 0, 'Reassign texture...')
        self._update_config_tab_actions()
        self._save_settings()
        self._set_status(f'Assigned {doc["path"].name} to {view["path"].name}')
        return True
    def close_all_config_tabs(self):
        """Close every open Data-tab config document, honoring unsaved edits."""
        documents = list(self.config_documents.values())
        if not documents:
            return

        modified = [doc for doc in documents if doc['editor'].edit_modified()]
        if modified:
            answer = messagebox.askyesnocancel(
                'Close all config tabs?',
                f'{len(modified)} config tab(s) have unsaved text changes.\n\n'
                'Yes = Save all, No = Discard all, Cancel = Keep all tabs open.')
            if answer is None:
                return
            if answer:
                for doc in modified:
                    self._select_config_document(doc)
                    self.save_active_config()
                    if doc['editor'].edit_modified():
                        return
            else:
                for doc in modified:
                    doc['editor'].edit_modified(False)

        # All unsaved changes have now been saved or explicitly discarded.
        for doc in documents:
            if str(doc['path'].resolve()).casefold() in self.config_documents:
                self.close_config_tab(doc)

        self._set_status('Closed all config tabs')

    def close_config_tab(self, doc):
        if doc['editor'].edit_modified():
            answer = messagebox.askyesnocancel(
                'Unsaved config edits',
                f'{doc["path"].name} has unsaved text changes. Save before closing?\n\n'
                'Yes = Save, No = Discard, Cancel = Keep the tab open.')
            if answer is None:
                return
            if answer:
                self.config_tabs.select(doc['frame'])
                self.save_active_config()
                if doc['editor'].edit_modified():
                    return
        pending_refresh = doc.get('entry_refresh_after')
        if pending_refresh is not None:
            try:
                doc['editor'].after_cancel(pending_refresh)
            except tk.TclError:
                pass
            doc['entry_refresh_after'] = None
        self.config_tabs.forget(doc['frame'])
        key = str(doc['path'].resolve()).casefold()
        header = self.config_tab_headers.pop(key, None)
        if header:
            header['header'].destroy()
        self.config_documents.pop(key, None)
        self._sync_file_tab_headers(self.config_tabs, self.config_tab_headers)
        self._update_config_tab_scrollregion()
        self._update_config_tab_actions()
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()
        self._set_status(f'Closed {doc["path"].name}')

    def reload_config_tab(self, doc):
        editor = doc['editor']
        if editor.edit_modified():
            answer = messagebox.askyesnocancel(
                'Unsaved config edits',
                f'{doc["path"].name} has unsaved text changes. Save before reloading?\n\n'
                'Yes = Save, No = Discard, Cancel = Keep the current contents.')
            if answer is None:
                return False
            if answer:
                self.config_tabs.select(doc['frame'])
                self.save_active_config()
                if editor.edit_modified():
                    return False
        try:
            content = doc['path'].read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError) as exc:
            messagebox.showerror('Could not reload config', f"{doc['path']}\n{exc}")
            return False
        editor.delete('1.0', 'end')
        editor.insert('1.0', content)
        editor.edit_modified(False)
        if doc.get('highlight_syntax'):
            doc['highlight_syntax']()
        self._refresh_document_entry_lists(doc)
        self._set_status(f'Reloaded {doc["path"].name}')
        return True

    def _activate_texture(self, key):
        if self.active_view:
            self.active_view['selection'] = (self.x.get(), self.y.get(), self.w.get(), self.h.get())
            self.active_view['entry_fields'] = {'name': self.section.get(), 'x': self.entry_x.get(),
                                                'y': self.entry_y.get(), 'w': self.entry_w.get(), 'h': self.entry_h.get()}
            self._save_active_view_settings()
        self.active_texture_path = key
        self.active_view = self.texture_views[key]
        self.assign_config_button = self.active_view['assign_config_button']
        self.reload_texture_button = self.active_view['reload_texture_button']
        self.reload_config_button = self.active_view['reload_config_button']
        self.close_all_files_button = self.active_view['close_all_files_button']
        self.drag_start = None
        self.image = self.active_view['image']
        self.canvas = self.active_view['canvas']
        if getattr(self.canvas, 'is_opengl_view', False):
            self.canvas.set_image(self.active_view['image'])
        self.image_path = self.active_view['path']
        self.photo = self.active_view['photo']
        settings = self.active_view['settings']
        self._loading_view_settings = True
        self.tile.set(settings['tile_size'])
        self.grid_cols.set(settings['columns'])
        self.grid_rows.set(settings['rows'])
        self.grid_visible.set(settings['show_grid'])
        settings['grid_color'] = self.settings.get('grid_color', '#9D9D9D')
        settings['background_color'] = self.settings.get('background_color', '#F2F2F2')
        settings['selected_entry_color'] = self.settings.get('selected_entry_color', '#FFDF4D')
        settings['selected_tile_color'] = self.settings.get('selected_tile_color', '#36A8FF')
        settings['icon_color'] = self.settings.get('icon_color', '#FFFFFF')
        settings['icon_opacity'] = self.settings.get('icon_opacity', 0)
        settings['icon_color_opacity'] = self.settings.get('icon_color_opacity', 0)
        self._refresh_viewport_filter(self.active_view)
        if not getattr(self.canvas, 'is_opengl_view', False):
            self.canvas.configure(background=settings['background_color'])
        self.zoom = settings['zoom']
        if getattr(self.canvas, 'is_opengl_view', False):
            self.canvas.set_zoom(self.zoom)
        self.x.set(self.active_view['selection'][0])
        self.y.set(self.active_view['selection'][1])
        self.w.set(self.active_view['selection'][2])
        self.h.set(self.active_view['selection'][3])
        fields = self.active_view.get('entry_fields', {})
        self.section.set(fields.get('name', self.selected_name or ''))
        self.entry_x.set(fields.get('x', 0))
        self.entry_y.set(fields.get('y', 0))
        self.entry_w.set(fields.get('w', 1))
        self.entry_h.set(fields.get('h', 1))
        self._loading_view_settings = False
        self.active_view['zoom_label'].configure(text=f'{round(self.zoom * 100)}%')
        self.texture.set(self.image_path.name)
        config_path = self.active_view.get('current_editor_config_path') or self.active_view.get('config_path')
        self.current_editor_config_path = config_path
        self.config_file.set(config_path.name if config_path else '')
        self._refresh_entry_list()
        self.redraw()
        self.show_entries_for_selection()
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()

    def set_zoom(self, zoom):
        self.zoom = max(0.15, min(3.0, zoom))
        if self.active_view and getattr(self.active_view.get('canvas'), 'is_opengl_view', False):
            self.active_view['canvas'].set_zoom(self.zoom)
        if self.active_view:
            self.active_view['zoom_label'].configure(text=f'{round(self.zoom * 100)}%')
            self.active_view['settings']['zoom'] = self.zoom
            # Retain prior zoom levels in the bounded tile LRU cache so they
            # can be reused when the user reverses or revisits a zoom level.
            self._save_settings()
        self.redraw()

    def set_zoom_at(self, zoom, event):
        if not self.active_view or event.widget != self.canvas:
            return
        old_zoom = self.zoom
        new_zoom = max(0.15, min(3.0, zoom))
        if abs(new_zoom - old_zoom) < 1e-9:
            return 'break'
        image_x = self.canvas.canvasx(event.x) / old_zoom
        image_y = self.canvas.canvasy(event.y) / old_zoom
        self.zoom = new_zoom
        self.active_view['zoom_label'].configure(text=f'{round(self.zoom * 100)}%')
        self.active_view['settings']['zoom'] = self.zoom
        self.redraw()
        target_x = max(0.0, image_x * new_zoom - event.x)
        target_y = max(0.0, image_y * new_zoom - event.y)
        if getattr(self.canvas, 'is_opengl_view', False):
            offset_x, offset_y = self.canvas._center_offset()
            self.canvas.set_view_origin(
                image_x * new_zoom + offset_x - event.x,
                image_y * new_zoom + offset_y - event.y
            )
        else:
            region = self.canvas.cget('scrollregion').split()
            if len(region) == 4:
                rw = max(1.0, float(region[2]) - float(region[0]))
                rh = max(1.0, float(region[3]) - float(region[1]))
                self.canvas.xview_moveto(min(1.0, target_x / rw))
                self.canvas.yview_moveto(min(1.0, target_y / rh))
        self._schedule_zoom_settings_save()
        return 'break'

    def _flush_pending_zoom(self):
        self._zoom_after_id = None
        event = self._pending_zoom_event
        zoom = self._pending_zoom
        self._pending_zoom_event = None
        self._pending_zoom = None
        if event is not None and zoom is not None and self.active_view and event.widget == self.canvas:
            self.set_zoom_at(zoom, event)

    def on_canvas_mousewheel(self, event):
        if not self.active_view or event.widget != self.canvas:
            return 'break'
        if getattr(event, 'num', None) == 4:
            steps = 1
        elif getattr(event, 'num', None) == 5:
            steps = -1
        else:
            delta = getattr(event, 'delta', 0)
            if not delta:
                return 'break'
            steps = delta / 120.0

        # Accumulate wheel input, but apply it on the next UI frame instead
        # of waiting until the wheel has been idle. Keeping one scheduled flush
        # coalesces high-frequency events without adding continuous-scroll lag.
        base_zoom = self._pending_zoom if self._pending_zoom is not None else self.zoom
        self._pending_zoom = max(0.15, min(3.0, base_zoom * (1.1 ** steps)))
        self._pending_zoom_event = event
        if self._zoom_after_id is None:
            self._zoom_after_id = self.root.after(16, self._flush_pending_zoom)
        return 'break'

    def on_canvas_fit(self, event=None):
        if not self.active_view:
            return 'break'
        image = self.active_view['image']
        vw, vh = max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())
        fit_zoom = min(vw / image.width, vh / image.height)
        self.set_zoom(max(0.15, min(3.0, fit_zoom)))
        # Reset the scroll origin; the OpenGL viewport centers textures that
        # are smaller than the available canvas area.
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self._schedule_zoom_settings_save()
        return 'break'

    def on_canvas_pan_start(self, event):
        if not self.active_view or event.widget != self.canvas:
            return
        self.canvas.scan_mark(event.x, event.y)
        self.canvas.configure(cursor='fleur')
        return 'break'

    def on_canvas_pan_motion(self, event):
        if not self.active_view or event.widget != self.canvas:
            return
        self.canvas.scan_dragto(event.x, event.y, gain=1)
        return 'break'

    def on_canvas_pan_end(self, event):
        if event.widget == self.canvas:
            self.canvas.configure(cursor='crosshair')
        return 'break'

    def _on_canvas_xscroll(self, view, scrollbar, *args):
        scrollbar.set(*args)
        self._schedule_viewport_render(view)

    def _on_canvas_yscroll(self, view, scrollbar, *args):
        scrollbar.set(*args)
        self._schedule_viewport_render(view)

    def _schedule_viewport_render(self, view=None):
        view = view or self.active_view
        if not view or not view.get('canvas'):
            return
        if getattr(view['canvas'], 'is_opengl_view', False):
            view['canvas'].request_render()
            return
        if view.get('viewport_render_after_id') is not None:
            return
        try:
            view['viewport_render_after_id'] = self.root.after_idle(
                lambda v=view: self._render_visible_tiles(v))
        except tk.TclError:
            view['viewport_render_after_id'] = None

    def _invalidate_render_cache(self, view):
        view['tile_photo_cache'].clear()
        canvas = view.get('canvas')
        if getattr(canvas, 'is_opengl_view', False):
            canvas.invalidate_texture()

    def _render_visible_tiles(self, view):
        view['viewport_render_after_id'] = None
        canvas = view.get('canvas')
        if not canvas or not canvas.winfo_exists() or view is not self.active_view:
            return
        if getattr(canvas, 'is_opengl_view', False):
            self.update_selection_rect()
            canvas.request_render()
            return
        image = view.get('display_image', view['image'])
        zoom = self.zoom

        # Render into a fixed 384x384 canvas-space tile grid at every zoom.
        # The source crop changes with zoom, but each PhotoImage stays a
        # predictable size. This avoids the old zoom-dependent source tile
        # boundaries and keeps the number and size of viewport images stable.
        render_tile = 384
        canvas_width = max(1, canvas.winfo_width())
        canvas_height = max(1, canvas.winfo_height())
        left = max(0.0, canvas.canvasx(0))
        top = max(0.0, canvas.canvasy(0))
        image_right = image.width * zoom
        image_bottom = image.height * zoom
        right = min(image_right, canvas.canvasx(canvas_width))
        bottom = min(image_bottom, canvas.canvasy(canvas_height))
        if right <= left or bottom <= top:
            return

        first_x = max(0, int(left // render_tile))
        first_y = max(0, int(top // render_tile))
        last_x = min(int((image_right - 1e-9) // render_tile),
                     int(max(0.0, right - 1e-9) // render_tile))
        last_y = min(int((image_bottom - 1e-9) // render_tile),
                     int(max(0.0, bottom - 1e-9) // render_tile))
        needed = set()
        cache = view['tile_photo_cache']
        items = view['visible_tile_items']

        for ty in range(first_y, last_y + 1):
            for tx in range(first_x, last_x + 1):
                key = (round(zoom, 6), tx, ty)
                needed.add(key)
                photo = cache.get(key)
                canvas_x = tx * render_tile
                canvas_y = ty * render_tile
                display_width = min(render_tile, max(1, int(round(image_right)) - canvas_x))
                display_height = min(render_tile, max(1, int(round(image_bottom)) - canvas_y))

                if photo is None:
                    # Adjacent crops share rounded source boundaries, avoiding
                    # gaps or duplicated source pixels between rendered tiles.
                    x0 = max(0, min(image.width - 1, int(round(canvas_x / zoom))))
                    y0 = max(0, min(image.height - 1, int(round(canvas_y / zoom))))
                    x1 = max(x0 + 1, min(image.width,
                                         int(round((canvas_x + display_width) / zoom))))
                    y1 = max(y0 + 1, min(image.height,
                                         int(round((canvas_y + display_height) / zoom))))
                    crop = image.crop((x0, y0, x1, y1))
                    if crop.size != (display_width, display_height):
                        crop = crop.resize((display_width, display_height),
                                           Image.Resampling.NEAREST)
                    photo = ImageTk.PhotoImage(crop)
                    cache[key] = photo
                else:
                    cache.move_to_end(key)

                item = items.get(key)
                if item is None:
                    item = canvas.create_image(canvas_x, canvas_y, image=photo,
                                               anchor='nw', tags=('texture-tile',))
                    items[key] = item
                else:
                    canvas.coords(item, canvas_x, canvas_y)
                    canvas.itemconfigure(item, image=photo)

        for key, item in list(items.items()):
            if key not in needed:
                canvas.delete(item)
                del items[key]

        # Bound cached PhotoImages while retaining all currently displayed tiles.
        visible_keys = set(items)
        while len(cache) > 64:
            oldest = next(iter(cache))
            if oldest in visible_keys:
                cache.move_to_end(oldest)
                if all(item in visible_keys for item in cache):
                    break
            else:
                del cache[oldest]

        self._update_grid_items(view)
        self.update_selection_rect()

    def _update_grid_items(self, view):
        canvas = view['canvas']
        if getattr(canvas, 'is_opengl_view', False):
            canvas.request_render()
            return
        image = view['image']
        tile = max(1, self.tile.get())
        cols = max(1, self.grid_cols.get())
        rows = max(1, self.grid_rows.get())
        vertical = view['grid_vertical_items']
        horizontal = view['grid_horizontal_items']

        while len(vertical) < cols + 1:
            vertical.append(canvas.create_line(0, 0, 0, 0,
                                               fill=self.settings.get('grid_color', '#1A1A1A'),
                                               width=1, tags=('grid-line',)))
        while len(horizontal) < rows + 1:
            horizontal.append(canvas.create_line(0, 0, 0, 0,
                                                 fill=view['settings'].get('grid_color', '#1A1A1A'),
                                                 width=1, tags=('grid-line',)))
        grid_color = self.settings.get('grid_color', '#1A1A1A')
        for col, item in enumerate(vertical):
            x = col * tile * self.zoom
            canvas.coords(item, x, 0, x, min(rows * tile, image.height) * self.zoom)
            canvas.itemconfigure(item, fill=grid_color,
                                 state='normal' if self.grid_visible.get()
                                 and col <= cols else 'hidden')
        for row, item in enumerate(horizontal):
            y = row * tile * self.zoom
            canvas.coords(item, 0, y, min(cols * tile, image.width) * self.zoom, y)
            canvas.itemconfigure(item, fill=grid_color,
                                 state='normal' if self.grid_visible.get()
                                 and row <= rows else 'hidden')
        canvas.tag_raise('grid-line')

    def redraw(self):
        if not self.active_view:
            return
        image = self.active_view['image']
        width = max(1, int(image.width * self.zoom))
        height = max(1, int(image.height * self.zoom))
        if getattr(self.canvas, 'is_opengl_view', False):
            self.canvas.set_content_size(width, height)
            self.canvas.set_zoom(self.zoom)
        else:
            self.canvas.configure(scrollregion=(0, 0, width, height))
        self._update_grid_items(self.active_view)
        self._render_visible_tiles(self.active_view)

    def canvas_to_cell(self, canvas, cx, cy):
        ix = canvas.canvasx(cx) / self.zoom
        iy = canvas.canvasy(cy) / self.zoom
        tile = max(1, self.tile.get())
        return int(ix // tile), int(iy // tile)

    def _tile_clipboard_allowed(self, event):
        widget = getattr(event, 'widget', None)
        if widget is not None and isinstance(widget, (tk.Entry, tk.Text, ttk.Entry, ttk.Spinbox, tk.Spinbox)):
            return False
        return bool(self.active_view)

    def _shortcut_copy_tiles(self, event):
        if self._tile_clipboard_allowed(event):
            self.copy_selected_tiles()
            return 'break'

    def _shortcut_cut_tiles(self, event):
        if self._tile_clipboard_allowed(event):
            self.cut_selected_tiles()
            return 'break'

    def _shortcut_paste_tiles(self, event):
        if self._tile_clipboard_allowed(event):
            self.paste_tiles()
            return 'break'

    def _shortcut_undo(self, event):
        widget = getattr(event, 'widget', None)
        if widget is not None and isinstance(widget, (tk.Entry, tk.Text, ttk.Entry, ttk.Spinbox, tk.Spinbox)):
            return None
        if self.active_view and self.undo():
            return 'break'

    def _shortcut_redo(self, event):
        widget = getattr(event, 'widget', None)
        if widget is not None and isinstance(widget, (tk.Entry, tk.Text, ttk.Entry, ttk.Spinbox, tk.Spinbox)):
            return None
        if self.active_view and self.redo():
            return 'break'

    def _shortcut_close_tab(self, event=None):
        """Close the selected file tab on the currently active main page."""
        selected_page = self.main_tabs.select()
        if selected_page == str(self.editor_page):
            selected_tab = self.texture_tabs.select()
            if not selected_tab:
                return None
            frame = self.texture_tabs.nametowidget(selected_tab)
            key = next((key for key, view in self.texture_views.items()
                        if view.get('frame') == frame), None)
            if key is not None:
                self.close_texture_tab(key, frame)
                return 'break'
        elif selected_page == str(self.data_page):
            selected_tab = self.config_tabs.select()
            if not selected_tab:
                return None
            frame = self.config_tabs.nametowidget(selected_tab)
            doc = next((doc for doc in self.config_documents.values()
                        if doc.get('frame') == frame), None)
            if doc is not None:
                self.close_config_tab(doc)
                return 'break'
        return None

    def _push_history(self, view, record):
        if self._history_busy:
            return
        history = view.setdefault('history', [])
        index = view.setdefault('history_index', 0)
        del history[index:]
        history.append(record)
        view['history_index'] = len(history)
        self._refresh_history_dirty_state(view)

    def _refresh_history_dirty_state(self, view):
        applied = view.get('history', [])[:view.get('history_index', 0)]
        view['image_modified'] = any(item.get('kind') in ('image', 'image_entries') for item in applied)
        saved_entries = view.get('saved_entries_snapshot', {})
        view['entries_modified'] = bool(view.get('base_entries_modified', False)) or (
            view.get('entries', {}) != saved_entries
        )

    def _entry_state_snapshot(self, view):
        return {'entries': copy.deepcopy(view.get('entries', {})),
                'entry_sources': copy.deepcopy(view.get('entry_sources', {})),
                'selected_name': view.get('selected_name')}

    def _record_entry_change(self, view, before, label):
        after = self._entry_state_snapshot(view)
        self._push_history(view, {'kind': 'entries', 'label': label,
                                  'before': before, 'after': after})

    def _apply_history_record(self, view, record, use_after):
        self._history_busy = True
        try:
            if record['kind'] in ('image', 'image_entries'):
                patch = record['after'] if use_after else record['before']
                view['image'].paste(patch, (record['bounds'][0], record['bounds'][1]))
                view['photo'] = None
                view['photo_zoom'] = None
                self._refresh_viewport_filter(view, force=True)
            if record['kind'] == 'image_entries':
                state = record['entries_after'] if use_after else record['entries_before']
                view['entries'] = copy.deepcopy(state['entries'])
                view['entry_sources'] = copy.deepcopy(state['entry_sources'])
                view['selected_name'] = state['selected_name']
            elif record['kind'] == 'entries':
                state = record['after'] if use_after else record['before']
                view['entries'] = copy.deepcopy(state['entries'])
                view['entry_sources'] = copy.deepcopy(state['entry_sources'])
                view['selected_name'] = state['selected_name']
            self._refresh_history_dirty_state(view)
        finally:
            self._history_busy = False
        if self.active_view is view:
            self.image = view['image']
            self._refresh_entry_list()
            self.show_entries_for_selection()
            self.redraw()

    def undo(self):
        view = self.active_view
        if not view or view.get('history_index', 0) <= 0:
            return False
        index = view['history_index'] - 1
        record = view['history'][index]
        self._apply_history_record(view, record, False)
        view['history_index'] = index
        self._refresh_history_dirty_state(view)
        self._set_status(f'Undid {record.get("label", "edit")}')
        return True

    def redo(self):
        view = self.active_view
        if not view or view.get('history_index', 0) >= len(view.get('history', [])):
            return False
        index = view['history_index']
        record = view['history'][index]
        self._apply_history_record(view, record, True)
        view['history_index'] = index + 1
        self._refresh_history_dirty_state(view)
        self._set_status(f'Redid {record.get("label", "edit")}')
        return True

    def _entries_in_tile_region(self, view, x, y, w, h):
        contained, partial = [], []
        for name, entry in view.get('entries', {}).items():
            ex, ey = int(entry.get('x', 0)), int(entry.get('y', 0))
            ew, eh = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
            if ex < x + w and x < ex + ew and ey < y + h and y < ey + eh:
                item = {'name': name, 'entry': copy.deepcopy(entry),
                        'sources': copy.deepcopy(view.get('entry_sources', {}).get(name, set()))}
                if x <= ex and y <= ey and ex + ew <= x + w and ey + eh <= y + h:
                    contained.append(item)
                else:
                    partial.append(item)
        return contained, partial

    def _confirm_tile_overwrite(self, x, y, w, h, action):
        if not self.active_view:
            return False
        contained, partial = self._entries_in_tile_region(self.active_view, x, y, w, h)
        affected = contained + partial
        if not affected:
            return True
        preview = ', '.join(sorted(item['name'] for item in affected)[:8])
        if len(affected) > 8:
            preview += f', and {len(affected) - 8} more'
        return messagebox.askyesno(
            'Configured entries use these tiles',
            f'{action} overlaps tiles referenced by {len(affected)} configured entr(y/ies):\n\n'
            f'{preview}\n\nContinue?'
        )

    def _selected_tile_pixels(self):
        if not self.active_view:
            return None
        try:
            x, y = max(0, int(self.x.get())), max(0, int(self.y.get()))
            w, h = max(1, int(self.w.get())), max(1, int(self.h.get()))
            tile = max(1, int(self.tile.get()))
        except (tk.TclError, TypeError, ValueError):
            messagebox.showwarning('Invalid selection', 'The selected tile coordinates are invalid.')
            return None
        left, top = x * tile, y * tile
        right = min((x + w) * tile, self.image.width)
        bottom = min((y + h) * tile, self.image.height)
        if left >= right or top >= bottom:
            messagebox.showwarning('Invalid selection', 'The selected area is outside the texture.')
            return None
        return (x, y, w, h, tile, (left, top, right, bottom))

    def copy_selected_tiles(self):
        selected = self._selected_tile_pixels()
        if selected is None:
            return
        x, y, w, h, tile, bounds = selected
        self.tile_clipboard = {
            'image': self.active_view['image'].crop(bounds).copy(),
            'width_tiles': w,
            'height_tiles': h,
            'tile_size': tile,
            'source_key': self.active_texture_path,
            'source_x': x,
            'source_y': y,
            'cut': False,
            'entries': copy.deepcopy(self._entries_in_tile_region(self.active_view, x, y, w, h)[0]),
        }
        self._set_status(f'Copied {w}×{h} tile area — available in any Editor tab')

    def _entry_region_is_transparent(self, view, entry, tile_size):
        left = max(0, int(entry.get('x', 0)) * tile_size)
        top = max(0, int(entry.get('y', 0)) * tile_size)
        right = min(view['image'].width,
                    (int(entry.get('x', 0)) + max(1, int(entry.get('w', 1)))) * tile_size)
        bottom = min(view['image'].height,
                     (int(entry.get('y', 0)) + max(1, int(entry.get('h', 1)))) * tile_size)
        if left >= right or top >= bottom:
            return True
        region = view['image'].crop((left, top, right, bottom))
        if region.mode != 'RGBA':
            region = region.convert('RGBA')
        return region.getchannel('A').getbbox() is None

    def cut_selected_tiles(self):
        selected = self._selected_tile_pixels()
        if selected is None:
            return
        x, y, w, h, tile, bounds = selected
        contained, partial = self._entries_in_tile_region(self.active_view, x, y, w, h)
        if partial:
            preview = ', '.join(sorted(item['name'] for item in partial)[:8])
            if len(partial) > 8:
                preview += f', and {len(partial) - 8} more'
            if not messagebox.askyesno(
                    'Partially selected configured entries',
                    f'{len(partial)} configured entr(y/ies) extend beyond the selected cut area:\n\n'
                    f'{preview}\n\nOnly part of these entries would be cut. Their definitions will remain '
                    'unchanged, but some referenced pixels will be removed. This may indicate that you '
                    'missed tiles. Proceed anyway?'):
                return
        # Cutting must preserve transparency even when the source atlas was RGB.
        # Otherwise Pillow discards the transparent fill and the checker sees
        # the cleared area as opaque black pixels.
        if self.active_view['image'].mode != 'RGBA':
            self.active_view['image'] = self.active_view['image'].convert('RGBA')
            self.image = self.active_view['image']
            if getattr(self.active_view.get('canvas'), 'is_opengl_view', False):
                self.active_view['canvas'].set_image(self.active_view['image'])
        before = self.active_view['image'].crop(bounds).copy()
        entries_before = self._entry_state_snapshot(self.active_view)
        self.tile_clipboard = {
            'image': before.copy(),
            'width_tiles': w,
            'height_tiles': h,
            'tile_size': tile,
            'source_key': self.active_texture_path,
            'source_x': x,
            'source_y': y,
            'cut': True,
            'entries': copy.deepcopy(contained),
        }
        # Keep configured entry definitions at their original coordinates.
        # The cut removes pixels, not the config assignment: Check entries must
        # be able to report that the now-empty atlas region is still referenced.
        self.active_view['image'].paste((0, 0, 0, 0), bounds)
        after = self.active_view['image'].crop(bounds).copy()
        entries_after = self._entry_state_snapshot(self.active_view)
        self._push_history(self.active_view, {'kind': 'image_entries', 'label': 'cut tiles',
                                              'bounds': bounds, 'before': before, 'after': after,
                                              'entries_before': entries_before, 'entries_after': entries_after})
        self.active_view['photo'] = None
        self.active_view['photo_zoom'] = None
        self._refresh_viewport_filter(self.active_view, force=True)
        self.image = self.active_view['image']
        self._refresh_entry_list()
        self.redraw()
        self.show_entries_for_selection()
        self._set_status(f'Cut {w}×{h} tile area — paste it into any compatible Editor tab')

    def paste_tiles(self):
        if not self.active_view or not self.tile_clipboard:
            if self.active_view:
                messagebox.showinfo('Clipboard empty', 'Copy or cut a tile area first.')
            return
        clip = self.tile_clipboard
        try:
            tile = max(1, int(self.tile.get()))
            x, y = max(0, int(self.x.get())), max(0, int(self.y.get()))
        except (tk.TclError, TypeError, ValueError):
            messagebox.showwarning('Invalid destination', 'Enter valid destination tile coordinates.')
            return
        if tile != clip['tile_size']:
            messagebox.showwarning(
                'Incompatible tile size',
                f'The copied area uses {clip["tile_size"]} px tiles, but this tab uses {tile} px tiles. '
                'Set both tabs to the same Tile size before pasting.'
            )
            return
        max_x = max(0, self.image.width // tile - clip['width_tiles'])
        max_y = max(0, self.image.height // tile - clip['height_tiles'])
        if x > max_x or y > max_y:
            messagebox.showwarning('Paste outside texture', 'The selected destination does not have enough room for this tile area.')
            return
        self.cancel_move_preview()
        self.move_preview = {
            'operation': 'paste',
            'source_key': self.active_texture_path,
            'source_x': int(clip.get('source_x', 0)),
            'source_y': int(clip.get('source_y', 0)),
            'width_tiles': clip['width_tiles'],
            'height_tiles': clip['height_tiles'],
            'tile_size': tile,
            'image': clip['image'].copy(),
            'entries': copy.deepcopy(clip.get('entries', [])),
            'destination_x': x,
            'destination_y': y,
        }
        self._update_move_preview()
        self._set_status('Paste preview: position the tiles, then click to place. Press Esc to cancel.')

    def _commit_paste_preview(self, clip):
        tile = clip['tile_size']
        x, y = clip['destination_x'], clip['destination_y']
        left, top = x * tile, y * tile
        right, bottom = left + clip['image'].width, top + clip['image'].height
        if right > self.image.width or bottom > self.image.height:
            messagebox.showwarning('Paste outside texture', 'The selected destination does not have enough room for this tile area.')
            return
        if not self._confirm_tile_overwrite(x, y, clip['width_tiles'], clip['height_tiles'], 'Pasting'):
            return
        dest_bounds = (left, top, right, bottom)
        before = self.image.crop(dest_bounds).copy()
        entries_before = self._entry_state_snapshot(self.active_view)
        self.image.paste(clip['image'], (left, top))
        transferred = []
        for item in clip.get('entries', []):
            name = item['name']
            entry = copy.deepcopy(item['entry'])
            entry['x'] = x + int(entry.get('x', 0)) - int(clip.get('source_x', 0))
            entry['y'] = y + int(entry.get('y', 0)) - int(clip.get('source_y', 0))
            entry['texture'] = self._texture_with_extension(self.active_view['path'].name)
            self.entries[name] = entry
            existing_sources = set(self.entry_sources.get(name, set()))
            transferred_sources = set(item.get('sources', set()))
            self.entry_sources[name] = existing_sources | transferred_sources
            transferred.append(name)
        if transferred:
            self.selected_name = transferred[-1]
            self.section.set(transferred[-1])
        after = self.image.crop(dest_bounds).copy()
        entries_after = self._entry_state_snapshot(self.active_view)
        self._push_history(self.active_view, {'kind': 'image_entries', 'label': 'paste tiles',
                                              'bounds': dest_bounds, 'before': before, 'after': after,
                                              'entries_before': entries_before, 'entries_after': entries_after})
        self.active_view['photo'] = None
        self.active_view['photo_zoom'] = None
        self._refresh_viewport_filter(self.active_view, force=True)
        self.x.set(x)
        self.y.set(y)
        self.w.set(clip['width_tiles'])
        self.h.set(clip['height_tiles'])
        self.active_view['selection'] = (x, y, clip['width_tiles'], clip['height_tiles'])
        self.cancel_move_preview()
        self._refresh_entry_list()
        self.show_entries_for_selection()
        self.redraw()
        self._set_status(f'Pasted {clip["width_tiles"]}×{clip["height_tiles"]} tile area into {self.image_path.name}')
        if self.tile_clipboard and self.tile_clipboard.get('cut'):
            self.tile_clipboard['cut'] = False

    def _shortcut_cancel_move(self, event=None):
        if self.move_preview:
            self.cancel_move_preview()
            return 'break'

    def begin_move_tiles(self):
        selected = self._selected_tile_pixels()
        if selected is None:
            return
        x, y, w, h, tile, bounds = selected
        contained, partial = self._entries_in_tile_region(self.active_view, x, y, w, h)
        if partial:
            names = ', '.join(sorted(item['name'] for item in partial)[:8])
            if len(partial) > 8:
                names += f', and {len(partial) - 8} more'
            if not messagebox.askyesno(
                    'Partially selected configured entries',
                    f'{len(partial)} configured entr(y/ies) extend beyond the selected move area:\n\n'
                    f'{names}\n\nOnly the selected pixels will move. Their definitions will remain '
                    'unchanged unless their remaining pixels are later removed. Continue?'):
                return
        self.cancel_move_preview()
        self.move_preview = {
            'operation': 'move',
            'source_key': self.active_texture_path,
            'source_x': x, 'source_y': y, 'width_tiles': w, 'height_tiles': h,
            'tile_size': tile, 'image': self.active_view['image'].crop(bounds).copy(),
            'entries': copy.deepcopy(contained), 'destination_x': x, 'destination_y': y,
        }
        self._update_move_preview()
        self._set_status('Move preview: position the tiles, then click to place. Press Esc to cancel.')

    def cancel_move_preview(self):
        if self.canvas:
            if getattr(self.canvas, 'is_opengl_view', False):
                if self.active_view:
                    self.active_view['move_overlay'] = None
                self.canvas.request_render()
            else:
                self.canvas.delete('move-preview')
        self.move_preview = None
        self.move_preview_photo = None

    def on_canvas_motion(self, event):
        if not self.move_preview or not self.active_view or event.widget != self.canvas:
            return
        clip = self.move_preview
        cx, cy = self.canvas_to_cell(event.widget, event.x, event.y)
        max_x = max(0, self.image.width // clip['tile_size'] - clip['width_tiles'])
        max_y = max(0, self.image.height // clip['tile_size'] - clip['height_tiles'])
        clip['destination_x'] = max(0, min(max_x, cx))
        clip['destination_y'] = max(0, min(max_y, cy))
        self._update_move_preview()

    def _update_move_preview(self):
        if not self.canvas:
            return
        if getattr(self.canvas, 'is_opengl_view', False):
            clip = self.move_preview
            if not clip or clip.get('source_key') != self.active_texture_path:
                self.active_view['move_overlay'] = None
            else:
                tile=clip['tile_size']; x=clip['destination_x']; y=clip['destination_y']
                left,top=x*tile*self.zoom,y*tile*self.zoom
                right=left+clip['image'].width*self.zoom
                bottom=top+clip['image'].height*self.zoom
                self.active_view['move_overlay']={'image':clip['image'],'left':left,'top':top,
                    'right':right,'bottom':bottom,'rect':(left,top,right,bottom)}
            self.canvas.request_render()
            return
        self.canvas.delete('move-preview')
        clip = self.move_preview
        if not clip or clip.get('source_key') != self.active_texture_path:
            return
        tile = clip['tile_size']
        x, y = clip['destination_x'], clip['destination_y']
        left, top = x * tile * self.zoom, y * tile * self.zoom
        right = left + clip['image'].width * self.zoom
        bottom = top + clip['image'].height * self.zoom
        preview = clip['image'].convert('RGBA').copy()
        alpha = preview.getchannel('A').point(lambda value: int(value * 0.55))
        preview.putalpha(alpha)
        size = (max(1, int(round(preview.width * self.zoom))),
                max(1, int(round(preview.height * self.zoom))))
        if size != preview.size:
            preview = preview.resize(size, Image.Resampling.NEAREST)
        self.move_preview_photo = ImageTk.PhotoImage(preview)
        self.canvas.create_image(left, top, image=self.move_preview_photo, anchor='nw', tags='move-preview')
        self.canvas.create_rectangle(left, top, right, bottom, outline='#35d05b', width=3,
                                     tags='move-preview')
        self.canvas.tag_raise('move-preview')

    def commit_move_preview(self, event):
        clip = self.move_preview
        if not clip or clip.get('source_key') != self.active_texture_path:
            self.cancel_move_preview()
            return
        self.on_canvas_motion(event)
        clip = self.move_preview
        if clip.get('operation') == 'paste':
            self._commit_paste_preview(clip)
            return
        tile = clip['tile_size']
        sx, sy = clip['source_x'], clip['source_y']
        dx, dy = clip['destination_x'], clip['destination_y']
        if (sx, sy) == (dx, dy):
            self.cancel_move_preview()
            self.redraw()
            self._set_status('Move cancelled — destination is unchanged')
            return
        source = (sx * tile, sy * tile,
                  sx * tile + clip['image'].width, sy * tile + clip['image'].height)
        dest = (dx * tile, dy * tile, dx * tile + clip['image'].width,
                dy * tile + clip['image'].height)
        if dest[2] > self.image.width or dest[3] > self.image.height:
            messagebox.showwarning('Move outside texture', 'The destination does not have enough room.')
            return
        if not self._confirm_tile_overwrite(dx, dy, clip['width_tiles'], clip['height_tiles'], 'Moving'):
            return
        bounds = (min(source[0], dest[0]), min(source[1], dest[1]),
                  max(source[2], dest[2]), max(source[3], dest[3]))
        before = self.image.crop(bounds).copy()
        entries_before = self._entry_state_snapshot(self.active_view)
        # Clear the source only after retaining its pixels in the preview copy.
        self.image.paste((0, 0, 0, 0), source)
        self.image.paste(clip['image'], (dest[0], dest[1]))

        # Remove definitions fully contained in either overwritten region, then
        # transfer the moved definitions with their source references intact.
        src_contained, src_partial = self._entries_in_tile_region(
            self.active_view, sx, sy, clip['width_tiles'], clip['height_tiles'])
        dst_contained, dst_partial = self._entries_in_tile_region(
            self.active_view, dx, dy, clip['width_tiles'], clip['height_tiles'])
        moved_names = {item['name'] for item in clip.get('entries', [])}
        for item in src_contained + dst_contained:
            if item['name'] not in moved_names:
                self.entries.pop(item['name'], None)
                self.entry_sources.pop(item['name'], None)
        for item in src_partial + dst_partial:
            name = item['name']
            entry = self.entries.get(name)
            if entry and self._entry_region_is_transparent(self.active_view, entry, tile):
                self.entries.pop(name, None)
                self.entry_sources.pop(name, None)
        transferred = []
        for item in clip.get('entries', []):
            name = item['name']
            entry = copy.deepcopy(item['entry'])
            entry['x'] = dx + int(entry.get('x', 0)) - sx
            entry['y'] = dy + int(entry.get('y', 0)) - sy
            entry['texture'] = self._texture_with_extension(self.active_view['path'].name)
            self.entries[name] = entry
            self.entry_sources[name] = set(item.get('sources', set()))
            transferred.append(name)
        if transferred:
            self.selected_name = transferred[-1]
            self.section.set(transferred[-1])
        elif self.selected_name and self.selected_name not in self.entries:
            self.selected_name = None
            self.section.set('')
        after = self.image.crop(bounds).copy()
        entries_after = self._entry_state_snapshot(self.active_view)
        self._push_history(self.active_view, {'kind': 'image_entries', 'label': 'move tiles',
                                              'bounds': bounds, 'before': before, 'after': after,
                                              'entries_before': entries_before, 'entries_after': entries_after})
        self.active_view['photo'] = None
        self.active_view['photo_zoom'] = None
        self._refresh_viewport_filter(self.active_view, force=True)
        self.x.set(dx)
        self.y.set(dy)
        self.w.set(clip['width_tiles'])
        self.h.set(clip['height_tiles'])
        self.active_view['selection'] = (dx, dy, clip['width_tiles'], clip['height_tiles'])
        self.cancel_move_preview()
        self._refresh_entry_list()
        self.show_entries_for_selection()
        self.redraw()
        self._set_status(f'Moved {clip["width_tiles"]}×{clip["height_tiles"]} tile area')

    def on_press(self, event):
        if not self.active_view or event.widget != self.canvas:
            return
        if self.move_preview:
            self.commit_move_preview(event)
            return 'break'
        self.drag_start = self.canvas_to_cell(event.widget, event.x, event.y)
        self.x.set(self.drag_start[0])
        self.y.set(self.drag_start[1])
        self.w.set(1)
        self.h.set(1)
        self.update_selection_rect()

    def on_drag(self, event):
        if self.drag_start is None or event.widget != self.canvas:
            return
        cx, cy = self.canvas_to_cell(event.widget, event.x, event.y)
        sx, sy = self.drag_start
        cols = max(1, self.grid_cols.get())
        rows = max(1, self.grid_rows.get())
        ex = max(0, min(cols - 1, cx))
        ey = max(0, min(rows - 1, cy))
        sx = max(0, min(cols - 1, sx))
        sy = max(0, min(rows - 1, sy))
        self.x.set(min(sx, ex))
        self.y.set(min(sy, ey))
        self.w.set(abs(ex - sx) + 1)
        self.h.set(abs(ey - sy) + 1)
        self.update_selection_rect()

    def on_release(self, event):
        if self.drag_start is not None and event.widget == self.canvas:
            start = self.drag_start
            end = self.canvas_to_cell(event.widget, event.x, event.y)
            self.on_drag(event)
            if end == start:
                self.show_entries_for_selection()
        self.drag_start = None

    def update_selection_from_fields(self):
        if not self.active_view:
            return
        self.update_selection_rect()
        self.active_view['selection'] = (self.x.get(), self.y.get(), self.w.get(), self.h.get())
        self.show_entries_for_selection()

    def _update_opengl_selection_overlay(self):
        tile = max(1, self.tile.get())
        image = self.active_view['image']
        x,y = max(0,self.x.get()),max(0,self.y.get())
        w,h = max(1,self.w.get()),max(1,self.h.get())
        x1,y1=x*tile*self.zoom,y*tile*self.zoom
        x2=min((x+w)*tile,image.width)*self.zoom
        y2=min((y+h)*tile,image.height)*self.zoom
        ov={'selection':(x1,y1,x2,y2),'entry':None,'overlaps':[]}
        if self.selected_name in self.entries:
            entry=self.entries[self.selected_name]
            ex,ey=max(0,int(entry.get('x',0))),max(0,int(entry.get('y',0)))
            ew,eh=max(1,int(entry.get('w',1))),max(1,int(entry.get('h',1)))
            a,b=ex*tile*self.zoom,ey*tile*self.zoom
            c=min((ex+ew)*tile,image.width)*self.zoom
            d=min((ey+eh)*tile,image.height)*self.zoom
            ov['entry']=(a,b,c,d)
            if abs(y1-b)<.01 and min(x2,c)>max(x1,a): ov['overlaps'].append((max(x1,a),y1,min(x2,c),y1))
            if abs(y2-d)<.01 and min(x2,c)>max(x1,a): ov['overlaps'].append((max(x1,a),y2,min(x2,c),y2))
            if abs(x1-a)<.01 and min(y2,d)>max(y1,b): ov['overlaps'].append((x1,max(y1,b),x1,min(y2,d)))
            if abs(x2-c)<.01 and min(y2,d)>max(y1,b): ov['overlaps'].append((x2,max(y1,b),x2,min(y2,d)))
        self.active_view['selection_overlay']=ov

    def update_selection_rect(self):
        if not self.active_view:
            return
        if getattr(self.canvas, 'is_opengl_view', False):
            self._update_opengl_selection_overlay()
            self._update_move_preview()
            self.canvas.request_render()
            return
        self.canvas.delete('selection')
        tile = max(1, self.tile.get())
        x, y = max(0, self.x.get()), max(0, self.y.get())
        w, h = max(1, self.w.get()), max(1, self.h.get())
        x1, y1 = x * tile * self.zoom, y * tile * self.zoom
        x2 = min((x + w) * tile, self.image.width) * self.zoom
        y2 = min((y + h) * tile, self.image.height) * self.zoom
        self.canvas.create_rectangle(x1, y1, x2, y2, outline=self.settings.get('selected_tile_color', '#36A8FF'), width=3, tags='selection')
        self.canvas.delete('selected-entry')
        if self.selected_name in self.entries:
            entry = self.entries[self.selected_name]
            ex, ey = max(0, int(entry.get('x', 0))), max(0, int(entry.get('y', 0)))
            ew, eh = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
            ex1, ey1 = ex * tile * self.zoom, ey * tile * self.zoom
            ex2 = min((ex + ew) * tile, self.image.width) * self.zoom
            ey2 = min((ey + eh) * tile, self.image.height) * self.zoom
            self.canvas.create_rectangle(ex1, ey1, ex2, ey2, outline=self.settings.get('selected_entry_color', '#FFDF4D'), width=3,
                                         tags='selected-entry')

            # Highlight any coincident borders in green so the configured
            # entry and current tile selection remain distinguishable.
            green = blend_hex_colors(self.settings.get('selected_tile_color', '#36A8FF'), self.settings.get('selected_entry_color', '#FFDF4D'))
            tolerance = 0.01

            def draw_shared_horizontal(y_a, y_b, start_a, end_a, start_b, end_b):
                if abs(y_a - y_b) > tolerance:
                    return
                start, end = max(start_a, start_b), min(end_a, end_b)
                if end > start:
                    self.canvas.create_line(start, y_a, end, y_a, fill=green, width=4,
                                            tags='selection-overlap')

            def draw_shared_vertical(x_a, x_b, start_a, end_a, start_b, end_b):
                if abs(x_a - x_b) > tolerance:
                    return
                start, end = max(start_a, start_b), min(end_a, end_b)
                if end > start:
                    self.canvas.create_line(x_a, start, x_a, end, fill=green, width=4,
                                            tags='selection-overlap')

            draw_shared_horizontal(y1, ey1, x1, x2, ex1, ex2)
            draw_shared_horizontal(y2, ey2, x1, x2, ex1, ex2)
            draw_shared_vertical(x1, ex1, y1, y2, ey1, ey2)
            draw_shared_vertical(x2, ex2, y1, y2, ey1, ey2)
        self._update_move_preview()

    def show_entries_for_selection(self):
        self.tile_matches = []
        self.tile_match_list.delete(0, 'end')
        if not self.active_view:
            return
        x, y = self.x.get(), self.y.get()
        w, h = max(1, self.w.get()), max(1, self.h.get())
        for name, entry in sorted(self.entries.items()):
            ex, ey = int(entry.get('x', 0)), int(entry.get('y', 0))
            ew, eh = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
            # List entries whose icon rectangle intersects any selected tile.
            if ex < x + w and ex + ew > x and ey < y + h and ey + eh > y:
                self.tile_matches.append(name)
                self.tile_match_list.insert('end', f'[{name}]  ({ex},{ey}) {ew}×{eh}')
        count = len(self.tile_matches)
        self._set_status(f'{count} matching entr{"y" if count == 1 else "ies"} for selected tile area ({x},{y}) {w}×{h}')
        # Only the active config document depends on the live Editor tile area.
        # Other open documents retain their own selected-entry-based results.
        self._refresh_active_document_entry_lists()

    def on_tile_entry_select(self, event=None):
        selection = self.tile_match_list.curselection()
        if not selection:
            return
        name = self.tile_matches[selection[0]]
        entry = self.entries[name]
        self.selected_name = name
        self.section.set(name)
        self.texture.set(self._texture_with_extension(entry.get('texture', '')))
        sources = self.entry_sources.get(name, set())
        source_path = next(iter(sorted(sources)), None)
        if source_path:
            self.current_editor_config_path = Path(source_path)
            self.active_view['current_editor_config_path'] = self.current_editor_config_path
            self.config_file.set(Path(source_path).name)
        elif self.current_editor_config_path:
            self.active_view['current_editor_config_path'] = self.current_editor_config_path
            self.config_file.set(self.current_editor_config_path.name)
        else:
            self.config_file.set('')
        self.entry_x.set(entry['x'])
        self.entry_y.set(entry['y'])
        self.entry_w.set(entry.get('w', 1))
        self.entry_h.set(entry.get('h', 1))
        self._refresh_entry_list()

        # A choice in "Entries using selected tiles" should also navigate the
        # Configured entries list to the matching definition. Keep this behavior
        # local to this handler; direct selections in Configured entries retain
        # their existing viewport behavior.
        configured_names = sorted(self.entries)
        try:
            configured_index = configured_names.index(name)
            self.entry_list.selection_clear(0, 'end')
            self.entry_list.selection_set(configured_index)
            self.entry_list.activate(configured_index)
            self.entry_list.update_idletasks()
            row_height = max(1, self.entry_list.winfo_reqheight() // max(1, int(self.entry_list.cget('height'))))
            visible_rows = max(1, self.entry_list.winfo_height() // row_height)
            top_index = max(0, configured_index - visible_rows // 2)
            self.entry_list.yview(top_index)
        except (ValueError, tk.TclError, ZeroDivisionError):
            pass

        self._refresh_shared_tile_list(name)
        self._sync_data_document_selection(name)
        self._track_editor_entry(name)
        self.update_selection_rect()

    def _texture_with_extension(self, value):
        """Display the real texture filename while preserving any LTX folder prefix."""
        value = str(value or '').strip().replace('/', chr(92))
        if not value:
            return value
        path = Path(value.replace(chr(92), '/'))
        if path.suffix:
            return value
        stem = path.stem.casefold()
        for view in self.texture_views.values():
            texture_path = view['path']
            if texture_path.stem.casefold() == stem:
                return value + texture_path.suffix
        directory = Path(self.texture_dir.get()) if self.texture_dir.get() else None
        if directory and directory.is_dir():
            try:
                match = next((item for item in directory.rglob('*')
                              if item.is_file() and item.stem.casefold() == stem
                              and item.suffix.lower() in TEXTURE_EXTENSIONS), None)
            except OSError:
                match = None
            if match:
                return value + match.suffix
        return value

    def _center_dialog(self, dialog):
        dialog.update_idletasks()
        self.root.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_height()) // 2
        dialog.geometry(f'+{x}+{y}')

    def rename_selected_entry(self):
        old_name = self.selected_name
        if not old_name or old_name not in self.entries:
            messagebox.showinfo('No entry selected', 'Select an entry to rename.')
            return
        dialog = tk.Toplevel(self.root)
        dialog.title('Rename entry')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        content = ttk.Frame(dialog, padding=12)
        content.pack(fill='both', expand=True)
        ttk.Label(content, text='New entry name:').pack(anchor='w')
        new_name = tk.StringVar(value=old_name)
        name_entry = ttk.Entry(content, textvariable=new_name, width=36)
        name_entry.pack(fill='x', pady=(5, 12))
        buttons = ttk.Frame(content)
        buttons.pack(anchor='center')

        def save_name():
            name = new_name.get().strip()
            if not name:
                messagebox.showwarning('Entry name required', 'Enter a new entry name.', parent=dialog)
                return
            if any(char in name for char in '[]\r\n') or name.startswith(('@', '!')):
                messagebox.showwarning('Invalid entry name', 'Enter the section name without brackets or @/! prefix.', parent=dialog)
                return
            if name != old_name and name in self.entries:
                messagebox.showwarning('Entry already exists', f'An entry named [{name}] already exists.', parent=dialog)
                return
            if name != old_name:
                before_state = self._entry_state_snapshot(self.active_view)
                self.entries[name] = self.entries.pop(old_name)
                if old_name in self.entry_sources:
                    self.entry_sources[name] = self.entry_sources.pop(old_name)
                self._entries_modified = True
                self.selected_name = name
                self._record_entry_change(self.active_view, before_state, 'rename entry')
                self.section.set(name)
                self._refresh_entry_list()
                self.show_entries_for_selection()
                self._set_status(f'Renamed [{old_name}] to [{name}]')
            dialog.destroy()

        ttk.Button(buttons, text='Save', command=save_name).pack(side='left', padx=6)
        ttk.Button(buttons, text='Cancel', command=dialog.destroy).pack(side='left', padx=6)
        buttons.pack_configure(anchor='center')
        self._center_dialog(dialog)
        name_entry.focus_set()
        name_entry.selection_range(0, 'end')
        dialog.bind('<Return>', lambda _event: save_name())
        dialog.bind('<Escape>', lambda _event: dialog.destroy())

    def _entry_from_current_selection(self):
        texture_name = self.texture.get().strip()
        if not texture_name:
            messagebox.showwarning('Texture required', 'Select a texture and entry coordinates first.')
            return None
        if not Path(texture_name).suffix:
            messagebox.showwarning('Texture extension required', 'The texture filename must include its extension.')
            return None
        return {'texture': texture_name, 'x': max(0, self.x.get()), 'y': max(0, self.y.get()),
                'w': max(1, self.w.get()), 'h': max(1, self.h.get())}

    def _update_entry_coordinates_in_config_document(self, doc, name, coordinates):
        """Update the matching entry block in an open LTX editor without saving it."""
        editor = doc['editor']
        content = editor.get('1.0', 'end-1c')
        lines = content.splitlines()
        header_re = re.compile(r'^\\s*([@!])\\[\\s*(.*?)\\s*\\]\\s*    def create_entry(self):
        dialog = tk.Toplevel(self.root)
        dialog.title('Create new entry')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        content = ttk.Frame(dialog, padding=12)
        content.pack(fill='both', expand=True)
        ttk.Label(content, text='New entry name:').pack(anchor='w')
        new_name = tk.StringVar()
        name_entry = ttk.Entry(content, textvariable=new_name, width=36)
        name_entry.pack(fill='x', pady=(5, 12))
        buttons = ttk.Frame(content)
        buttons.pack(anchor='center')

        def create():
            name = new_name.get().strip()
            if not name:
                messagebox.showwarning('Entry name required', 'Enter a name for the new entry.', parent=dialog)
                return
            if any(char in name for char in '[]\r\n') or name.startswith(('@', '!')):
                messagebox.showwarning('Invalid entry name', 'Enter the section name without brackets or @/! prefix.', parent=dialog)
                return
            if name in self.entries:
                messagebox.showwarning('Entry already exists', f'An entry named [{name}] already exists.', parent=dialog)
                return
            new_entry = self._entry_from_current_selection()
            if new_entry is None:
                return
            before_state = self._entry_state_snapshot(self.active_view)
            self.entries[name] = new_entry
            self.selected_name = name
            self._entries_modified = True
            self._record_entry_change(self.active_view, before_state, 'create entry')
            self.section.set(name)
            self.entry_x.set(new_entry['x'])
            self.entry_y.set(new_entry['y'])
            self.entry_w.set(new_entry['w'])
            self.entry_h.set(new_entry['h'])
            self._refresh_entry_list()
            self.update_selection_rect()
            self.show_entries_for_selection()
            self._set_status(f'Created [{name}]')
            dialog.destroy()

        ttk.Button(buttons, text='Cancel', command=dialog.destroy).pack(side='left', padx=6)
        ttk.Button(buttons, text='Create', command=create).pack(side='left', padx=6)
        buttons.pack_configure(anchor='center')
        self._center_dialog(dialog)
        name_entry.focus_set()
        dialog.bind('<Return>', lambda _event: create())
        dialog.bind('<Escape>', lambda _event: dialog.destroy())

    def remove_entry(self):
        name = self.selected_name
        if not name or name not in self.entries:
            return
        before_state = self._entry_state_snapshot(self.active_view)
        del self.entries[name]
        self._entries_modified = True
        self.entry_sources.pop(name, None)
        self.selected_name = None
        self.section.set('')
        self.entry_x.set(0)
        self.entry_y.set(0)
        self.entry_w.set(1)
        self.entry_h.set(1)
        self._refresh_entry_list()
        self.update_selection_rect()
        self.show_entries_for_selection()
        self._record_entry_change(self.active_view, before_state, 'remove entry')
        self._set_status(f'Removed [{name}]')

    def _entry_rectangles_overlap(self, first, second):
        try:
            ax, ay = int(first.get('x', 0)), int(first.get('y', 0))
            aw, ah = max(1, int(first.get('w', 1))), max(1, int(first.get('h', 1)))
            bx, by = int(second.get('x', 0)), int(second.get('y', 0))
            bw, bh = max(1, int(second.get('w', 1))), max(1, int(second.get('h', 1)))
        except (TypeError, ValueError):
            return False
        return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by

    def _refresh_shared_tile_list(self, selected_name=None):
        if not hasattr(self, 'shared_tile_list'):
            return
        self.shared_tile_matches = []
        self.shared_tile_list.delete(0, 'end')
        selected = self.entries.get(selected_name) if selected_name else None
        if not selected:
            return
        for name, entry in sorted(self.entries.items()):
            if name == selected_name or not self._entry_rectangles_overlap(selected, entry):
                continue
            self.shared_tile_matches.append(name)
            x, y = int(entry.get('x', 0)), int(entry.get('y', 0))
            w, h = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
            self.shared_tile_list.insert('end', f'[{name}]  ({x},{y}) {w}×{h}')

    def _build_document_entry_lists(self, doc, parent):
        """Create the three entry browsers beside a Data-tab config editor."""
        definitions = (
            ('Configured entries', 'configured'),
            ('Entries sharing tiles with this entry', 'shared'),
            ('Entries using selected tiles', 'tiles'),
        )
        doc['entry_list_widgets'] = {}
        doc['entry_list_names'] = {}
        for column in range(len(definitions)):
            parent.columnconfigure(column, weight=1, uniform='entry_lists')
        parent.rowconfigure(0, weight=1)
        for column, (title, kind) in enumerate(definitions):
            group = ttk.LabelFrame(parent, text=title, padding=4)
            group.grid(row=0, column=column, sticky='nsew',
                       padx=(0 if column == 0 else 4, 0 if column == len(definitions) - 1 else 4))
            holder = ttk.Frame(group)
            holder.pack(fill='both', expand=True)
            list_options = {'height': 10, 'activestyle': 'dotbox', 'exportselection': False}
            if kind == 'configured':
                list_options.update(selectbackground='#ffdf4d', selectforeground='#202020')
            listing = tk.Listbox(holder, **list_options)
            scrollbar = ttk.Scrollbar(holder, orient='vertical', command=listing.yview)
            listing.configure(yscrollcommand=scrollbar.set)
            listing.pack(side='left', fill='both', expand=True)
            scrollbar.pack(side='right', fill='y')
            listing.bind('<<ListboxSelect>>',
                         lambda _event, d=doc, k=kind: self.on_data_entry_list_select(d, k))
            doc['entry_list_widgets'][kind] = listing
            doc['entry_list_names'][kind] = []

    def _document_entry_data(self, doc):
        content = doc['editor'].get('1.0', 'end-1c')
        parsed = self.parse_config_text(content)
        line_map = {}
        for line_no, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(('@[', '![')) and stripped.endswith(']'):
                name = stripped[2:-1].strip()
                if name:
                    line_map[name] = line_no
        doc['entry_line_map'] = line_map
        return parsed

    def _refresh_document_entry_lists(self, doc):
        if not doc or 'entry_list_widgets' not in doc:
            return
        try:
            entries = self._document_entry_data(doc)
            active_path = self.active_view.get('config_path') if self.active_view else None
            same_workspace = bool(active_path and active_path.resolve() == doc['path'].resolve())
            selected_name = doc.get('selected_entry_name')
            if selected_name not in entries:
                selected_name = self.selected_name if same_workspace and self.selected_name in entries else None
                doc['selected_entry_name'] = selected_name

            if same_workspace:
                area = {'x': self.x.get(), 'y': self.y.get(),
                        'w': max(1, self.w.get()), 'h': max(1, self.h.get())}
            elif selected_name and selected_name in entries:
                area = entries[selected_name]
            else:
                area = None

            shared_names = [
                name for name, entry in sorted(entries.items())
                if selected_name and name != selected_name
                and self._entry_rectangles_overlap(entries[selected_name], entry)
            ]
            tile_names = [
                name for name, entry in sorted(entries.items())
                if area and self._entry_rectangles_overlap(area, entry)
            ]
            values = {'configured': sorted(entries), 'shared': shared_names, 'tiles': tile_names}
            self._syncing_entry_lists = True
            try:
                for kind, names in values.items():
                    listing = doc['entry_list_widgets'][kind]
                    # Preserve the visible position when refreshing this list.
                    old_top = None
                    old_top_index = 0
                    old_names = doc['entry_list_names'].get(kind, [])
                    if listing.size():
                        try:
                            old_top_index = listing.nearest(0)
                            if old_top_index < len(old_names):
                                old_top = old_names[old_top_index]
                        except tk.TclError:
                            pass
                    listing.delete(0, 'end')
                    doc['entry_list_names'][kind] = names
                    for name in names:
                        entry = entries[name]
                        x, y = int(entry.get('x', 0)), int(entry.get('y', 0))
                        w, h = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
                        label = name if kind == 'configured' else f'[{name}]  ({x},{y}) {w}×{h}'
                        listing.insert('end', label)
                    if old_top in names:
                        listing.yview(names.index(old_top))
                    elif names:
                        listing.yview(max(0, min(len(names) - 1, old_top_index)))
                    if selected_name in names:
                        listing.selection_set(names.index(selected_name))
            finally:
                self._syncing_entry_lists = False
        except (tk.TclError, ValueError, TypeError):
            return

    def _refresh_all_document_entry_lists(self):
        for doc in list(getattr(self, 'config_documents', {}).values()):
            self._refresh_document_entry_lists(doc)

    def _refresh_active_document_entry_lists(self):
        if not self.active_view:
            return
        path = self.active_view.get('config_path')
        if not path:
            return
        doc = self.config_documents.get(str(path.resolve()).casefold())
        if doc:
            self._refresh_document_entry_lists(doc)

    def _schedule_document_entry_refresh(self, doc):
        if not doc or 'entry_list_widgets' not in doc:
            return
        pending = doc.get('entry_refresh_after')
        if pending is not None:
            try:
                doc['editor'].after_cancel(pending)
            except tk.TclError:
                pass
        try:
            doc['entry_refresh_after'] = doc['editor'].after(
                120, lambda d=doc: (
                    d.update(entry_refresh_after=None),
                    self._refresh_document_entry_lists(d)
                ))
        except tk.TclError:
            doc['entry_refresh_after'] = None

    def _focus_config_entry(self, doc, name):
        if not self.track_entry.get() or not doc:
            return
        self._document_entry_data(doc)
        line_no = doc.get('entry_line_map', {}).get(name)
        if not line_no:
            return
        self.main_tabs.select(self.data_page)
        self.config_tabs.select(doc['frame'])
        editor = doc['editor']
        editor.see(f'{line_no}.0')
        editor.mark_set('insert', f'{line_no}.0')
        editor.focus_set()

    def _track_editor_entry(self, name):
        if not self.track_entry.get() or not name:
            return
        sources = sorted(self.entry_sources.get(name, set()))
        preferred = self.current_editor_config_path
        if preferred:
            preferred_key = str(Path(preferred).resolve()).casefold()
            sources.sort(key=lambda item: str(Path(item).resolve()).casefold() != preferred_key)
        for source in sources:
            path = Path(source).resolve()
            key = str(path).casefold()
            doc = self.config_documents.get(key)
            if doc is None and path.is_file():
                self.open_config_document(path)
                doc = self.config_documents.get(key)
            if doc:
                self._focus_config_entry(doc, name)
                return

    def _sync_data_document_selection(self, name):
        if not name or not self.active_view:
            return
        path = self.active_view.get('config_path')
        if not path:
            return
        doc = self.config_documents.get(str(path.resolve()).casefold())
        if doc:
            doc['selected_entry_name'] = name
            self._refresh_document_entry_lists(doc)

    def _select_editor_entry_from_document(self, name, entry, doc):
        matching = next(
            ((key, view) for key, view in self.texture_views.items()
             if view.get('config_path') and view['config_path'].resolve() == doc['path'].resolve()),
            None)
        if not matching:
            return
        key, view = matching
        if self.active_texture_path != key:
            self.texture_tabs.select(view['frame'])
            self.on_texture_tab_changed()
        if name not in self.entries:
            return
        self.selected_name = name
        self.section.set(name)
        self.texture.set(self._texture_with_extension(entry.get('texture', '')))
        self.current_editor_config_path = doc['path']
        self.active_view['current_editor_config_path'] = doc['path']
        self.config_file.set(doc['path'].name)
        self.entry_x.set(entry.get('x', 0))
        self.entry_y.set(entry.get('y', 0))
        self.entry_w.set(entry.get('w', 1))
        self.entry_h.set(entry.get('h', 1))
        names = sorted(self.entries)
        self.entry_list.selection_clear(0, 'end')
        self.entry_list.selection_set(names.index(name))
        self.entry_list.activate(names.index(name))
        if name in self.tile_matches:
            match_index = self.tile_matches.index(name)
            self.tile_match_list.selection_clear(0, 'end')
            self.tile_match_list.selection_set(match_index)
        self._refresh_shared_tile_list(name)
        self.update_selection_rect()

    def on_data_entry_list_select(self, doc, kind):
        if self._syncing_entry_lists:
            return
        listing = doc.get('entry_list_widgets', {}).get(kind)
        selection = listing.curselection() if listing else ()
        if not selection:
            return
        names = doc.get('entry_list_names', {}).get(kind, [])
        if selection[0] >= len(names):
            return
        name = names[selection[0]]
        entries = self._document_entry_data(doc)
        entry = entries.get(name)
        if not entry:
            return
        doc['selected_entry_name'] = name
        self._refresh_document_entry_lists(doc)
        self._select_editor_entry_from_document(name, entry, doc)
        if self.track_entry.get():
            self._focus_config_entry(doc, name)

    def _refresh_entry_list(self):
        # Preserve the first visible entry when the list is rebuilt.
        old_top = None
        old_top_index = 0
        if self.entry_list.size():
            try:
                old_top_index = self.entry_list.nearest(0)
                old_top = self.entry_list.get(old_top_index)
            except tk.TclError:
                pass

        self.entry_list.delete(0, 'end')
        names = sorted(self.entries)
        for name in names:
            self.entry_list.insert('end', name)
        if old_top in names:
            self.entry_list.yview(names.index(old_top))
        elif names:
            self.entry_list.yview(max(0, min(self.entry_list.size() - 1, old_top_index)))
        if self.selected_name in self.entries:
            index = names.index(self.selected_name)
            self.entry_list.selection_set(index)
        self._refresh_shared_tile_list(self.selected_name)
        self._refresh_all_document_entry_lists()

    def on_entry_select(self, event=None):
        selection = self.entry_list.curselection()
        if not selection:
            return
        name = self.entry_list.get(selection[0])
        entry = self.entries[name]
        self.selected_name = name
        self.section.set(name)
        self.texture.set(self._texture_with_extension(entry.get('texture', '')))
        sources = self.entry_sources.get(name, set())
        source_path = next(iter(sorted(sources)), None)
        if source_path:
            self.current_editor_config_path = Path(source_path)
            self.active_view['current_editor_config_path'] = self.current_editor_config_path
            self.config_file.set(Path(source_path).name)
        elif self.current_editor_config_path:
            self.active_view['current_editor_config_path'] = self.current_editor_config_path
            self.config_file.set(self.current_editor_config_path.name)
        else:
            self.config_file.set('')
        self.entry_x.set(entry['x'])
        self.entry_y.set(entry['y'])
        self.entry_w.set(entry.get('w', 1))
        self.entry_h.set(entry.get('h', 1))
        self._refresh_shared_tile_list(name)
        self._sync_data_document_selection(name)
        self.update_selection_rect()

    def on_shared_tile_entry_select(self, event=None):
        if self._syncing_entry_lists:
            return
        selection = self.shared_tile_list.curselection()
        if not selection:
            return
        name = self.shared_tile_matches[selection[0]]
        names = sorted(self.entries)
        if name in names:
            self.entry_list.selection_clear(0, 'end')
            self.entry_list.selection_set(names.index(name))
            self.on_entry_select()

    def _show_diagnostic_results(self, title, issues, line_navigator=None):
        """Render diagnostic results in the persistent Editor workspace list."""
        if not hasattr(self, 'diagnostic_list'):
            return
        self.diagnostic_list.delete(0, 'end')
        self._diagnostic_issues = list(issues)
        self._diagnostic_line_navigator = line_navigator
        if issues:
            for issue in issues:
                self.diagnostic_list.insert('end', issue.get('message', str(issue)))
        else:
            self.diagnostic_list.insert('end', 'No errors found.')
        if line_navigator:
            self.main_tabs.select(self.editor_page)
        self.diagnostic_list.selection_clear(0, 'end')
        self.diagnostic_list.yview_moveto(0)

    def _navigate_diagnostic_issue(self, event=None):
        selection = self.diagnostic_list.curselection()
        if not selection or not self._diagnostic_line_navigator:
            return
        issue = self._diagnostic_issues[selection[0]]
        line_no = issue.get('line')
        if line_no:
            self._diagnostic_line_navigator(line_no)

    def check_config_document(self, doc):
        editor = doc['editor']
        lines = editor.get('1.0', 'end-1c').splitlines()
        issues = []
        current_section = None
        section_lines = {}
        section_keys = {}
        section_entries = {}
        required = {'icons_texture', 'inv_grid_x', 'inv_grid_y'}
        numeric = {'inv_grid_x', 'inv_grid_y', 'inv_grid_width', 'inv_grid_height'}
        known_properties = required | {'inv_grid_width', 'inv_grid_height'}
        texture_root = Path(self.texture_dir.get()) if self.texture_dir.get().strip() else None

        # Clear all diagnostics from the previous check before applying fresh results.
        editor.tag_configure('error_line', foreground='#D00000',
                             font=('Consolas', 10, 'bold'))
        editor.tag_remove('error_line', '1.0', 'end')
        editor.tag_remove('empty_tile', '1.0', 'end')

        for line_no, line in enumerate(lines, 1):
            stripped = line.strip()
            if not stripped or stripped.startswith((';', '#')):
                continue

            if stripped.startswith(('!', '@')):
                header = stripped[1:]
                if not (header.startswith('[') and header.endswith(']') and
                        header.count('[') == 1 and header.count(']') == 1):
                    issues.append({'line': line_no, 'message': f'Line {line_no}: malformed entry section header; expected ![name] or @[name].',
                                   'kind': 'header'})
                    current_section = None
                    continue
                current_section = header[1:-1].strip()
                if not current_section:
                    issues.append({'line': line_no, 'message': f'Line {line_no}: empty entry name.',
                                   'kind': 'header'})
                    continue
                if current_section in section_lines:
                    issues.append({'line': line_no, 'message': f'Line {line_no}: duplicate section [{current_section}] (first defined on line {section_lines[current_section]}).'})
                else:
                    section_lines[current_section] = line_no
                section_keys.setdefault(current_section, {})
                section_entries.setdefault(current_section, {})
                continue

            if stripped.startswith('[') and stripped.endswith(']') and stripped.count('[') == 1 and stripped.count(']') == 1:
                issues.append({
                    'line': line_no,
                    'message': f'Line {line_no}: section header is missing its ! or @ prefix; expected ![name] or @[name].',
                    'kind': 'header_missing_prefix'
                })
                current_section = None
                continue

            if '=' not in line:
                if current_section:
                    # Catch recognized properties written without an equals sign,
                    # including bare keys and lines such as "inv_grid_y  0".
                    malformed_parts = stripped.split(None, 1)
                    malformed_key = malformed_parts[0].casefold() if malformed_parts else ''
                    if malformed_key in known_properties:
                        section_keys[current_section].setdefault(malformed_key, line_no)
                        detail = (
                            f'{malformed_key} is missing its "=" assignment operator'
                            if len(malformed_parts) > 1
                            else f'{malformed_key} has no value or "=" assignment operator'
                        )
                        issues.append({
                            'line': line_no,
                            'message': f'Line {line_no}: {detail}; expected {malformed_key} = value.',
                            'kind': 'malformed_assignment'
                        })
                    else:
                        issues.append({'line': line_no, 'message': f'Line {line_no}: expected a key = value assignment.'})
                continue
            if not current_section:
                continue

            key, value = line.split('=', 1)
            key = key.strip().casefold()
            value = value.split(';', 1)[0].strip()
            if key not in known_properties:
                suggestions = difflib.get_close_matches(
                    key, sorted(known_properties), n=len(known_properties), cutoff=0.55
                )
                if suggestions:
                    choices = ', '.join(f'"{item}"' for item in suggestions)
                    issues.append({
                        'line': line_no,
                        'message': f'Line {line_no}: unknown property "{key}" in [{current_section}]; possible matches: {choices}.',
                        'kind': 'property_typo'
                    })
                continue

            first_line = section_keys[current_section].get(key)
            if first_line is not None:
                issues.append({
                    'line': line_no,
                    'message': f'Line {line_no}: duplicate {key} property in [{current_section}] (first assigned on line {first_line}).'
                })
            else:
                section_keys[current_section][key] = line_no
            section_entries[current_section][key] = value

            if not value:
                issues.append({'line': line_no, 'message': f'Line {line_no}: {key} has an empty value.'})
                continue

            if key in numeric:
                try:
                    number = int(value)
                    if key in ('inv_grid_width', 'inv_grid_height') and number <= 0:
                        raise ValueError
                    if key in ('inv_grid_x', 'inv_grid_y') and number < 0:
                        raise ValueError
                except ValueError:
                    rule = 'positive' if key in ('inv_grid_width', 'inv_grid_height') else 'non-negative'
                    issues.append({'line': line_no, 'message': f'Line {line_no}: {key} must be a {rule} integer.'})
            elif key == 'icons_texture':
                normalized = value.replace('/', chr(92))
                if not normalized.casefold().startswith('ui' + chr(92)):
                    issues.append({'line': line_no, 'message': f'Line {line_no}: icons_texture should start with ui{chr(92)} (currently {value}).'})
                if texture_root and texture_root.is_dir():
                    # LTX stores extensionless game paths such as
                    # ui\\gamma_rich_base_000, which resolve to
                    # gamedata/textures/ui/gamma_rich_base_000.dds.
                    # The configured root may be gamedata/textures OR its
                    # ui subdirectory, so try both layouts without duplicating ui.
                    relative_text = value.replace('/', chr(92)).lstrip(chr(92))
                    relative = Path(relative_text.replace(chr(92), '/'))
                    path_variants = [relative]
                    parts = relative.parts
                    if parts and parts[0].casefold() == 'ui':
                        path_variants.append(Path(*parts[1:]))
                    else:
                        path_variants.append(Path('ui') / relative)
                    candidates = []
                    for variant in path_variants:
                        candidate = texture_root / variant
                        if candidate.suffix:
                            candidates.append(candidate)
                        else:
                            candidates.extend(candidate.with_suffix(ext)
                                              for ext in sorted(TEXTURE_EXTENSIONS))
                    # Also support a configured root that already points at ui.
                    if texture_root.name.casefold() == 'ui' and parts and parts[0].casefold() == 'ui':
                        candidate = texture_root / Path(*parts[1:])
                        if candidate.suffix:
                            candidates.append(candidate)
                        else:
                            candidates.extend(candidate.with_suffix(ext)
                                              for ext in sorted(TEXTURE_EXTENSIONS))
                    if not any(item.is_file() for item in candidates):
                        issues.append({'line': line_no, 'message': f'Line {line_no}: texture {value} was not found. Checked extensionless texture paths under {texture_root} (including .dds and other supported formats).'})

        for name, first_line in section_lines.items():
            keys = section_keys.get(name, {})
            for key in sorted(required - keys.keys()):
                issues.append({'line': first_line, 'message': f'Line {first_line}: [{name}] is missing required {key}.'})

        # Compare tile footprints across entries. Reusing an identical
        # multi-tile footprint is valid; a partial overlap usually means one
        # entry is referencing only part of a composite icon.
        footprints = []
        for name, values in section_entries.items():
            try:
                if not all(k in values for k in ('inv_grid_x', 'inv_grid_y')):
                    continue
                x = int(values['inv_grid_x'])
                y = int(values['inv_grid_y'])
                w = int(values.get('inv_grid_width', 1) or 1)
                h = int(values.get('inv_grid_height', 1) or 1)
                if x < 0 or y < 0 or w <= 0 or h <= 0:
                    continue
                footprints.append((name, x, y, w, h))
            except (TypeError, ValueError):
                continue

        reported_partial_pairs = set()
        for index, first in enumerate(footprints):
            first_name, ax, ay, aw, ah = first
            for second in footprints[index + 1:]:
                second_name, bx, by, bw, bh = second
                if (ax, ay, aw, ah) == (bx, by, bw, bh):
                    continue
                overlaps = (ax < bx + bw and bx < ax + aw and
                            ay < by + bh and by < ay + ah)
                if not overlaps:
                    continue
                pair = tuple(sorted((first_name, second_name)))
                if pair in reported_partial_pairs:
                    continue
                reported_partial_pairs.add(pair)
                first_line = section_lines.get(first_name)
                second_line = section_lines.get(second_name)
                issues.append({
                    'line': first_line,
                    'message': (
                        f'Line {first_line}: [{first_name}] shares only part of its '
                        f'tile area with [{second_name}]. Their tile footprints overlap '
                        'but are not identical; verify that both entries should use '
                        'the same complete multi-tile icon.'
                    ),
                    'kind': 'partial_tile_overlap'
                })
                issues.append({
                    'line': second_line,
                    'message': (
                        f'Line {second_line}: [{second_name}] shares only part of its '
                        f'tile area with [{first_name}]. Their tile footprints overlap '
                        'but are not identical; verify that both entries should use '
                        'the same complete multi-tile icon.'
                    ),
                    'kind': 'partial_tile_overlap'
                })

        # If this config is assigned to one or more Editor atlases, run the
        # same alpha/pixel-region test used by the Editor's Check entries tool.
        assigned_views = [
            (view_key, view) for view_key, view in self.texture_views.items()
            if view.get('config_path') and view['config_path'].resolve() == doc['path'].resolve()
        ]
        for _view_key, view in assigned_views:
            tile_size = max(1, int(view.get('settings', {}).get('tile_size', self.tile.get())))
            for name, entry in section_entries.items():
                try:
                    if not all(k in entry for k in ('inv_grid_x', 'inv_grid_y')):
                        continue
                    pixel_entry = {
                        'x': int(entry['inv_grid_x']), 'y': int(entry['inv_grid_y']),
                        'w': int(entry.get('inv_grid_width', 1) or 1),
                        'h': int(entry.get('inv_grid_height', 1) or 1),
                    }
                    if self._entry_region_is_transparent(view, pixel_entry, tile_size):
                        line_no = section_lines.get(name)
                        if line_no:
                            editor.tag_add('empty_tile', f'{line_no}.0', f'{line_no}.end')
                        issues.append({
                            'line': section_lines.get(name),
                            'message': f'Line {section_lines.get(name)}: [{name}] — assigned atlas region contains no visible pixels in {view["path"].name}.',
                            'kind': 'empty_tile'
                        })
                except (KeyError, TypeError, ValueError, OSError):
                    continue

        issues.sort(key=lambda item: (item.get('line') or 0, item['message']))

        # Highlight every line implicated by the current check. The tag is
        # cleared at the start of the next check, so corrected lines return
        # to their ordinary syntax-highlighted appearance.
        error_lines = sorted({
            item.get('line') for item in issues
            if isinstance(item.get('line'), int) and 1 <= item['line'] <= len(lines)
        })
        for line_no in error_lines:
            editor.tag_add('error_line', f'{line_no}.0', f'{line_no}.end')
        editor.tag_raise('error_line')

        def navigate(line_no):
            self.main_tabs.select(self.data_page)
            editor.mark_set('insert', f'{line_no}.0')
            editor.see(f'{line_no}.0')
            editor.focus_set()

        self._show_diagnostic_results(
            f'Config check — {doc["path"].name}', issues, navigate
        )


    def check_editor_entries(self):
        view = self.active_view
        if not view:
            messagebox.showinfo('No texture open', 'Open a texture in the Editor before checking entries.')
            return

        tile_size = max(1, int(view.get('settings', {}).get('tile_size', self.tile.get())))
        issues = []

        # Imported config entries are stored in the shared entry registry
        # (self.entries / self.entry_sources). The per-view "entries" snapshot
        # is used for workspace history and may not contain a newly assigned
        # config yet. Check the entries actually sourced from this texture's
        # assigned config instead of silently checking an empty/stale snapshot.
        config_path = view.get('config_path')
        config_key = str(config_path.resolve()) if config_path else None
        if config_key:
            assigned_entries = {
                name: entry for name, entry in self.entries.items()
                if config_key in {
                    str(Path(source).resolve())
                    for source in self.entry_sources.get(name, set())
                }
            }
        else:
            assigned_entries = view.get('entries', {})

        for name, entry in sorted(assigned_entries.items()):
            try:
                empty = self._entry_region_is_transparent(view, entry, tile_size)
            except (KeyError, TypeError, ValueError, OSError):
                empty = True
            if empty:
                message = '[%s] — assigned area contains no visible pixels (X=%s, Y=%s, W=%s, H=%s).' % (
                    name, entry.get('x', 0), entry.get('y', 0),
                    entry.get('w', 1), entry.get('h', 1))
                issues.append({'message': message})

        self._show_diagnostic_results(
            f'Editor check — {view["path"].name}', issues)
        self._set_status(f'Entry check complete — {len(issues)} empty assignment(s) found')

    def parse_config_text(self, text):
        parsed = {}
        current = None
        data = {}
        def commit():
            if current and data:
                item = dict(data)
                item.setdefault('w', 1)
                item.setdefault('h', 1)
                parsed[current] = item
        for line in text.splitlines():
            match = re.match(r'^\s*[@!]\[([^\]]+)\]\s*$', line)
            if match:
                commit()
                current = match.group(1).strip()
                data = {}
                continue
            if current and '=' in line and not line.lstrip().startswith((';', '#')):
                key, value = line.split('=', 1)
                key = key.strip().lower()
                value = value.split(';', 1)[0].strip()
                if key == 'icons_texture':
                    data['texture'] = value
                elif key == 'inv_grid_x':
                    try: data['x'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_y':
                    try: data['y'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_width':
                    try: data['w'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_height':
                    try: data['h'] = int(value)
                    except ValueError: pass
        commit()
        return parsed

    def import_config_dialog(self, texture_key_value):
        view = self.texture_views.get(texture_key_value)
        if not view:
            return
        self.texture_tabs.select(view['frame'])
        self.on_texture_tab_changed()
        current = view.get('config_path')
        title = ('Reassign config for ' if current else 'Assign config to ') + view['path'].name
        path = filedialog.askopenfilename(title=title,
            initialdir=self.config_dir.get() or None,
            filetypes=[('Config files', '*.ltx *.ini *.cfg *.xml *.txt *.script'), ('All files', '*.*')])
        if not path:
            return
        path = Path(path).resolve()
        if current and current.resolve() != path:
            if not messagebox.askyesno('Replace assigned config?',
                    f'{view["path"].name} currently uses {current.name}.\n\nAssign {path.name} instead?'):
                return
        if view.get('entries_modified', False) and not messagebox.askyesno(
                'Replace unsaved entry changes?',
                f'{view["path"].name} has unsaved configured-entry changes.\n\n'
                'Assigning this config will replace those entry changes. Continue?'):
            return
        try:
            content = path.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError) as exc:
            messagebox.showerror('Import failed', f'{path}\n{exc}')
            return
        self.open_config_document(path, content=content)
        doc = self.config_documents.get(str(path).casefold())
        if doc:
            self._assign_config_to_editor_view(
                doc, texture_key_value, destination_page=self.data_page,
                confirm_replacement=False, confirm_entries=False)

    def import_config_paths(self, path, texture_key_value, content=None):
        view = self.texture_views.get(texture_key_value)
        if not view:
            return False
        path = Path(path).resolve()
        if content is None:
            try:
                text = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Import failed', f'{path}\n{exc}')
                return False
        else:
            text = content
        entries_were_dirty = bool(view.get('entries_modified', False))
        entries_before_import = self._entry_state_snapshot(view)
        old_path = view.get('config_path')
        if old_path:
            old_key = str(old_path.resolve())
            for name in list(self.entries):
                sources = self.entry_sources.get(name, set())
                if old_key in sources:
                    sources.discard(old_key)
                    if not sources:
                        self.entry_sources.pop(name, None)
                        self.entries.pop(name, None)
        parsed = self.parse_config_text(text)
        source_key = str(path)
        for name, entry in parsed.items():
            entry['texture'] = self._texture_with_extension(entry.get('texture', ''))
            self.entries[name] = entry
            self.entry_sources.setdefault(name, set()).add(source_key)
        if not entries_were_dirty:
            view['saved_entries_snapshot'] = copy.deepcopy(view.get('entries', {}))
            view['base_entries_modified'] = False
            view['entries_modified'] = False
            applied_history = view.get('history', [])[:view.get('history_index', 0)]
            view['history'] = [item for item in applied_history if item.get('kind') == 'image']
            view['history_index'] = len(view['history'])
        else:
            self._push_history(view, {'kind': 'entries', 'label': 'import config',
                                      'before': entries_before_import,
                                      'after': self._entry_state_snapshot(view)})
        view['config_path'] = path
        view['current_editor_config_path'] = path
        self.editor_config_paths.add(source_key)
        # Persist assignments immediately during normal use, but do not truncate
        # the saved tab list while restoring several workspaces at startup.
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()
        if self.active_texture_path == texture_key_value:
            self.current_editor_config_path = path
            self.config_file.set(path.name)
        self._refresh_entry_list()
        self.show_entries_for_selection()
        self._refresh_all_document_entry_lists()
        self._set_status(f'Imported {len(parsed)} entries from {path.name}')
        return True

    def reload_assigned_config(self, texture_key_value):
        view = self.texture_views.get(texture_key_value)
        if not view or not view.get('config_path'):
            messagebox.showinfo('No config assigned', 'Assign a config to this texture before reloading it.')
            return
        path = view['config_path'].resolve()
        if view.get('entries_modified', False) and not messagebox.askyesno(
                'Replace unsaved entry changes?',
                f'{view["path"].name} has unsaved configured-entry changes.\n\n'
                'Reloading its assigned config will replace those entry changes. Continue?'):
            return
        doc = self.config_documents.get(str(path).casefold())
        if doc:
            if not self.reload_config_tab(doc):
                return
            content = doc['editor'].get('1.0', 'end-1c')
        else:
            try:
                content = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Could not reload config', f'{path}\n{exc}')
                return
            # Restore the matching Data-tab document when its tab was closed.
            self.open_config_document(path, content=content)
        if self.import_config_paths(path, texture_key_value, content=content):
            self._set_status(f'Reloaded config {path.name} for {view["path"].name}')


    def _verify_dds_export(self, texconv, dds_path, source_image, expected_format, mipmaps_enabled):
        data = Path(dds_path).read_bytes()
        if len(data) < 128 or data[:4] != b'DDS ':
            raise RuntimeError('The encoder did not produce a valid DDS header.')
        if struct.unpack_from('<I', data, 4)[0] != 124:
            raise RuntimeError('The DDS header size is invalid.')

        fourcc = data[84:88]
        dxgi_format = None
        if fourcc == b'DX10':
            if len(data) < 148:
                raise RuntimeError('The DDS DX10 header is incomplete.')
            dxgi_format = struct.unpack_from('<I', data, 128)[0]
        elif fourcc == b'DXT5' and expected_format == 'BC3_UNORM':
            dxgi_format = 77
        elif not any(fourcc) and expected_format == 'B8G8R8A8_UNORM':
            # Legacy uncompressed BGRA8 DDS files have no FourCC. Validate
            # their RGB bit depth and channel masks instead.
            pixel_flags = struct.unpack_from('<I', data, 80)[0]
            rgb_bit_count = struct.unpack_from('<I', data, 88)[0]
            masks = struct.unpack_from('<4I', data, 92)
            expected_masks = (0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)
            if (pixel_flags & 0x40) and rgb_bit_count == 32 and masks == expected_masks:
                dxgi_format = 87
            else:
                raise RuntimeError(
                    'The DDS has a zero FourCC marker, but its legacy pixel-format '
                    'fields are not a recognized 32-bit BGRA8 layout.')
        else:
            raise RuntimeError(f'Unexpected DDS pixel format marker: {fourcc!r}')

        expected_codes = {
            'BC3_UNORM': 77, 'BC3_UNORM_SRGB': 78,
            'BC7_UNORM': 98, 'BC7_UNORM_SRGB': 99,
            'R8G8B8A8_UNORM': 28, 'R8G8B8A8_UNORM_SRGB': 29,
            'B8G8R8A8_UNORM': 87,
        }
        if dxgi_format != expected_codes.get(expected_format):
            raise RuntimeError(
                f'DDS format verification failed: expected {expected_format}, '
                f'found DXGI format {dxgi_format}.')

        mip_count = struct.unpack_from('<I', data, 28)[0] or 1
        if not mipmaps_enabled and mip_count != 1:
            raise RuntimeError(f'Expected one mip level, but the DDS contains {mip_count}.')

        with tempfile.TemporaryDirectory(prefix='gamma_icon_dds_verify_') as temp_dir:
            decoded_dir = Path(temp_dir)
            result = subprocess.run(
                [texconv, '-nologo', '-ft', 'png', '-y', '-o', str(decoded_dir), str(dds_path)],
                capture_output=True, text=True, timeout=300, check=False)
            decoded_path = decoded_dir / (Path(dds_path).stem + '.png')
            if result.returncode != 0 or not decoded_path.is_file():
                details = '\n'.join(part for part in
                                       (result.stdout.strip(), result.stderr.strip()) if part)
                raise RuntimeError('DDS decode verification failed: ' +
                                   (details or f'texconv exited with code {result.returncode}'))
            with Image.open(decoded_path) as decoded_file:
                decoded = decoded_file.convert('RGBA')

        original = source_image.convert('RGBA')
        if decoded.size != original.size:
            raise RuntimeError(
                f'DDS dimensions changed during export: {original.width}×{original.height} '
                f'to {decoded.width}×{decoded.height}.')
        stats = ImageStat.Stat(ImageChops.difference(original, decoded))
        means = stats.mean
        max_error = max(high for _low, high in stats.extrema)
        return (f'Header verified: {expected_format}; {mip_count} mip level(s).\n'
                f'Round-trip mean absolute error — RGB: '
                f'{sum(means[:3]) / 3:.3f}/255; alpha: {means[3]:.3f}/255; '
                f'max channel error: {max_error:.0f}/255.')

    def _find_texconv(self):
        # PyInstaller extracts bundled binaries into its private runtime folder.
        # Prefer this copy so packaged builds never prompt for an external texconv.
        if getattr(sys, 'frozen', False):
            bundled = Path(getattr(sys, '_MEIPASS', Path(sys.executable).resolve().parent)) / 'texconv.exe'
            if bundled.is_file():
                return str(bundled)

        configured = str(self.settings.get('texconv_path', '') or '').strip()
        if configured and Path(configured).is_file():
            return configured
        discovered = shutil.which('texconv')
        if discovered:
            return discovered
        selected = filedialog.askopenfilename(
            title='Locate DirectXTex texconv.exe',
            filetypes=[('texconv executable', 'texconv.exe'), ('Executable files', '*.exe'), ('All files', '*.*')])
        if not selected:
            return None
        self.settings['texconv_path'] = selected
        self._save_settings()
        return selected

    def export_dds_dialog(self):
        if not self.active_view or self.image is None:
            messagebox.showinfo('No texture loaded', 'Open a texture in the Editor before exporting DDS.')
            return

        dialog = tk.Toplevel(self.root)
        dialog.title('Export DDS')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        content = ttk.Frame(dialog, padding=14)
        content.pack(fill='both', expand=True)

        ttk.Label(content, text=f'Export current edited texture: {self.image_path.name}',
                  font=('Segoe UI', 10, 'bold')).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 12))

        format_var = tk.StringVar(value='BC7')
        quality_var = tk.StringVar(value='Fine / Maximum')
        color_var = tk.StringVar(value='Linear')
        mipmaps_var = tk.BooleanVar(value=False)

        ttk.Label(content, text='DDS format').grid(row=1, column=0, sticky='w', padx=(0, 16), pady=4)
        format_box = ttk.Combobox(content, textvariable=format_var,
                                  values=('Recommended (Anomaly)', 'BC3', 'BC7', 'RGBA8 (uncompressed)'),
                                  state='readonly', width=24)
        format_box.grid(row=1, column=1, sticky='ew', pady=4)

        ttk.Label(content, text='Quality').grid(row=2, column=0, sticky='w', padx=(0, 16), pady=4)
        quality_box = ttk.Combobox(content, textvariable=quality_var,
                                   values=('Quick', 'Standard', 'Fine / Maximum'),
                                   state='readonly', width=24)
        quality_box.grid(row=2, column=1, sticky='ew', pady=4)

        ttk.Label(content, text='Color space').grid(row=3, column=0, sticky='w', padx=(0, 16), pady=4)
        color_box = ttk.Combobox(content, textvariable=color_var,
                                 values=('Linear', 'sRGB'), state='readonly', width=24)
        color_box.grid(row=3, column=1, sticky='ew', pady=4)

        mipmaps_check = ttk.Checkbutton(content, text='Generate full mipmap chain',
                                        variable=mipmaps_var)
        mipmaps_check.grid(row=4, column=0, columnspan=2, sticky='w', pady=(8, 4))

        explanation = ttk.Label(
            content,
            text=('Recommended (Anomaly) exports 32-bit BGRA8 / ARGB8 (DXGI B8G8R8A8_UNORM), '
                  'the compatibility-oriented format documented for Anomaly inventory atlases. '
                  'It uses linear color and no mipmaps. BC7 Fine / Maximum uses DirectXTex’s '
                  'maximum mode search; it is not the same encoder as Intel Texture Works Fine. '
                  'Linear/sRGB changes color interpretation, not compression quality. '
                  'BC3 has a fixed quality path; RGBA8 is uncompressed. Mipmaps are off by default '
                  'to avoid blending neighboring atlas icons.'),
            wraplength=390, justify='left')
        explanation.grid(row=5, column=0, columnspan=2, sticky='w', pady=(6, 12))

        def update_quality_state(_event=None):
            recommended = format_var.get() == 'Recommended (Anomaly)'
            if format_var.get() in ('BC3', 'RGBA8 (uncompressed)', 'Recommended (Anomaly)'):
                quality_var.set('Standard')
                quality_box.configure(state='disabled')
            else:
                quality_box.configure(state='readonly')
                if quality_var.get() == 'Standard':
                    quality_var.set('Fine / Maximum')
            color_box.configure(state='disabled' if recommended else 'readonly')
            mipmaps_check.configure(state='disabled' if recommended else 'normal')
            if recommended:
                color_var.set('Linear')
                mipmaps_var.set(False)

        format_box.bind('<<ComboboxSelected>>', update_quality_state)
        update_quality_state()

        def export():
            output = filedialog.asksaveasfilename(
                parent=dialog, title='Save DDS texture',
                initialdir=str(self.image_path.parent),
                initialfile=f'{self.image_path.stem}.dds',
                defaultextension='.dds',
                filetypes=[('DDS texture', '*.dds')])
            if not output:
                return
            texconv = self._find_texconv()
            if not texconv:
                return

            selected_format = format_var.get()
            recommended = selected_format == 'Recommended (Anomaly)'
            color_suffix = '_SRGB' if color_var.get() == 'sRGB' and not recommended else ''
            if recommended:
                dxgi_format = 'B8G8R8A8_UNORM'
            else:
                format_base = 'R8G8B8A8' if selected_format == 'RGBA8 (uncompressed)' else selected_format
                dxgi_format = f'{format_base}_UNORM{color_suffix}'
            args = [texconv, '-nologo', '-f', dxgi_format,
                    '-m', '1' if recommended or not mipmaps_var.get() else '0', '-y']
            if color_var.get() == 'sRGB' and not recommended:
                args.append('-srgb')
            if selected_format == 'BC7':
                quality_flag = {'Quick': 'q', 'Standard': None,
                                 'Fine / Maximum': 'x'}.get(quality_var.get())
                if quality_flag:
                    args.extend(['-bc', quality_flag])

            progress = tk.Toplevel(dialog)
            progress.title('Exporting DDS')
            progress.transient(dialog)
            progress.resizable(False, False)
            is_uncompressed = selected_format in ('Recommended (Anomaly)', 'RGBA8 (uncompressed)')
            progress_message = 'Writing uncompressed DDS...' if is_uncompressed else 'Compressing texture...'
            ttk.Label(progress, text=progress_message, padding=(22, 14)).pack()
            progress.update_idletasks()
            px = self.root.winfo_rootx() + (self.root.winfo_width() - progress.winfo_reqwidth()) // 2
            py = self.root.winfo_rooty() + (self.root.winfo_height() - progress.winfo_reqheight()) // 2
            progress.geometry(f'+{px}+{py}')
            progress.update()

            try:
                with tempfile.TemporaryDirectory(prefix='gamma_icon_dds_') as temp_dir:
                    temp_root = Path(temp_dir)
                    input_path = temp_root / 'icon_atlas.png'
                    output_dir = temp_root / 'output'
                    output_dir.mkdir()
                    self.image.convert('RGBA').save(input_path, format='PNG')
                    command = args + ['-o', str(output_dir), str(input_path)]
                    result = subprocess.run(command, capture_output=True, text=True,
                                            timeout=300, check=False)
                    generated = output_dir / 'icon_atlas.dds'
                    if result.returncode != 0 or not generated.is_file():
                        details = '\n'.join(part for part in
                                               (result.stdout.strip(), result.stderr.strip()) if part)
                        raise RuntimeError(details or f'texconv exited with code {result.returncode}')
                    verification = self._verify_dds_export(
                        texconv, generated, self.image.copy(), dxgi_format, mipmaps_var.get())
                    shutil.copy2(generated, output)
            except subprocess.TimeoutExpired:
                messagebox.showerror('DDS export timed out',
                                     'Texture compression exceeded five minutes.', parent=dialog)
                return
            except (OSError, RuntimeError) as exc:
                messagebox.showerror('DDS export failed', str(exc), parent=dialog)
                return
            finally:
                try:
                    progress.destroy()
                except tk.TclError:
                    pass

            dialog.destroy()
            self._set_status(f'Exported {Path(output).name} — {dxgi_format}')
            messagebox.showinfo('DDS export complete',
                                f'Created {output}\nFormat: {dxgi_format}\n'
                                f'Quality: {"Recommended" if recommended else quality_var.get()}\n'
                                f'Color space: {"Linear (fixed)" if recommended else color_var.get()}\n'
                                f'Mipmaps: {"disabled (fixed)" if recommended else ("full chain" if mipmaps_var.get() else "disabled")}\n'
                                f'{verification}')

        buttons = ttk.Frame(content)
        buttons.grid(row=6, column=0, columnspan=2, pady=(4, 0))
        ttk.Button(buttons, text='Cancel', command=dialog.destroy).pack(side='left', padx=5)
        ttk.Button(buttons, text='Export', command=export).pack(side='left', padx=5)
        content.columnconfigure(1, weight=1)
        dialog.bind('<Escape>', lambda _event: dialog.destroy())
        dialog.bind('<Return>', lambda _event: export())
        self._center_dialog(dialog)

    def _texture_export_stem(self, texture_name):
        return Path(str(texture_name).replace('\\', '/')).stem or 'texture'

    def export_configs(self):
        if not self.entries:
            messagebox.showwarning('Nothing to export', 'Add or import at least one entry first.')
            return
        folder = filedialog.askdirectory(title='Choose output folder', initialdir=self.config_dir.get() or None)
        if not folder:
            return
        output = Path(folder)
        groups = {}
        for name, entry in self.entries.items():
            groups.setdefault(self._texture_export_stem(entry['texture']), []).append((name, entry))
        created = []
        try:
            for stem, items in sorted(groups.items()):
                override, system = [], []
                for name, entry in sorted(items):
                    texture_ref = ltx_texture_value(entry['texture'])
                    override.extend([f'@[{name}]', f'icons_texture = {texture_ref}',
                        f'inv_grid_x = {entry["x"]}', f'inv_grid_y = {entry["y"]}',
                        f'inv_grid_width = {entry["w"]}', f'inv_grid_height = {entry["h"]}', ''])
                    system.extend([f'![{name}]', f'icons_texture = {texture_ref}',
                        f'inv_grid_x = {entry["x"]}', f'inv_grid_y = {entry["y"]}', ''])
                p1 = output / f'mod_icon_override__{stem}.ltx'
                p2 = output / f'mod_system__{stem}.ltx'
                p1.write_text('\n'.join(override), encoding='utf-8')
                p2.write_text('\n'.join(system), encoding='utf-8')
                created.extend([p1, p2])
        except OSError as exc:
            messagebox.showerror('Export failed', str(exc))
            return
        self._entries_modified = False
        if self.active_view:
            self.active_view['base_entries_modified'] = False
            self.active_view['saved_entries_snapshot'] = copy.deepcopy(self.active_view.get('entries', {}))
            self._refresh_history_dirty_state(self.active_view)
        self._save_settings()
        self._set_status(f'Exported {len(self.entries)} entries into {len(created)} config files')
        messagebox.showinfo('Export complete', 'Created:\n' + '\n'.join(str(path) for path in created))

    def open_selected_config(self, event=None):
        selection = list(self.config_file_list.curselection())
        if event is not None and getattr(event, 'type', None) == tk.EventType.ButtonPress:
            clicked = self.config_file_list.nearest(event.y)
            if clicked not in selection:
                self.config_file_list.selection_clear(0, 'end')
                self.config_file_list.selection_set(clicked)
                selection = [clicked]
        if not selection:
            return 'break'
        paths = [Path(self.config_dir.get()) / self.config_file_list.get(index) for index in selection]
        self._start_file_batch('config', paths)
        return 'break'

    def open_config_document(self, path, content=None):
        path = Path(path).resolve()
        key = str(path).casefold()
        if key in self.config_documents:
            self.config_tabs.select(self.config_documents[key]['frame'])
            return
        if content is None:
            try:
                content = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Could not open config', f'{path}\n{exc}')
                return

        frame = ttk.Frame(self.config_tabs)
        search_bar = ttk.Frame(frame)
        search_bar.pack(fill='x', padx=6, pady=(6, 3))
        ttk.Label(search_bar, text='Find:').pack(side='left', padx=(0, 5))
        search_var = tk.StringVar()
        search_entry = ttk.Entry(search_bar, textvariable=search_var, width=34)
        search_entry.pack(side='left', padx=(0, 5))

        body = ttk.Panedwindow(frame, orient='horizontal')
        body.pack(fill='both', expand=True, padx=4, pady=(0, 4))
        text_frame = ttk.Frame(body)
        body.add(text_frame, weight=1)
        entry_lists_panel = ttk.Frame(body, padding=(4, 0, 0, 0))
        # The shared entry browsers are displayed in the Data tab.
        line_numbers = tk.Text(
            text_frame, width=5, padx=5, pady=6, wrap='none',
            font=('Consolas', 10), takefocus=0, state='disabled',
            background='#eeeeee', foreground='#777777',
            borderwidth=0, highlightthickness=0
        )
        editor = tk.Text(
            text_frame, wrap='none', undo=True, font=('Consolas', 10),
            foreground='#000000', padx=8, pady=6, tabs=('4c',)
        )
        def refresh_line_numbers(_event=None):
            try:
                if not editor.winfo_exists() or not line_numbers.winfo_exists():
                    return
                count = int(editor.index('end-1c').split('.')[0])
                width = max(4, len(str(count)) + 1)
                line_numbers.configure(width=width, state='normal')
                line_numbers.delete('1.0', 'end')
                line_numbers.insert('1.0', '\n'.join(str(number) for number in range(1, count + 1)))
                line_numbers.configure(state='disabled')
                first, _last = editor.yview()
                line_numbers.yview_moveto(first)
            except tk.TclError:
                pass
        def sync_editor_scroll(first, last):
            yscroll.set(first, last)
            try:
                line_numbers.yview_moveto(first)
            except tk.TclError:
                pass
        yscroll = ttk.Scrollbar(text_frame, orient='vertical', command=editor.yview)
        xscroll = ttk.Scrollbar(text_frame, orient='horizontal', command=editor.xview)
        editor.configure(yscrollcommand=sync_editor_scroll, xscrollcommand=xscroll.set)
        line_numbers.grid(row=0, column=0, sticky='ns')
        editor.grid(row=0, column=1, sticky='nsew')
        yscroll.grid(row=0, column=2, sticky='ns')
        xscroll.grid(row=1, column=1, sticky='ew')
        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(1, weight=1)
        editor.insert('1.0', content)
        editor.edit_modified(False)
        refresh_line_numbers()

        syntax_colors = {
            'comment': '#918B6B',
            'section': '#6b6b6b',
            'icons_texture': '#52a5ff',
            'inv_grid_xy': '#00cc58',
            'inv_grid_wh': '#cc618f',
            'search': '#665c00',
            'current_search': '#a65e00',
        }
        for tag, color in syntax_colors.items():
            if tag in ('search', 'current_search'):
                editor.tag_configure(tag, background=color, foreground='#ffffff')
            else:
                editor.tag_configure(tag, foreground=color)
        editor.tag_raise('search')
        editor.tag_raise('current_search')

        doc = {
            'path': path, 'frame': frame, 'editor': editor,
            'search_var': search_var, 'search_entry': search_entry,
            'syntax_colors': syntax_colors, 'highlight_after': None,
            'line_numbers': line_numbers, 'refresh_line_numbers': refresh_line_numbers,
            'search_matches': [], 'search_index': -1,
            'selected_entry_name': None, 'entry_line_map': {},
            'entry_refresh_after': None,
        }
        self.config_documents[key] = doc
        self._build_document_entry_lists(doc, entry_lists_panel)
        self._refresh_document_entry_lists(doc)

        def highlight_syntax(_event=None, d=doc):
            widget = d['editor']
            if d.get('highlight_after') is not None:
                try:
                    widget.after_cancel(d['highlight_after'])
                except tk.TclError:
                    pass

            def apply():
                d['highlight_after'] = None
                try:
                    if not widget.winfo_exists():
                        return
                    for tag in ('comment', 'section', 'icons_texture', 'inv_grid_xy', 'inv_grid_wh'):
                        widget.tag_remove(tag, '1.0', 'end')

                    line_count = int(widget.index('end-1c').split('.')[0])
                    assignment_tags = {
                        'icons_texture': 'icons_texture',
                        'inv_grid_x': 'inv_grid_xy',
                        'inv_grid_y': 'inv_grid_xy',
                        'inv_grid_width': 'inv_grid_wh',
                        'inv_grid_height': 'inv_grid_wh',
                    }
                    for line_no in range(1, line_count + 1):
                        line = widget.get(f'{line_no}.0', f'{line_no}.end')
                        stripped = line.lstrip()
                        if not stripped:
                            continue

                        if stripped.startswith(';'):
                            widget.tag_add('comment', f'{line_no}.0', f'{line_no}.end')
                            continue

                        if stripped.startswith(('!', '@')):
                            widget.tag_add('section', f'{line_no}.0', f'{line_no}.end')
                            continue

                        if '=' not in line:
                            continue
                        key = line.split('=', 1)[0].strip().casefold()
                        tag = assignment_tags.get(key)
                        if tag:
                            widget.tag_add(tag, f'{line_no}.0', f'{line_no}.end')
                except tk.TclError:
                    return

            try:
                d['highlight_after'] = widget.after(90, apply)
            except tk.TclError:
                d['highlight_after'] = None

        def refresh_search(d=doc):
            widget = d['editor']
            try:
                widget.tag_remove('search', '1.0', 'end')
                widget.tag_remove('current_search', '1.0', 'end')
                term = d['search_var'].get()
                d['search_matches'] = []
                d['search_index'] = -1
                if not term:
                    return
                pos = '1.0'
                while True:
                    found = widget.search(term, pos, stopindex='end', nocase=True)
                    if not found:
                        break
                    end = f'{found}+{len(term)}c'
                    d['search_matches'].append((found, end))
                    widget.tag_add('search', found, end)
                    pos = end
            except tk.TclError:
                return

        def move_search(step, d=doc):
            term = d['search_var'].get()
            if not term:
                d['search_entry'].focus_set()
                return
            refresh_search(d)
            matches = d['search_matches']
            if not matches:
                self._set_status(f'No matches for “{term}”')
                return
            index = d['search_index']
            index = ((0 if step > 0 else len(matches) - 1) if index < 0
                     else (index + step) % len(matches))
            d['search_index'] = index
            for tag in ('search', 'current_search'):
                d['editor'].tag_remove(tag, '1.0', 'end')
            for i, (match_start, match_end) in enumerate(matches):
                d['editor'].tag_add(
                    'current_search' if i == index else 'search',
                    match_start, match_end
                )
            match_start, match_end = matches[index]
            d['editor'].see(match_start)
            d['editor'].mark_set('insert', match_end)
            d['editor'].focus_set()
            self._set_status(f'Match {index + 1} of {len(matches)}')

        ttk.Button(search_bar, text='↑', width=3,
                   command=lambda: move_search(-1)).pack(side='left', padx=(0, 3))
        ttk.Button(search_bar, text='↓', width=3,
                   command=lambda: move_search(1)).pack(side='left', padx=(0, 5))
        ttk.Button(search_bar, text='×', width=3,
                   command=lambda: search_var.set('')).pack(side='left')
        ttk.Button(search_bar, text='Check', command=lambda d=doc: self.check_config_document(d)).pack(side='left', padx=(6, 0))
        ttk.Checkbutton(search_bar, text='Track entry', variable=self.track_entry).pack(side='left', padx=(6, 0))
        search_var.trace_add('write', lambda *_args: refresh_search())
        search_entry.bind('<Return>', lambda _event: move_search(1))
        search_entry.bind('<Shift-Return>', lambda _event: move_search(-1))
        search_entry.bind(
            '<Escape>',
            lambda _event: (search_var.set(''), editor.focus_set(), 'break')[-1]
        )
        editor.bind('<KeyRelease>', highlight_syntax, add='+')
        editor.bind('<KeyRelease>', refresh_line_numbers, add='+')
        editor.bind('<KeyRelease>', lambda _event, d=doc: self._schedule_document_entry_refresh(d), add='+')
        editor.bind(
            '<<Paste>>', lambda _event: editor.after_idle(
                lambda: (highlight_syntax(), refresh_line_numbers(), self._schedule_document_entry_refresh(doc))), add='+'
        )
        editor.bind(
            '<<Cut>>', lambda _event: editor.after_idle(
                lambda: (highlight_syntax(), refresh_line_numbers(), self._schedule_document_entry_refresh(doc))), add='+'
        )
        editor.bind(
            '<Control-f>',
            lambda _event: (search_entry.focus_set(), search_entry.select_range(0, 'end'), 'break')[-1]
        )
        editor.bind(
            '<Control-F>',
            lambda _event: (search_entry.focus_set(), search_entry.select_range(0, 'end'), 'break')[-1]
        )
        doc['highlight_syntax'] = highlight_syntax
        highlight_syntax()

        self.config_tabs.add(frame, text='')
        self._create_file_tab_header(
            self.config_tab_bar, self.config_tab_headers, key, path.name, frame,
            lambda d=doc: self.reload_config_tab(d),
            lambda d=doc: self.close_config_tab(d))
        self.config_tabs.select(frame)
        self._sync_file_tab_headers(self.config_tabs, self.config_tab_headers)
        self._update_config_tab_scrollregion()
        self._update_config_tab_actions()
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()

    def save_active_config(self):
        selected = self.config_tabs.select()
        if not selected:
            messagebox.showinfo('No config open', 'Open a config file before saving.')
            return
        doc = next(
            (item for item in self.config_documents.values()
             if str(item['frame']) == selected),
            None,
        )
        if not doc:
            return
        path = doc['path'].resolve()
        assigned = [
            (view_key, view) for view_key, view in self.texture_views.items()
            if view.get('config_path') and view['config_path'].resolve() == path
        ]
        if assigned:
            answer = messagebox.askyesno(
                'Update Editor data?',
                f'This config is assigned to {len(assigned)} Editor tab(s). Save and update those workspaces?'
            )
            if not answer:
                return
        content = doc['editor'].get('1.0', 'end-1c')
        try:
            path.write_text(content, encoding='utf-8')
            doc['editor'].edit_modified(False)
        except OSError as exc:
            messagebox.showerror('Save failed', str(exc))
            return
        if assigned:
            previous_key = self.active_texture_path
            for view_key, view in assigned:
                self.texture_tabs.select(view['frame'])
                self.on_texture_tab_changed()
                self.import_config_paths(path, view_key)
            if previous_key in self.texture_views:
                self.texture_tabs.select(self.texture_views[previous_key]['frame'])
                self.on_texture_tab_changed()
        self._set_status(
            f'Saved {path.name}' +
            (f' and refreshed {len(assigned)} Editor workspace(s)' if assigned else '')
        )
        messagebox.showinfo('Saved', f'Saved {path.name}.')


    # Keep the original document editor implementation, but route each document
    # into its dedicated notebook (override on the left, system on the right).
    _build_editor_page_original = _build_editor_page
    _open_config_document_original = open_config_document
    _save_active_config_original = save_active_config
    _close_config_tab_original = close_config_tab
    _reload_config_tab_original = reload_config_tab

    def _build_editor_page(self):
        self._build_editor_page_original()
        # The three shared entry browsers now live in Data, not in Editor.
        try:
            parent = self.entry_list.master.master.master
            parent.destroy()
        except (AttributeError, tk.TclError):
            pass

    def _config_kind(self, path):
        name = Path(path).name.casefold()
        if 'mod_icon_override_' in name:
            return 'override'
        if 'mod_system_' in name:
            return 'system'
        return None

    def _config_group(self, kind):
        if kind == 'override':
            return {
                'notebook': self.override_tabs,
                'canvas': self.override_tab_canvas,
                'bar': self.override_tab_bar,
                'headers': self.override_tab_headers,
                'menu': self.override_tab_menu,
                'selector': self.override_tab_selector,
                'assign': self.override_assign_texture_button,
                'reload': self.override_reload_config_button,
                'kind': 'override',
            }
        return {
            'notebook': self.config_tabs,
            'canvas': self.config_tab_canvas,
            'bar': self.config_tab_bar,
            'headers': self.config_tab_headers,
            'menu': self.config_tab_menu,
            'selector': self.config_tab_selector,
            'assign': self.assign_texture_button,
            'reload': self.reload_config_button,
            'kind': 'system',
        }

    def _config_notebook_for_doc(self, doc):
        if doc and doc.get('kind') == 'override':
            return self.override_tabs
        return self.config_tabs

    def _select_config_document(self, doc):
        if not doc:
            return
        kind = doc.get('kind') or self._config_kind(doc.get('path', ''))
        if kind:
            self.active_config_kind = kind
            self._config_group(kind)['notebook'].select(doc['frame'])
            self._update_config_tab_actions()

    def _selected_config_document(self, kind=None):
        kind = kind or getattr(self, 'active_config_kind', 'system')
        group = self._config_group(kind)
        selected = group['notebook'].select()
        if not selected:
            return None
        return next((doc for doc in self.config_documents.values()
                     if str(doc['frame']) == selected), None)

    def _selected_config_frame(self):
        doc = self._selected_config_document()
        return str(doc['frame']) if doc else ''

    def _build_data_page(self):
        upper = ttk.Frame(self.data_page, padding=(8, 8, 8, 4))
        upper.pack(fill='x')
        upper.columnconfigure(0, weight=2)
        upper.columnconfigure(1, weight=3)

        dirs = ttk.Frame(upper)
        dirs.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
        texture_row = ttk.Frame(dirs)
        texture_row.pack(fill='x', pady=(0, 5))
        ttk.Label(texture_row, text='Default texture directory:', width=25).pack(side='left')
        self.texture_dir_entry = ttk.Entry(
            texture_row, textvariable=self.texture_dir, width=60, state='disabled')
        self.texture_dir_entry.pack(side='left', padx=(0, 5), fill='x', expand=True)
        self.texture_dir_lock_button = ttk.Button(
            texture_row, text='🔒', width=3,
            command=lambda: self._toggle_directory_lock('texture'))
        self.texture_dir_lock_button.pack(side='left', padx=(0, 4))
        ttk.Button(texture_row, text='...', width=4,
                   command=self.choose_texture_directory).pack(side='left')

        config_row = ttk.Frame(dirs)
        config_row.pack(fill='x')
        ttk.Label(config_row, text='Default config directory:', width=25).pack(side='left')
        self.config_dir_entry = ttk.Entry(
            config_row, textvariable=self.config_dir, width=60, state='disabled')
        self.config_dir_entry.pack(side='left', padx=(0, 5), fill='x', expand=True)
        self.config_dir_lock_button = ttk.Button(
            config_row, text='🔒', width=3,
            command=lambda: self._toggle_directory_lock('config'))
        self.config_dir_lock_button.pack(side='left', padx=(0, 4))
        ttk.Button(config_row, text='...', width=4,
                   command=self.choose_config_directory).pack(side='left')

        for entry in (self.texture_dir_entry, self.config_dir_entry):
            entry.bind('<FocusIn>', self._clear_directory_entry_selection, add='+')
            entry.bind('<ButtonPress-1>', self._start_directory_text_drag, add='+')
            entry.bind('<B1-Motion>', self._track_directory_text_drag, add='+')
            entry.bind('<ButtonRelease-1>', self._stop_directory_text_drag, add='+')
        self.texture_dir.trace_add('write', self._on_directory_changed)
        self.config_dir.trace_add('write', self._on_directory_changed)

        # Keep Icon definition in its original position beneath the directory fields.
        ttk.Label(dirs, text='Icon definition', font=('Segoe UI', 12, 'bold')).pack(
            anchor='w', pady=(8, 0))
        ttk.Label(dirs, text='Texture file').pack(anchor='w')
        ttk.Entry(dirs, textvariable=self.texture, state='disabled', width=100).pack(
            anchor='w', pady=(2, 6))
        ttk.Label(dirs, text='Config file').pack(anchor='w')
        ttk.Entry(dirs, textvariable=self.config_file, state='disabled', width=100).pack(
            anchor='w', pady=(2, 8))

        lists = ttk.Frame(upper)
        lists.grid(row=0, column=1, sticky='nsew')
        lists.columnconfigure((0, 1, 2), weight=1, uniform='data_entry_lists')
        lists.rowconfigure(0, weight=1)
        self._build_global_entry_lists(lists)

        files = ttk.Panedwindow(self.data_page, orient='horizontal')
        files.pack(fill='both', expand=True, padx=8, pady=(0, 5))
        texture_panel = ttk.Frame(files, padding=5)
        system_panel = ttk.Frame(files, padding=5)
        override_panel = ttk.Frame(files, padding=5)
        files.add(texture_panel, weight=1)
        files.add(system_panel, weight=1)
        files.add(override_panel, weight=1)

        ttk.Label(texture_panel, text='Readable texture files',
                  font=('Segoe UI', 10, 'bold')).pack(anchor='w')
        texture_holder = ttk.Frame(texture_panel)
        texture_holder.pack(fill='both', expand=True, pady=(4, 0))
        self.texture_file_list = tk.Listbox(
            texture_holder, activestyle='dotbox', selectmode='extended',
            exportselection=False)
        texture_scroll = ttk.Scrollbar(
            texture_holder, orient='vertical', command=self.texture_file_list.yview)
        self.texture_file_list.configure(yscrollcommand=texture_scroll.set)
        self.texture_file_list.pack(side='left', fill='both', expand=True)
        texture_scroll.pack(side='right', fill='y')
        self.texture_file_list.bind('<Double-Button-1>', self.open_selected_texture)
        self.texture_file_list.bind('<Return>', self.open_selected_texture)
        self.texture_file_list.bind('<Control-a>', self.select_all_texture_files)
        self.texture_file_list.bind('<Control-A>', self.select_all_texture_files)

        ttk.Label(system_panel, text='Readable mod system files',
                  font=('Segoe UI', 10, 'bold')).pack(anchor='w')
        system_holder = ttk.Frame(system_panel)
        system_holder.pack(fill='both', expand=True, pady=(4, 0))
        self.config_file_list = tk.Listbox(
            system_holder, activestyle='dotbox', selectmode='extended',
            exportselection=False)
        system_scroll = ttk.Scrollbar(
            system_holder, orient='vertical', command=self.config_file_list.yview)
        self.config_file_list.configure(yscrollcommand=system_scroll.set)
        self.config_file_list.pack(side='left', fill='both', expand=True)
        system_scroll.pack(side='right', fill='y')
        self.config_file_list.bind('<Double-Button-1>', self.open_selected_config)
        self.config_file_list.bind('<Return>', self.open_selected_config)
        self.config_file_list.bind('<Control-a>', self.select_all_config_files)
        self.config_file_list.bind('<Control-A>', self.select_all_config_files)

        ttk.Label(override_panel, text='Readable override files',
                  font=('Segoe UI', 10, 'bold')).pack(anchor='w')
        override_holder = ttk.Frame(override_panel)
        override_holder.pack(fill='both', expand=True, pady=(4, 0))
        self.override_file_list = tk.Listbox(
            override_holder, activestyle='dotbox', selectmode='extended',
            exportselection=False)
        override_scroll = ttk.Scrollbar(
            override_holder, orient='vertical', command=self.override_file_list.yview)
        self.override_file_list.configure(yscrollcommand=override_scroll.set)
        self.override_file_list.pack(side='left', fill='both', expand=True)
        override_scroll.pack(side='right', fill='y')
        self.override_file_list.bind('<Double-Button-1>', self.open_selected_override)
        self.override_file_list.bind('<Return>', self.open_selected_override)
        self.override_file_list.bind('<Control-a>', self.select_all_override_files)
        self.override_file_list.bind('<Control-A>', self.select_all_override_files)

        editors = ttk.Panedwindow(self.data_page, orient='horizontal')
        editors.pack(fill='both', expand=True, padx=8, pady=(0, 8))
        override_editor = ttk.LabelFrame(
            editors, text='mod_icon_override_ editor', padding=5)
        system_editor = ttk.LabelFrame(
            editors, text='mod_system_ editor', padding=5)
        editors.add(override_editor, weight=1)
        editors.add(system_editor, weight=1)
        self._build_config_editor_group(override_editor, 'override')
        self._build_config_editor_group(system_editor, 'system')
        self.active_config_kind = 'system'
        self._update_config_tab_mousewheel_bindings()

    def _build_global_entry_lists(self, parent):
        definitions = (
            ('Configured entries', 'entry_list', self.on_entry_select),
            ('Entries sharing tiles with this entry', 'shared_tile_list',
             self.on_shared_tile_entry_select),
            ('Entries using selected tiles', 'tile_match_list', self.on_tile_entry_select),
        )
        for column, (title, attribute, callback) in enumerate(definitions):
            group = ttk.LabelFrame(parent, text=title, padding=4)
            group.grid(row=0, column=column, sticky='nsew',
                       padx=(0 if column == 0 else 3, 0 if column == 2 else 3))
            holder = ttk.Frame(group)
            holder.pack(fill='both', expand=True)
            options = {'height': 6, 'activestyle': 'dotbox', 'exportselection': False}
            if attribute == 'entry_list':
                options.update(selectbackground='#ffdf4d', selectforeground='#202020')
            listing = tk.Listbox(holder, **options)
            scrollbar = ttk.Scrollbar(holder, orient='vertical', command=listing.yview)
            listing.configure(yscrollcommand=scrollbar.set)
            listing.pack(side='left', fill='both', expand=True)
            scrollbar.pack(side='right', fill='y')
            listing.bind('<<ListboxSelect>>', callback)
            setattr(self, attribute, listing)

    def _build_config_editor_group(self, parent, kind):
        if kind == 'override':
            self.override_tab_headers = {}
        else:
            self.config_tab_headers = {}
        group = self._config_group(kind) if hasattr(self, 'config_tabs') else None
        canvas = tk.Canvas(parent, height=30, highlightthickness=0, bd=0,
                           xscrollincrement=24)
        canvas.pack(fill='x')
        bar = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=bar, anchor='nw')
        bar.bind('<Configure>', lambda _event, k=kind: self._update_config_group_scrollregion(k))
        canvas.bind('<Configure>', lambda _event, k=kind: self._update_config_group_scrollregion(k))
        menu = tk.Menu(parent, tearoff=False)
        selector_icon = self._load_ui_icon('chevrons-right.png', 18)
        selector = ttk.Button(parent, text='', image=selector_icon,
                              command=lambda k=kind: self._show_config_tab_menu(k),
                              takefocus=False, width=3)
        selector._toolbar_icon = selector_icon
        selector._tooltip_text = 'Select an open config tab'
        # Place the selector at the right edge; the canvas stops before it.
        canvas.pack_forget()
        strip = ttk.Frame(parent)
        strip.pack(fill='x')
        selector.pack(in_=strip, side='right', padx=(4, 0))
        canvas.pack(in_=strip, side='left', fill='x', expand=True)
        action_bar = ttk.Frame(parent)
        action_bar.pack(fill='x', pady=(1, 2))
        action_group = ttk.Frame(action_bar)
        action_group.pack(anchor='center')
        assign = ttk.Button(
            action_group, text='Assign texture...',
            command=lambda k=kind: self._assign_texture_for_kind(k))
        reload_button = ttk.Button(
            action_group, text='Reload config',
            command=lambda k=kind: self._reload_config_for_kind(k))
        assign.pack(side='left', padx=3)
        reload_button.pack(side='left', padx=3)
        notebook = ttk.Notebook(parent, style='Hidden.TNotebook')
        notebook.pack(fill='both', expand=True)
        notebook.bind('<<NotebookTabChanged>>',
                      lambda event, k=kind: self._on_config_group_changed(k))
        scroll = ttk.Scrollbar(parent, orient='horizontal', command=canvas.xview)
        scroll.pack(fill='x')
        canvas.configure(xscrollcommand=scroll.set)

        if kind == 'override':
            self.override_tab_canvas, self.override_tab_bar = canvas, bar
            self.override_tab_menu, self.override_tab_selector = menu, selector
            self.override_tabs = notebook
            self.override_tab_scroll = scroll
            self.override_assign_texture_button = assign
            self.override_reload_config_button = reload_button
            self.override_selector_icon = selector_icon
        else:
            self.config_tab_canvas, self.config_tab_bar = canvas, bar
            self.config_tab_menu, self.config_tab_selector = menu, selector
            self.config_tabs = notebook
            self.config_tab_scroll = scroll
            self.assign_texture_button = assign
            self.reload_config_button = reload_button
            self.config_selector_icon = selector_icon

    def _update_config_group_scrollregion(self, kind):
        group = self._config_group(kind)
        self._update_tab_scrollregion(group['canvas'], group['headers'])
        try:
            selected = group['notebook'].select()
            if selected:
                item = next((v for v in group['headers'].values()
                             if str(v['frame']) == selected), None)
                if item:
                    x = item['header'].winfo_x()
                    width = item['header'].winfo_width()
                    left, right = group['canvas'].xview()
                    visible_width = group['canvas'].winfo_width()
                    if x < group['canvas'].canvasx(0):
                        group['canvas'].xview_moveto(max(0, x / max(1, group['canvas'].bbox('all')[2])))
                    elif x + width > group['canvas'].canvasx(0) + visible_width:
                        group['canvas'].xview_moveto(
                            min(1, (x + width - visible_width) /
                                max(1, group['canvas'].bbox('all')[2])))
        except (tk.TclError, TypeError, IndexError):
            pass

    def _show_config_tab_menu(self, kind):
        group = self._config_group(kind)
        menu = group['menu']
        menu.delete(0, 'end')
        selected = group['notebook'].select()
        for doc in self.config_documents.values():
            if doc.get('kind') != kind:
                continue
            label = doc['path'].name
            if str(doc['frame']) == selected:
                label = '✓ ' + label
            menu.add_command(label=label,
                             command=lambda d=doc: self._select_config_document(d))
        if not menu.index('end') is None:
            selector = group['selector']
            try:
                menu.tk_popup(selector.winfo_rootx(),
                              selector.winfo_rooty() + selector.winfo_height())
            finally:
                menu.grab_release()

    def _on_config_group_changed(self, kind):
        group = self._config_group(kind)
        self.active_config_kind = kind
        self._sync_file_tab_headers(group['notebook'], group['headers'])
        self._update_config_tab_actions()
        self._update_config_group_scrollregion(kind)

    def _on_config_tab_mousewheel(self, event, kind):
        group = self._config_group(kind)
        try:
            widget = self.root.winfo_containing(event.x_root, event.y_root)
            while widget is not None and widget is not group['canvas']:
                widget = getattr(widget, 'master', None)
            if widget is not group['canvas']:
                return
            if getattr(event, 'num', None) == 4:
                steps = -2
            elif getattr(event, 'num', None) == 5:
                steps = 2
            else:
                steps = -2 if event.delta > 0 else 2
            group['canvas'].xview_scroll(steps, 'units')
            return 'break'
        except (tk.TclError, AttributeError):
            return

    def _create_file_tab_header(self, parent, registry, key, title, frame,
                                reload_command, close_command, action_commands=None):
        header = ttk.Frame(parent)
        select_button = ttk.Button(
            header, text=title, style='TNotebook.Tab',
            command=lambda f=frame: self._select_file_tab(f))
        select_button.pack(side='left', fill='y')
        close_icon = self._load_ui_icon('x.png', 14)
        close_button = ttk.Button(
            header, text='' if close_icon else '×', image=close_icon,
            width=2, style='Toolbutton', command=close_command, takefocus=False)
        close_button._toolbar_icon = close_icon
        close_button.pack(side='left', fill='y')
        select_button._tooltip_text = f'Select {title}'
        close_button._tooltip_text = f'Close {title}'
        header.pack(side='left', padx=(0, 2), pady=1)
        registry[key] = {
            'frame': frame, 'header': header,
            'select_button': select_button, 'close_button': close_button,
            'action_buttons': [],
        }

    def _select_file_tab(self, frame):
        if any(str(v['frame']) == str(frame) for v in self.texture_views.values()):
            self.texture_tabs.select(frame)
            return
        doc = next((d for d in self.config_documents.values()
                    if str(d['frame']) == str(frame)), None)
        if doc:
            self._select_config_document(doc)

    def _update_config_tab_scrollregion(self, event=None):
        kind = getattr(self, 'active_config_kind', 'system')
        self._update_config_group_scrollregion(kind)

    def _update_config_tab_actions(self):
        kind = getattr(self, 'active_config_kind', 'system')
        group = self._config_group(kind)
        doc = self._selected_config_document(kind)
        if not doc:
            group['assign'].configure(text='Assign texture...', state='disabled')
            group['reload'].configure(state='disabled')
            return
        assigned = bool(self._views_assigned_to_config(doc['path']))
        group['assign'].configure(
            text='Reassign texture...' if assigned else 'Assign texture...', state='normal')
        group['reload'].configure(state='normal')

    def _assign_texture_for_kind(self, kind):
        doc = self._selected_config_document(kind)
        if doc:
            self.assign_config_to_editor_tab(doc)

    def _reload_config_for_kind(self, kind):
        doc = self._selected_config_document(kind)
        if doc:
            self.reload_config_tab(doc)

    def _sync_config_group_aliases(self, kind):
        group = self._config_group(kind)
        self.config_tabs = group['notebook']
        self.config_tab_canvas = group['canvas']
        self.config_tab_bar = group['bar']
        self.config_tab_headers = group['headers']

    def _restore_config_group_aliases(self):
        self.config_tabs = self._config_group('system')['notebook']
        self.config_tab_canvas = self._config_group('system')['canvas']
        self.config_tab_bar = self._config_group('system')['bar']
        self.config_tab_headers = self._config_group('system')['headers']

    def open_config_document(self, path, content=None):
        path = Path(path).resolve()
        kind = self._config_kind(path)
        if not kind:
            messagebox.showwarning(
                'Unsupported config filename',
                'The Data editors only open files whose names contain '
                '"mod_icon_override_" or "mod_system_".')
            return
        key = str(path).casefold()
        if key in self.config_documents:
            self._select_config_document(self.config_documents[key])
            return
        previous_kind = getattr(self, 'active_config_kind', 'system')
        self._sync_config_group_aliases(kind)
        self.active_config_kind = kind
        try:
            self._open_config_document_original(path, content=content)
        finally:
            self._restore_config_group_aliases()
        doc = self.config_documents.get(key)
        if doc:
            doc['kind'] = kind
            doc['notebook'] = self._config_group(kind)['notebook']
            doc['tab_canvas'] = self._config_group(kind)['canvas']
            doc['tab_headers'] = self._config_group(kind)['headers']
            self.active_config_kind = kind
            self._on_config_group_changed(kind)
        else:
            self.active_config_kind = previous_kind
        self._refresh_all_document_entry_lists()

    def _build_document_entry_lists(self, doc, parent):
        # Entry browsers are shared globally in the Data tab.
        doc['entry_list_widgets'] = {}
        doc['entry_list_names'] = {}

    def _select_config_document(self, doc):
        if not doc:
            return
        kind = doc.get('kind') or self._config_kind(doc['path'])
        if not kind:
            return
        doc['kind'] = kind
        self.active_config_kind = kind
        self._config_group(kind)['notebook'].select(doc['frame'])
        self._on_config_group_changed(kind)

    def _select_config_doc_for_save(self, kind):
        doc = self._selected_config_document(kind)
        if doc:
            self._select_config_document(doc)
        return doc

    def save_active_config(self, kind=None):
        kind = kind or getattr(self, 'active_config_kind', 'system')
        doc = self._select_config_doc_for_save(kind)
        if not doc:
            messagebox.showinfo('No config open', 'Open a config file before saving.')
            return
        self._sync_config_group_aliases(kind)
        try:
            self._save_active_config_original()
        finally:
            self._restore_config_group_aliases()

    def close_config_tab(self, doc):
        kind = doc.get('kind') or self._config_kind(doc['path'])
        self._sync_config_group_aliases(kind)
        try:
            self._close_config_tab_original(doc)
        finally:
            self._restore_config_group_aliases()

    def reload_config_tab(self, doc):
        kind = doc.get('kind') or self._config_kind(doc['path'])
        self._sync_config_group_aliases(kind)
        try:
            return self._reload_config_tab_original(doc)
        finally:
            self._restore_config_group_aliases()

    def _focus_config_entry(self, doc, name):
        if not self.track_entry.get() or not doc:
            return
        self._document_entry_data(doc)
        line_no = doc.get('entry_line_map', {}).get(name)
        if not line_no:
            return
        self.main_tabs.select(self.data_page)
        self._select_config_document(doc)
        editor = doc['editor']
        editor.see(f'{line_no}.0')
        editor.mark_set('insert', f'{line_no}.0')
        editor.focus_set()

    def _update_config_group_for_doc(self, doc):
        kind = doc.get('kind') or self._config_kind(doc['path'])
        group = self._config_group(kind)
        self._sync_file_tab_headers(group['notebook'], group['headers'])
        self._update_config_group_scrollregion(kind)

    def _paired_config_paths(self, paths):
        expanded = []
        seen = set()
        for raw_path in paths:
            path = Path(raw_path).resolve()
            key = str(path).casefold()
            if key not in seen:
                seen.add(key)
                expanded.append(path)
            name = path.name
            kind = self._config_kind(path)
            if not kind:
                continue
            prefix = 'mod_icon_override_' if kind == 'system' else 'mod_system_'
            counterpart_name = prefix + name.split(
                'mod_system_' if kind == 'system' else 'mod_icon_override_', 1)[1]
            counterpart = path.with_name(counterpart_name)
            counterpart_key = str(counterpart).casefold()
            if counterpart.is_file() and counterpart_key not in seen:
                seen.add(counterpart_key)
                expanded.append(counterpart)
        return expanded

    def open_selected_config(self, event=None):
        selection = list(self.config_file_list.curselection())
        if event is not None and getattr(event, 'type', None) == tk.EventType.ButtonPress:
            clicked = self.config_file_list.nearest(event.y)
            if clicked not in selection:
                self.config_file_list.selection_clear(0, 'end')
                self.config_file_list.selection_set(clicked)
                selection = [clicked]
        if not selection:
            return 'break'
        paths = [Path(self.config_dir.get()) / self.config_file_list.get(index)
                 for index in selection]
        self._start_file_batch('config', self._paired_config_paths(paths))
        return 'break'

    def open_selected_override(self, event=None):
        selection = list(self.override_file_list.curselection())
        if event is not None and getattr(event, 'type', None) == tk.EventType.ButtonPress:
            clicked = self.override_file_list.nearest(event.y)
            if clicked not in selection:
                self.override_file_list.selection_clear(0, 'end')
                self.override_file_list.selection_set(clicked)
                selection = [clicked]
        if not selection:
            return 'break'
        paths = [Path(self.config_dir.get()) / self.override_file_list.get(index)
                 for index in selection]
        self._start_file_batch('config', self._paired_config_paths(paths))
        return 'break'

    def select_all_override_files(self, event=None):
        self.override_file_list.selection_set(0, 'end')
        if self.override_file_list.size():
            self.override_file_list.see(self.override_file_list.size() - 1)
        return 'break'

    def select_all_config_files(self, event=None):
        self.config_file_list.selection_set(0, 'end')
        if self.config_file_list.size():
            self.config_file_list.see(self.config_file_list.size() - 1)
        return 'break'

    def _refresh_directory_lists(self):
        self.texture_file_list.delete(0, 'end')
        self.config_file_list.delete(0, 'end')
        self.override_file_list.delete(0, 'end')
        tdir = Path(self.texture_dir.get()) if self.texture_dir.get() else None
        cdir = Path(self.config_dir.get()) if self.config_dir.get() else None
        if tdir and tdir.is_dir():
            for path in sorted(
                    (p for p in tdir.iterdir()
                     if p.is_file() and p.suffix.lower() in TEXTURE_EXTENSIONS),
                    key=lambda p: p.name.casefold()):
                if self._texture_readable(path):
                    self.texture_file_list.insert('end', path.name)
        if cdir and cdir.is_dir():
            for path in sorted(
                    (p for p in cdir.iterdir()
                     if p.is_file() and p.suffix.lower() in CONFIG_EXTENSIONS),
                    key=lambda p: p.name.casefold()):
                kind = self._config_kind(path)
                if not kind:
                    continue
                try:
                    path.read_text(encoding='utf-8-sig')
                except (OSError, UnicodeError):
                    continue
                target = self.override_file_list if kind == 'override' else self.config_file_list
                target.insert('end', path.name)

    def _update_config_tab_mousewheel_bindings(self):
        self.root.bind_all(
            '<MouseWheel>',
            lambda event: self._on_config_tab_mousewheel(event, 'system'), add='+')
        self.root.bind_all(
            '<MouseWheel>',
            lambda event: self._on_config_tab_mousewheel(event, 'override'), add='+')
        self.root.bind_all(
            '<Button-4>',
            lambda event: self._on_config_tab_mousewheel(event, 'system'), add='+')
        self.root.bind_all(
            '<Button-4>',
            lambda event: self._on_config_tab_mousewheel(event, 'override'), add='+')
        self.root.bind_all(
            '<Button-5>',
            lambda event: self._on_config_tab_mousewheel(event, 'system'), add='+')
        self.root.bind_all(
            '<Button-5>',
            lambda event: self._on_config_tab_mousewheel(event, 'override'), add='+')

    def export_configs(self):
        documents = sorted(
            self.config_documents.values(),
            key=lambda doc: (doc['path'].name.casefold(), str(doc['path']).casefold()))
        if not documents:
            messagebox.showwarning(
                'No config files loaded',
                'Open the mod_icon_override_ and/or mod_system_ files you want to export first.')
            return
        folder = filedialog.askdirectory(
            title='Choose output folder', initialdir=self.config_dir.get() or None)
        if not folder:
            return
        output = Path(folder)
        created = []
        try:
            for doc in documents:
                destination = output / doc['path'].name
                content = doc['editor'].get('1.0', 'end-1c')
                destination.write_text(content, encoding='utf-8')
                doc['editor'].edit_modified(False)
                created.append(destination)
        except OSError as exc:
            messagebox.showerror('Export failed', str(exc))
            return
        self._set_status(f'Exported {len(created)} config file(s) with their original filenames')
        messagebox.showinfo(
            'Export complete',
            'Exported using the original filenames:\n' + '\n'.join(str(path) for path in created))

    def _refresh_all_document_entry_lists(self):
        # Keep each open config document's selected-entry state current; the
        # visible shared lists are refreshed by the Editor's normal list update.
        for doc in list(getattr(self, 'config_documents', {}).values()):
            if doc.get('entry_list_widgets'):
                self._refresh_document_entry_lists(doc)

    def _on_config_tab_changed(self, event=None):
        self._on_config_group_changed(getattr(self, 'active_config_kind', 'system'))



    _import_config_dialog_original = import_config_dialog

    def import_config_dialog(self, texture_key_value):
        self._import_config_dialog_original(texture_key_value)
        view = self.texture_views.get(texture_key_value)
        path = view.get('config_path') if view else None
        if not path:
            return
        for counterpart in self._paired_config_paths([path])[1:]:
            self.open_config_document(counterpart)

    def config_document_by_tab_index(self, index):
        kind = getattr(self, 'active_config_kind', 'system')
        notebook = self._config_group(kind)['notebook']
        try:
            frame = notebook.nametowidget(notebook.tabs()[index])
        except (IndexError, tk.TclError):
            return None
        return next((doc for doc in self.config_documents.values()
                     if doc['frame'] == frame), None)


if __name__ == '__main__':
    root = tk.Tk()
    app = IconStudio(root)
    root.mainloop()
)
        assignment_re = re.compile(
            r'^(\\s*)(inv_grid_x|inv_grid_y|inv_grid_width|inv_grid_height)'
            r'(\\s*=\\s*)([^;#]*?)(\\s*(?:[;#].*)?)    def create_entry(self):
        dialog = tk.Toplevel(self.root)
        dialog.title('Create new entry')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        content = ttk.Frame(dialog, padding=12)
        content.pack(fill='both', expand=True)
        ttk.Label(content, text='New entry name:').pack(anchor='w')
        new_name = tk.StringVar()
        name_entry = ttk.Entry(content, textvariable=new_name, width=36)
        name_entry.pack(fill='x', pady=(5, 12))
        buttons = ttk.Frame(content)
        buttons.pack(anchor='center')

        def create():
            name = new_name.get().strip()
            if not name:
                messagebox.showwarning('Entry name required', 'Enter a name for the new entry.', parent=dialog)
                return
            if any(char in name for char in '[]\r\n') or name.startswith(('@', '!')):
                messagebox.showwarning('Invalid entry name', 'Enter the section name without brackets or @/! prefix.', parent=dialog)
                return
            if name in self.entries:
                messagebox.showwarning('Entry already exists', f'An entry named [{name}] already exists.', parent=dialog)
                return
            new_entry = self._entry_from_current_selection()
            if new_entry is None:
                return
            before_state = self._entry_state_snapshot(self.active_view)
            self.entries[name] = new_entry
            self.selected_name = name
            self._entries_modified = True
            self._record_entry_change(self.active_view, before_state, 'create entry')
            self.section.set(name)
            self.entry_x.set(new_entry['x'])
            self.entry_y.set(new_entry['y'])
            self.entry_w.set(new_entry['w'])
            self.entry_h.set(new_entry['h'])
            self._refresh_entry_list()
            self.update_selection_rect()
            self.show_entries_for_selection()
            self._set_status(f'Created [{name}]')
            dialog.destroy()

        ttk.Button(buttons, text='Cancel', command=dialog.destroy).pack(side='left', padx=6)
        ttk.Button(buttons, text='Create', command=create).pack(side='left', padx=6)
        buttons.pack_configure(anchor='center')
        self._center_dialog(dialog)
        name_entry.focus_set()
        dialog.bind('<Return>', lambda _event: create())
        dialog.bind('<Escape>', lambda _event: dialog.destroy())

    def remove_entry(self):
        name = self.selected_name
        if not name or name not in self.entries:
            return
        before_state = self._entry_state_snapshot(self.active_view)
        del self.entries[name]
        self._entries_modified = True
        self.entry_sources.pop(name, None)
        self.selected_name = None
        self.section.set('')
        self.entry_x.set(0)
        self.entry_y.set(0)
        self.entry_w.set(1)
        self.entry_h.set(1)
        self._refresh_entry_list()
        self.update_selection_rect()
        self.show_entries_for_selection()
        self._record_entry_change(self.active_view, before_state, 'remove entry')
        self._set_status(f'Removed [{name}]')

    def _entry_rectangles_overlap(self, first, second):
        try:
            ax, ay = int(first.get('x', 0)), int(first.get('y', 0))
            aw, ah = max(1, int(first.get('w', 1))), max(1, int(first.get('h', 1)))
            bx, by = int(second.get('x', 0)), int(second.get('y', 0))
            bw, bh = max(1, int(second.get('w', 1))), max(1, int(second.get('h', 1)))
        except (TypeError, ValueError):
            return False
        return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by

    def _refresh_shared_tile_list(self, selected_name=None):
        if not hasattr(self, 'shared_tile_list'):
            return
        self.shared_tile_matches = []
        self.shared_tile_list.delete(0, 'end')
        selected = self.entries.get(selected_name) if selected_name else None
        if not selected:
            return
        for name, entry in sorted(self.entries.items()):
            if name == selected_name or not self._entry_rectangles_overlap(selected, entry):
                continue
            self.shared_tile_matches.append(name)
            x, y = int(entry.get('x', 0)), int(entry.get('y', 0))
            w, h = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
            self.shared_tile_list.insert('end', f'[{name}]  ({x},{y}) {w}×{h}')

    def _build_document_entry_lists(self, doc, parent):
        """Create the three entry browsers beside a Data-tab config editor."""
        definitions = (
            ('Configured entries', 'configured'),
            ('Entries sharing tiles with this entry', 'shared'),
            ('Entries using selected tiles', 'tiles'),
        )
        doc['entry_list_widgets'] = {}
        doc['entry_list_names'] = {}
        for column in range(len(definitions)):
            parent.columnconfigure(column, weight=1, uniform='entry_lists')
        parent.rowconfigure(0, weight=1)
        for column, (title, kind) in enumerate(definitions):
            group = ttk.LabelFrame(parent, text=title, padding=4)
            group.grid(row=0, column=column, sticky='nsew',
                       padx=(0 if column == 0 else 4, 0 if column == len(definitions) - 1 else 4))
            holder = ttk.Frame(group)
            holder.pack(fill='both', expand=True)
            list_options = {'height': 10, 'activestyle': 'dotbox', 'exportselection': False}
            if kind == 'configured':
                list_options.update(selectbackground='#ffdf4d', selectforeground='#202020')
            listing = tk.Listbox(holder, **list_options)
            scrollbar = ttk.Scrollbar(holder, orient='vertical', command=listing.yview)
            listing.configure(yscrollcommand=scrollbar.set)
            listing.pack(side='left', fill='both', expand=True)
            scrollbar.pack(side='right', fill='y')
            listing.bind('<<ListboxSelect>>',
                         lambda _event, d=doc, k=kind: self.on_data_entry_list_select(d, k))
            doc['entry_list_widgets'][kind] = listing
            doc['entry_list_names'][kind] = []

    def _document_entry_data(self, doc):
        content = doc['editor'].get('1.0', 'end-1c')
        parsed = self.parse_config_text(content)
        line_map = {}
        for line_no, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(('@[', '![')) and stripped.endswith(']'):
                name = stripped[2:-1].strip()
                if name:
                    line_map[name] = line_no
        doc['entry_line_map'] = line_map
        return parsed

    def _refresh_document_entry_lists(self, doc):
        if not doc or 'entry_list_widgets' not in doc:
            return
        try:
            entries = self._document_entry_data(doc)
            active_path = self.active_view.get('config_path') if self.active_view else None
            same_workspace = bool(active_path and active_path.resolve() == doc['path'].resolve())
            selected_name = doc.get('selected_entry_name')
            if selected_name not in entries:
                selected_name = self.selected_name if same_workspace and self.selected_name in entries else None
                doc['selected_entry_name'] = selected_name

            if same_workspace:
                area = {'x': self.x.get(), 'y': self.y.get(),
                        'w': max(1, self.w.get()), 'h': max(1, self.h.get())}
            elif selected_name and selected_name in entries:
                area = entries[selected_name]
            else:
                area = None

            shared_names = [
                name for name, entry in sorted(entries.items())
                if selected_name and name != selected_name
                and self._entry_rectangles_overlap(entries[selected_name], entry)
            ]
            tile_names = [
                name for name, entry in sorted(entries.items())
                if area and self._entry_rectangles_overlap(area, entry)
            ]
            values = {'configured': sorted(entries), 'shared': shared_names, 'tiles': tile_names}
            self._syncing_entry_lists = True
            try:
                for kind, names in values.items():
                    listing = doc['entry_list_widgets'][kind]
                    # Preserve the visible position when refreshing this list.
                    old_top = None
                    old_top_index = 0
                    old_names = doc['entry_list_names'].get(kind, [])
                    if listing.size():
                        try:
                            old_top_index = listing.nearest(0)
                            if old_top_index < len(old_names):
                                old_top = old_names[old_top_index]
                        except tk.TclError:
                            pass
                    listing.delete(0, 'end')
                    doc['entry_list_names'][kind] = names
                    for name in names:
                        entry = entries[name]
                        x, y = int(entry.get('x', 0)), int(entry.get('y', 0))
                        w, h = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
                        label = name if kind == 'configured' else f'[{name}]  ({x},{y}) {w}×{h}'
                        listing.insert('end', label)
                    if old_top in names:
                        listing.yview(names.index(old_top))
                    elif names:
                        listing.yview(max(0, min(len(names) - 1, old_top_index)))
                    if selected_name in names:
                        listing.selection_set(names.index(selected_name))
            finally:
                self._syncing_entry_lists = False
        except (tk.TclError, ValueError, TypeError):
            return

    def _refresh_all_document_entry_lists(self):
        for doc in list(getattr(self, 'config_documents', {}).values()):
            self._refresh_document_entry_lists(doc)

    def _refresh_active_document_entry_lists(self):
        if not self.active_view:
            return
        path = self.active_view.get('config_path')
        if not path:
            return
        doc = self.config_documents.get(str(path.resolve()).casefold())
        if doc:
            self._refresh_document_entry_lists(doc)

    def _schedule_document_entry_refresh(self, doc):
        if not doc or 'entry_list_widgets' not in doc:
            return
        pending = doc.get('entry_refresh_after')
        if pending is not None:
            try:
                doc['editor'].after_cancel(pending)
            except tk.TclError:
                pass
        try:
            doc['entry_refresh_after'] = doc['editor'].after(
                120, lambda d=doc: (
                    d.update(entry_refresh_after=None),
                    self._refresh_document_entry_lists(d)
                ))
        except tk.TclError:
            doc['entry_refresh_after'] = None

    def _focus_config_entry(self, doc, name):
        if not self.track_entry.get() or not doc:
            return
        self._document_entry_data(doc)
        line_no = doc.get('entry_line_map', {}).get(name)
        if not line_no:
            return
        self.main_tabs.select(self.data_page)
        self.config_tabs.select(doc['frame'])
        editor = doc['editor']
        editor.see(f'{line_no}.0')
        editor.mark_set('insert', f'{line_no}.0')
        editor.focus_set()

    def _track_editor_entry(self, name):
        if not self.track_entry.get() or not name:
            return
        sources = sorted(self.entry_sources.get(name, set()))
        preferred = self.current_editor_config_path
        if preferred:
            preferred_key = str(Path(preferred).resolve()).casefold()
            sources.sort(key=lambda item: str(Path(item).resolve()).casefold() != preferred_key)
        for source in sources:
            path = Path(source).resolve()
            key = str(path).casefold()
            doc = self.config_documents.get(key)
            if doc is None and path.is_file():
                self.open_config_document(path)
                doc = self.config_documents.get(key)
            if doc:
                self._focus_config_entry(doc, name)
                return

    def _sync_data_document_selection(self, name):
        if not name or not self.active_view:
            return
        path = self.active_view.get('config_path')
        if not path:
            return
        doc = self.config_documents.get(str(path.resolve()).casefold())
        if doc:
            doc['selected_entry_name'] = name
            self._refresh_document_entry_lists(doc)

    def _select_editor_entry_from_document(self, name, entry, doc):
        matching = next(
            ((key, view) for key, view in self.texture_views.items()
             if view.get('config_path') and view['config_path'].resolve() == doc['path'].resolve()),
            None)
        if not matching:
            return
        key, view = matching
        if self.active_texture_path != key:
            self.texture_tabs.select(view['frame'])
            self.on_texture_tab_changed()
        if name not in self.entries:
            return
        self.selected_name = name
        self.section.set(name)
        self.texture.set(self._texture_with_extension(entry.get('texture', '')))
        self.current_editor_config_path = doc['path']
        self.active_view['current_editor_config_path'] = doc['path']
        self.config_file.set(doc['path'].name)
        self.entry_x.set(entry.get('x', 0))
        self.entry_y.set(entry.get('y', 0))
        self.entry_w.set(entry.get('w', 1))
        self.entry_h.set(entry.get('h', 1))
        names = sorted(self.entries)
        self.entry_list.selection_clear(0, 'end')
        self.entry_list.selection_set(names.index(name))
        self.entry_list.activate(names.index(name))
        if name in self.tile_matches:
            match_index = self.tile_matches.index(name)
            self.tile_match_list.selection_clear(0, 'end')
            self.tile_match_list.selection_set(match_index)
        self._refresh_shared_tile_list(name)
        self.update_selection_rect()

    def on_data_entry_list_select(self, doc, kind):
        if self._syncing_entry_lists:
            return
        listing = doc.get('entry_list_widgets', {}).get(kind)
        selection = listing.curselection() if listing else ()
        if not selection:
            return
        names = doc.get('entry_list_names', {}).get(kind, [])
        if selection[0] >= len(names):
            return
        name = names[selection[0]]
        entries = self._document_entry_data(doc)
        entry = entries.get(name)
        if not entry:
            return
        doc['selected_entry_name'] = name
        self._refresh_document_entry_lists(doc)
        self._select_editor_entry_from_document(name, entry, doc)
        if self.track_entry.get():
            self._focus_config_entry(doc, name)

    def _refresh_entry_list(self):
        # Preserve the first visible entry when the list is rebuilt.
        old_top = None
        old_top_index = 0
        if self.entry_list.size():
            try:
                old_top_index = self.entry_list.nearest(0)
                old_top = self.entry_list.get(old_top_index)
            except tk.TclError:
                pass

        self.entry_list.delete(0, 'end')
        names = sorted(self.entries)
        for name in names:
            self.entry_list.insert('end', name)
        if old_top in names:
            self.entry_list.yview(names.index(old_top))
        elif names:
            self.entry_list.yview(max(0, min(self.entry_list.size() - 1, old_top_index)))
        if self.selected_name in self.entries:
            index = names.index(self.selected_name)
            self.entry_list.selection_set(index)
        self._refresh_shared_tile_list(self.selected_name)
        self._refresh_all_document_entry_lists()

    def on_entry_select(self, event=None):
        selection = self.entry_list.curselection()
        if not selection:
            return
        name = self.entry_list.get(selection[0])
        entry = self.entries[name]
        self.selected_name = name
        self.section.set(name)
        self.texture.set(self._texture_with_extension(entry.get('texture', '')))
        sources = self.entry_sources.get(name, set())
        source_path = next(iter(sorted(sources)), None)
        if source_path:
            self.current_editor_config_path = Path(source_path)
            self.active_view['current_editor_config_path'] = self.current_editor_config_path
            self.config_file.set(Path(source_path).name)
        elif self.current_editor_config_path:
            self.active_view['current_editor_config_path'] = self.current_editor_config_path
            self.config_file.set(self.current_editor_config_path.name)
        else:
            self.config_file.set('')
        self.entry_x.set(entry['x'])
        self.entry_y.set(entry['y'])
        self.entry_w.set(entry.get('w', 1))
        self.entry_h.set(entry.get('h', 1))
        self._refresh_shared_tile_list(name)
        self._sync_data_document_selection(name)
        self.update_selection_rect()

    def on_shared_tile_entry_select(self, event=None):
        if self._syncing_entry_lists:
            return
        selection = self.shared_tile_list.curselection()
        if not selection:
            return
        name = self.shared_tile_matches[selection[0]]
        names = sorted(self.entries)
        if name in names:
            self.entry_list.selection_clear(0, 'end')
            self.entry_list.selection_set(names.index(name))
            self.on_entry_select()

    def _show_diagnostic_results(self, title, issues, line_navigator=None):
        """Render diagnostic results in the persistent Editor workspace list."""
        if not hasattr(self, 'diagnostic_list'):
            return
        self.diagnostic_list.delete(0, 'end')
        self._diagnostic_issues = list(issues)
        self._diagnostic_line_navigator = line_navigator
        if issues:
            for issue in issues:
                self.diagnostic_list.insert('end', issue.get('message', str(issue)))
        else:
            self.diagnostic_list.insert('end', 'No errors found.')
        if line_navigator:
            self.main_tabs.select(self.editor_page)
        self.diagnostic_list.selection_clear(0, 'end')
        self.diagnostic_list.yview_moveto(0)

    def _navigate_diagnostic_issue(self, event=None):
        selection = self.diagnostic_list.curselection()
        if not selection or not self._diagnostic_line_navigator:
            return
        issue = self._diagnostic_issues[selection[0]]
        line_no = issue.get('line')
        if line_no:
            self._diagnostic_line_navigator(line_no)

    def check_config_document(self, doc):
        editor = doc['editor']
        lines = editor.get('1.0', 'end-1c').splitlines()
        issues = []
        current_section = None
        section_lines = {}
        section_keys = {}
        section_entries = {}
        required = {'icons_texture', 'inv_grid_x', 'inv_grid_y'}
        numeric = {'inv_grid_x', 'inv_grid_y', 'inv_grid_width', 'inv_grid_height'}
        known_properties = required | {'inv_grid_width', 'inv_grid_height'}
        texture_root = Path(self.texture_dir.get()) if self.texture_dir.get().strip() else None

        # Clear all diagnostics from the previous check before applying fresh results.
        editor.tag_configure('error_line', foreground='#D00000',
                             font=('Consolas', 10, 'bold'))
        editor.tag_remove('error_line', '1.0', 'end')
        editor.tag_remove('empty_tile', '1.0', 'end')

        for line_no, line in enumerate(lines, 1):
            stripped = line.strip()
            if not stripped or stripped.startswith((';', '#')):
                continue

            if stripped.startswith(('!', '@')):
                header = stripped[1:]
                if not (header.startswith('[') and header.endswith(']') and
                        header.count('[') == 1 and header.count(']') == 1):
                    issues.append({'line': line_no, 'message': f'Line {line_no}: malformed entry section header; expected ![name] or @[name].',
                                   'kind': 'header'})
                    current_section = None
                    continue
                current_section = header[1:-1].strip()
                if not current_section:
                    issues.append({'line': line_no, 'message': f'Line {line_no}: empty entry name.',
                                   'kind': 'header'})
                    continue
                if current_section in section_lines:
                    issues.append({'line': line_no, 'message': f'Line {line_no}: duplicate section [{current_section}] (first defined on line {section_lines[current_section]}).'})
                else:
                    section_lines[current_section] = line_no
                section_keys.setdefault(current_section, {})
                section_entries.setdefault(current_section, {})
                continue

            if stripped.startswith('[') and stripped.endswith(']') and stripped.count('[') == 1 and stripped.count(']') == 1:
                issues.append({
                    'line': line_no,
                    'message': f'Line {line_no}: section header is missing its ! or @ prefix; expected ![name] or @[name].',
                    'kind': 'header_missing_prefix'
                })
                current_section = None
                continue

            if '=' not in line:
                if current_section:
                    # Catch recognized properties written without an equals sign,
                    # including bare keys and lines such as "inv_grid_y  0".
                    malformed_parts = stripped.split(None, 1)
                    malformed_key = malformed_parts[0].casefold() if malformed_parts else ''
                    if malformed_key in known_properties:
                        section_keys[current_section].setdefault(malformed_key, line_no)
                        detail = (
                            f'{malformed_key} is missing its "=" assignment operator'
                            if len(malformed_parts) > 1
                            else f'{malformed_key} has no value or "=" assignment operator'
                        )
                        issues.append({
                            'line': line_no,
                            'message': f'Line {line_no}: {detail}; expected {malformed_key} = value.',
                            'kind': 'malformed_assignment'
                        })
                    else:
                        issues.append({'line': line_no, 'message': f'Line {line_no}: expected a key = value assignment.'})
                continue
            if not current_section:
                continue

            key, value = line.split('=', 1)
            key = key.strip().casefold()
            value = value.split(';', 1)[0].strip()
            if key not in known_properties:
                suggestions = difflib.get_close_matches(
                    key, sorted(known_properties), n=len(known_properties), cutoff=0.55
                )
                if suggestions:
                    choices = ', '.join(f'"{item}"' for item in suggestions)
                    issues.append({
                        'line': line_no,
                        'message': f'Line {line_no}: unknown property "{key}" in [{current_section}]; possible matches: {choices}.',
                        'kind': 'property_typo'
                    })
                continue

            first_line = section_keys[current_section].get(key)
            if first_line is not None:
                issues.append({
                    'line': line_no,
                    'message': f'Line {line_no}: duplicate {key} property in [{current_section}] (first assigned on line {first_line}).'
                })
            else:
                section_keys[current_section][key] = line_no
            section_entries[current_section][key] = value

            if not value:
                issues.append({'line': line_no, 'message': f'Line {line_no}: {key} has an empty value.'})
                continue

            if key in numeric:
                try:
                    number = int(value)
                    if key in ('inv_grid_width', 'inv_grid_height') and number <= 0:
                        raise ValueError
                    if key in ('inv_grid_x', 'inv_grid_y') and number < 0:
                        raise ValueError
                except ValueError:
                    rule = 'positive' if key in ('inv_grid_width', 'inv_grid_height') else 'non-negative'
                    issues.append({'line': line_no, 'message': f'Line {line_no}: {key} must be a {rule} integer.'})
            elif key == 'icons_texture':
                normalized = value.replace('/', chr(92))
                if not normalized.casefold().startswith('ui' + chr(92)):
                    issues.append({'line': line_no, 'message': f'Line {line_no}: icons_texture should start with ui{chr(92)} (currently {value}).'})
                if texture_root and texture_root.is_dir():
                    # LTX stores extensionless game paths such as
                    # ui\\gamma_rich_base_000, which resolve to
                    # gamedata/textures/ui/gamma_rich_base_000.dds.
                    # The configured root may be gamedata/textures OR its
                    # ui subdirectory, so try both layouts without duplicating ui.
                    relative_text = value.replace('/', chr(92)).lstrip(chr(92))
                    relative = Path(relative_text.replace(chr(92), '/'))
                    path_variants = [relative]
                    parts = relative.parts
                    if parts and parts[0].casefold() == 'ui':
                        path_variants.append(Path(*parts[1:]))
                    else:
                        path_variants.append(Path('ui') / relative)
                    candidates = []
                    for variant in path_variants:
                        candidate = texture_root / variant
                        if candidate.suffix:
                            candidates.append(candidate)
                        else:
                            candidates.extend(candidate.with_suffix(ext)
                                              for ext in sorted(TEXTURE_EXTENSIONS))
                    # Also support a configured root that already points at ui.
                    if texture_root.name.casefold() == 'ui' and parts and parts[0].casefold() == 'ui':
                        candidate = texture_root / Path(*parts[1:])
                        if candidate.suffix:
                            candidates.append(candidate)
                        else:
                            candidates.extend(candidate.with_suffix(ext)
                                              for ext in sorted(TEXTURE_EXTENSIONS))
                    if not any(item.is_file() for item in candidates):
                        issues.append({'line': line_no, 'message': f'Line {line_no}: texture {value} was not found. Checked extensionless texture paths under {texture_root} (including .dds and other supported formats).'})

        for name, first_line in section_lines.items():
            keys = section_keys.get(name, {})
            for key in sorted(required - keys.keys()):
                issues.append({'line': first_line, 'message': f'Line {first_line}: [{name}] is missing required {key}.'})

        # Compare tile footprints across entries. Reusing an identical
        # multi-tile footprint is valid; a partial overlap usually means one
        # entry is referencing only part of a composite icon.
        footprints = []
        for name, values in section_entries.items():
            try:
                if not all(k in values for k in ('inv_grid_x', 'inv_grid_y')):
                    continue
                x = int(values['inv_grid_x'])
                y = int(values['inv_grid_y'])
                w = int(values.get('inv_grid_width', 1) or 1)
                h = int(values.get('inv_grid_height', 1) or 1)
                if x < 0 or y < 0 or w <= 0 or h <= 0:
                    continue
                footprints.append((name, x, y, w, h))
            except (TypeError, ValueError):
                continue

        reported_partial_pairs = set()
        for index, first in enumerate(footprints):
            first_name, ax, ay, aw, ah = first
            for second in footprints[index + 1:]:
                second_name, bx, by, bw, bh = second
                if (ax, ay, aw, ah) == (bx, by, bw, bh):
                    continue
                overlaps = (ax < bx + bw and bx < ax + aw and
                            ay < by + bh and by < ay + ah)
                if not overlaps:
                    continue
                pair = tuple(sorted((first_name, second_name)))
                if pair in reported_partial_pairs:
                    continue
                reported_partial_pairs.add(pair)
                first_line = section_lines.get(first_name)
                second_line = section_lines.get(second_name)
                issues.append({
                    'line': first_line,
                    'message': (
                        f'Line {first_line}: [{first_name}] shares only part of its '
                        f'tile area with [{second_name}]. Their tile footprints overlap '
                        'but are not identical; verify that both entries should use '
                        'the same complete multi-tile icon.'
                    ),
                    'kind': 'partial_tile_overlap'
                })
                issues.append({
                    'line': second_line,
                    'message': (
                        f'Line {second_line}: [{second_name}] shares only part of its '
                        f'tile area with [{first_name}]. Their tile footprints overlap '
                        'but are not identical; verify that both entries should use '
                        'the same complete multi-tile icon.'
                    ),
                    'kind': 'partial_tile_overlap'
                })

        # If this config is assigned to one or more Editor atlases, run the
        # same alpha/pixel-region test used by the Editor's Check entries tool.
        assigned_views = [
            (view_key, view) for view_key, view in self.texture_views.items()
            if view.get('config_path') and view['config_path'].resolve() == doc['path'].resolve()
        ]
        for _view_key, view in assigned_views:
            tile_size = max(1, int(view.get('settings', {}).get('tile_size', self.tile.get())))
            for name, entry in section_entries.items():
                try:
                    if not all(k in entry for k in ('inv_grid_x', 'inv_grid_y')):
                        continue
                    pixel_entry = {
                        'x': int(entry['inv_grid_x']), 'y': int(entry['inv_grid_y']),
                        'w': int(entry.get('inv_grid_width', 1) or 1),
                        'h': int(entry.get('inv_grid_height', 1) or 1),
                    }
                    if self._entry_region_is_transparent(view, pixel_entry, tile_size):
                        line_no = section_lines.get(name)
                        if line_no:
                            editor.tag_add('empty_tile', f'{line_no}.0', f'{line_no}.end')
                        issues.append({
                            'line': section_lines.get(name),
                            'message': f'Line {section_lines.get(name)}: [{name}] — assigned atlas region contains no visible pixels in {view["path"].name}.',
                            'kind': 'empty_tile'
                        })
                except (KeyError, TypeError, ValueError, OSError):
                    continue

        issues.sort(key=lambda item: (item.get('line') or 0, item['message']))

        # Highlight every line implicated by the current check. The tag is
        # cleared at the start of the next check, so corrected lines return
        # to their ordinary syntax-highlighted appearance.
        error_lines = sorted({
            item.get('line') for item in issues
            if isinstance(item.get('line'), int) and 1 <= item['line'] <= len(lines)
        })
        for line_no in error_lines:
            editor.tag_add('error_line', f'{line_no}.0', f'{line_no}.end')
        editor.tag_raise('error_line')

        def navigate(line_no):
            self.main_tabs.select(self.data_page)
            editor.mark_set('insert', f'{line_no}.0')
            editor.see(f'{line_no}.0')
            editor.focus_set()

        self._show_diagnostic_results(
            f'Config check — {doc["path"].name}', issues, navigate
        )


    def check_editor_entries(self):
        view = self.active_view
        if not view:
            messagebox.showinfo('No texture open', 'Open a texture in the Editor before checking entries.')
            return

        tile_size = max(1, int(view.get('settings', {}).get('tile_size', self.tile.get())))
        issues = []

        # Imported config entries are stored in the shared entry registry
        # (self.entries / self.entry_sources). The per-view "entries" snapshot
        # is used for workspace history and may not contain a newly assigned
        # config yet. Check the entries actually sourced from this texture's
        # assigned config instead of silently checking an empty/stale snapshot.
        config_path = view.get('config_path')
        config_key = str(config_path.resolve()) if config_path else None
        if config_key:
            assigned_entries = {
                name: entry for name, entry in self.entries.items()
                if config_key in {
                    str(Path(source).resolve())
                    for source in self.entry_sources.get(name, set())
                }
            }
        else:
            assigned_entries = view.get('entries', {})

        for name, entry in sorted(assigned_entries.items()):
            try:
                empty = self._entry_region_is_transparent(view, entry, tile_size)
            except (KeyError, TypeError, ValueError, OSError):
                empty = True
            if empty:
                message = '[%s] — assigned area contains no visible pixels (X=%s, Y=%s, W=%s, H=%s).' % (
                    name, entry.get('x', 0), entry.get('y', 0),
                    entry.get('w', 1), entry.get('h', 1))
                issues.append({'message': message})

        self._show_diagnostic_results(
            f'Editor check — {view["path"].name}', issues)
        self._set_status(f'Entry check complete — {len(issues)} empty assignment(s) found')

    def parse_config_text(self, text):
        parsed = {}
        current = None
        data = {}
        def commit():
            if current and data:
                item = dict(data)
                item.setdefault('w', 1)
                item.setdefault('h', 1)
                parsed[current] = item
        for line in text.splitlines():
            match = re.match(r'^\s*[@!]\[([^\]]+)\]\s*$', line)
            if match:
                commit()
                current = match.group(1).strip()
                data = {}
                continue
            if current and '=' in line and not line.lstrip().startswith((';', '#')):
                key, value = line.split('=', 1)
                key = key.strip().lower()
                value = value.split(';', 1)[0].strip()
                if key == 'icons_texture':
                    data['texture'] = value
                elif key == 'inv_grid_x':
                    try: data['x'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_y':
                    try: data['y'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_width':
                    try: data['w'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_height':
                    try: data['h'] = int(value)
                    except ValueError: pass
        commit()
        return parsed

    def import_config_dialog(self, texture_key_value):
        view = self.texture_views.get(texture_key_value)
        if not view:
            return
        self.texture_tabs.select(view['frame'])
        self.on_texture_tab_changed()
        current = view.get('config_path')
        title = ('Reassign config for ' if current else 'Assign config to ') + view['path'].name
        path = filedialog.askopenfilename(title=title,
            initialdir=self.config_dir.get() or None,
            filetypes=[('Config files', '*.ltx *.ini *.cfg *.xml *.txt *.script'), ('All files', '*.*')])
        if not path:
            return
        path = Path(path).resolve()
        if current and current.resolve() != path:
            if not messagebox.askyesno('Replace assigned config?',
                    f'{view["path"].name} currently uses {current.name}.\n\nAssign {path.name} instead?'):
                return
        if view.get('entries_modified', False) and not messagebox.askyesno(
                'Replace unsaved entry changes?',
                f'{view["path"].name} has unsaved configured-entry changes.\n\n'
                'Assigning this config will replace those entry changes. Continue?'):
            return
        try:
            content = path.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError) as exc:
            messagebox.showerror('Import failed', f'{path}\n{exc}')
            return
        self.open_config_document(path, content=content)
        doc = self.config_documents.get(str(path).casefold())
        if doc:
            self._assign_config_to_editor_view(
                doc, texture_key_value, destination_page=self.data_page,
                confirm_replacement=False, confirm_entries=False)

    def import_config_paths(self, path, texture_key_value, content=None):
        view = self.texture_views.get(texture_key_value)
        if not view:
            return False
        path = Path(path).resolve()
        if content is None:
            try:
                text = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Import failed', f'{path}\n{exc}')
                return False
        else:
            text = content
        entries_were_dirty = bool(view.get('entries_modified', False))
        entries_before_import = self._entry_state_snapshot(view)
        old_path = view.get('config_path')
        if old_path:
            old_key = str(old_path.resolve())
            for name in list(self.entries):
                sources = self.entry_sources.get(name, set())
                if old_key in sources:
                    sources.discard(old_key)
                    if not sources:
                        self.entry_sources.pop(name, None)
                        self.entries.pop(name, None)
        parsed = self.parse_config_text(text)
        source_key = str(path)
        for name, entry in parsed.items():
            entry['texture'] = self._texture_with_extension(entry.get('texture', ''))
            self.entries[name] = entry
            self.entry_sources.setdefault(name, set()).add(source_key)
        if not entries_were_dirty:
            view['saved_entries_snapshot'] = copy.deepcopy(view.get('entries', {}))
            view['base_entries_modified'] = False
            view['entries_modified'] = False
            applied_history = view.get('history', [])[:view.get('history_index', 0)]
            view['history'] = [item for item in applied_history if item.get('kind') == 'image']
            view['history_index'] = len(view['history'])
        else:
            self._push_history(view, {'kind': 'entries', 'label': 'import config',
                                      'before': entries_before_import,
                                      'after': self._entry_state_snapshot(view)})
        view['config_path'] = path
        view['current_editor_config_path'] = path
        self.editor_config_paths.add(source_key)
        # Persist assignments immediately during normal use, but do not truncate
        # the saved tab list while restoring several workspaces at startup.
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()
        if self.active_texture_path == texture_key_value:
            self.current_editor_config_path = path
            self.config_file.set(path.name)
        self._refresh_entry_list()
        self.show_entries_for_selection()
        self._refresh_all_document_entry_lists()
        self._set_status(f'Imported {len(parsed)} entries from {path.name}')
        return True

    def reload_assigned_config(self, texture_key_value):
        view = self.texture_views.get(texture_key_value)
        if not view or not view.get('config_path'):
            messagebox.showinfo('No config assigned', 'Assign a config to this texture before reloading it.')
            return
        path = view['config_path'].resolve()
        if view.get('entries_modified', False) and not messagebox.askyesno(
                'Replace unsaved entry changes?',
                f'{view["path"].name} has unsaved configured-entry changes.\n\n'
                'Reloading its assigned config will replace those entry changes. Continue?'):
            return
        doc = self.config_documents.get(str(path).casefold())
        if doc:
            if not self.reload_config_tab(doc):
                return
            content = doc['editor'].get('1.0', 'end-1c')
        else:
            try:
                content = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Could not reload config', f'{path}\n{exc}')
                return
            # Restore the matching Data-tab document when its tab was closed.
            self.open_config_document(path, content=content)
        if self.import_config_paths(path, texture_key_value, content=content):
            self._set_status(f'Reloaded config {path.name} for {view["path"].name}')


    def _verify_dds_export(self, texconv, dds_path, source_image, expected_format, mipmaps_enabled):
        data = Path(dds_path).read_bytes()
        if len(data) < 128 or data[:4] != b'DDS ':
            raise RuntimeError('The encoder did not produce a valid DDS header.')
        if struct.unpack_from('<I', data, 4)[0] != 124:
            raise RuntimeError('The DDS header size is invalid.')

        fourcc = data[84:88]
        dxgi_format = None
        if fourcc == b'DX10':
            if len(data) < 148:
                raise RuntimeError('The DDS DX10 header is incomplete.')
            dxgi_format = struct.unpack_from('<I', data, 128)[0]
        elif fourcc == b'DXT5' and expected_format == 'BC3_UNORM':
            dxgi_format = 77
        elif not any(fourcc) and expected_format == 'B8G8R8A8_UNORM':
            # Legacy uncompressed BGRA8 DDS files have no FourCC. Validate
            # their RGB bit depth and channel masks instead.
            pixel_flags = struct.unpack_from('<I', data, 80)[0]
            rgb_bit_count = struct.unpack_from('<I', data, 88)[0]
            masks = struct.unpack_from('<4I', data, 92)
            expected_masks = (0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)
            if (pixel_flags & 0x40) and rgb_bit_count == 32 and masks == expected_masks:
                dxgi_format = 87
            else:
                raise RuntimeError(
                    'The DDS has a zero FourCC marker, but its legacy pixel-format '
                    'fields are not a recognized 32-bit BGRA8 layout.')
        else:
            raise RuntimeError(f'Unexpected DDS pixel format marker: {fourcc!r}')

        expected_codes = {
            'BC3_UNORM': 77, 'BC3_UNORM_SRGB': 78,
            'BC7_UNORM': 98, 'BC7_UNORM_SRGB': 99,
            'R8G8B8A8_UNORM': 28, 'R8G8B8A8_UNORM_SRGB': 29,
            'B8G8R8A8_UNORM': 87,
        }
        if dxgi_format != expected_codes.get(expected_format):
            raise RuntimeError(
                f'DDS format verification failed: expected {expected_format}, '
                f'found DXGI format {dxgi_format}.')

        mip_count = struct.unpack_from('<I', data, 28)[0] or 1
        if not mipmaps_enabled and mip_count != 1:
            raise RuntimeError(f'Expected one mip level, but the DDS contains {mip_count}.')

        with tempfile.TemporaryDirectory(prefix='gamma_icon_dds_verify_') as temp_dir:
            decoded_dir = Path(temp_dir)
            result = subprocess.run(
                [texconv, '-nologo', '-ft', 'png', '-y', '-o', str(decoded_dir), str(dds_path)],
                capture_output=True, text=True, timeout=300, check=False)
            decoded_path = decoded_dir / (Path(dds_path).stem + '.png')
            if result.returncode != 0 or not decoded_path.is_file():
                details = '\n'.join(part for part in
                                       (result.stdout.strip(), result.stderr.strip()) if part)
                raise RuntimeError('DDS decode verification failed: ' +
                                   (details or f'texconv exited with code {result.returncode}'))
            with Image.open(decoded_path) as decoded_file:
                decoded = decoded_file.convert('RGBA')

        original = source_image.convert('RGBA')
        if decoded.size != original.size:
            raise RuntimeError(
                f'DDS dimensions changed during export: {original.width}×{original.height} '
                f'to {decoded.width}×{decoded.height}.')
        stats = ImageStat.Stat(ImageChops.difference(original, decoded))
        means = stats.mean
        max_error = max(high for _low, high in stats.extrema)
        return (f'Header verified: {expected_format}; {mip_count} mip level(s).\n'
                f'Round-trip mean absolute error — RGB: '
                f'{sum(means[:3]) / 3:.3f}/255; alpha: {means[3]:.3f}/255; '
                f'max channel error: {max_error:.0f}/255.')

    def _find_texconv(self):
        # PyInstaller extracts bundled binaries into its private runtime folder.
        # Prefer this copy so packaged builds never prompt for an external texconv.
        if getattr(sys, 'frozen', False):
            bundled = Path(getattr(sys, '_MEIPASS', Path(sys.executable).resolve().parent)) / 'texconv.exe'
            if bundled.is_file():
                return str(bundled)

        configured = str(self.settings.get('texconv_path', '') or '').strip()
        if configured and Path(configured).is_file():
            return configured
        discovered = shutil.which('texconv')
        if discovered:
            return discovered
        selected = filedialog.askopenfilename(
            title='Locate DirectXTex texconv.exe',
            filetypes=[('texconv executable', 'texconv.exe'), ('Executable files', '*.exe'), ('All files', '*.*')])
        if not selected:
            return None
        self.settings['texconv_path'] = selected
        self._save_settings()
        return selected

    def export_dds_dialog(self):
        if not self.active_view or self.image is None:
            messagebox.showinfo('No texture loaded', 'Open a texture in the Editor before exporting DDS.')
            return

        dialog = tk.Toplevel(self.root)
        dialog.title('Export DDS')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        content = ttk.Frame(dialog, padding=14)
        content.pack(fill='both', expand=True)

        ttk.Label(content, text=f'Export current edited texture: {self.image_path.name}',
                  font=('Segoe UI', 10, 'bold')).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 12))

        format_var = tk.StringVar(value='BC7')
        quality_var = tk.StringVar(value='Fine / Maximum')
        color_var = tk.StringVar(value='Linear')
        mipmaps_var = tk.BooleanVar(value=False)

        ttk.Label(content, text='DDS format').grid(row=1, column=0, sticky='w', padx=(0, 16), pady=4)
        format_box = ttk.Combobox(content, textvariable=format_var,
                                  values=('Recommended (Anomaly)', 'BC3', 'BC7', 'RGBA8 (uncompressed)'),
                                  state='readonly', width=24)
        format_box.grid(row=1, column=1, sticky='ew', pady=4)

        ttk.Label(content, text='Quality').grid(row=2, column=0, sticky='w', padx=(0, 16), pady=4)
        quality_box = ttk.Combobox(content, textvariable=quality_var,
                                   values=('Quick', 'Standard', 'Fine / Maximum'),
                                   state='readonly', width=24)
        quality_box.grid(row=2, column=1, sticky='ew', pady=4)

        ttk.Label(content, text='Color space').grid(row=3, column=0, sticky='w', padx=(0, 16), pady=4)
        color_box = ttk.Combobox(content, textvariable=color_var,
                                 values=('Linear', 'sRGB'), state='readonly', width=24)
        color_box.grid(row=3, column=1, sticky='ew', pady=4)

        mipmaps_check = ttk.Checkbutton(content, text='Generate full mipmap chain',
                                        variable=mipmaps_var)
        mipmaps_check.grid(row=4, column=0, columnspan=2, sticky='w', pady=(8, 4))

        explanation = ttk.Label(
            content,
            text=('Recommended (Anomaly) exports 32-bit BGRA8 / ARGB8 (DXGI B8G8R8A8_UNORM), '
                  'the compatibility-oriented format documented for Anomaly inventory atlases. '
                  'It uses linear color and no mipmaps. BC7 Fine / Maximum uses DirectXTex’s '
                  'maximum mode search; it is not the same encoder as Intel Texture Works Fine. '
                  'Linear/sRGB changes color interpretation, not compression quality. '
                  'BC3 has a fixed quality path; RGBA8 is uncompressed. Mipmaps are off by default '
                  'to avoid blending neighboring atlas icons.'),
            wraplength=390, justify='left')
        explanation.grid(row=5, column=0, columnspan=2, sticky='w', pady=(6, 12))

        def update_quality_state(_event=None):
            recommended = format_var.get() == 'Recommended (Anomaly)'
            if format_var.get() in ('BC3', 'RGBA8 (uncompressed)', 'Recommended (Anomaly)'):
                quality_var.set('Standard')
                quality_box.configure(state='disabled')
            else:
                quality_box.configure(state='readonly')
                if quality_var.get() == 'Standard':
                    quality_var.set('Fine / Maximum')
            color_box.configure(state='disabled' if recommended else 'readonly')
            mipmaps_check.configure(state='disabled' if recommended else 'normal')
            if recommended:
                color_var.set('Linear')
                mipmaps_var.set(False)

        format_box.bind('<<ComboboxSelected>>', update_quality_state)
        update_quality_state()

        def export():
            output = filedialog.asksaveasfilename(
                parent=dialog, title='Save DDS texture',
                initialdir=str(self.image_path.parent),
                initialfile=f'{self.image_path.stem}.dds',
                defaultextension='.dds',
                filetypes=[('DDS texture', '*.dds')])
            if not output:
                return
            texconv = self._find_texconv()
            if not texconv:
                return

            selected_format = format_var.get()
            recommended = selected_format == 'Recommended (Anomaly)'
            color_suffix = '_SRGB' if color_var.get() == 'sRGB' and not recommended else ''
            if recommended:
                dxgi_format = 'B8G8R8A8_UNORM'
            else:
                format_base = 'R8G8B8A8' if selected_format == 'RGBA8 (uncompressed)' else selected_format
                dxgi_format = f'{format_base}_UNORM{color_suffix}'
            args = [texconv, '-nologo', '-f', dxgi_format,
                    '-m', '1' if recommended or not mipmaps_var.get() else '0', '-y']
            if color_var.get() == 'sRGB' and not recommended:
                args.append('-srgb')
            if selected_format == 'BC7':
                quality_flag = {'Quick': 'q', 'Standard': None,
                                 'Fine / Maximum': 'x'}.get(quality_var.get())
                if quality_flag:
                    args.extend(['-bc', quality_flag])

            progress = tk.Toplevel(dialog)
            progress.title('Exporting DDS')
            progress.transient(dialog)
            progress.resizable(False, False)
            is_uncompressed = selected_format in ('Recommended (Anomaly)', 'RGBA8 (uncompressed)')
            progress_message = 'Writing uncompressed DDS...' if is_uncompressed else 'Compressing texture...'
            ttk.Label(progress, text=progress_message, padding=(22, 14)).pack()
            progress.update_idletasks()
            px = self.root.winfo_rootx() + (self.root.winfo_width() - progress.winfo_reqwidth()) // 2
            py = self.root.winfo_rooty() + (self.root.winfo_height() - progress.winfo_reqheight()) // 2
            progress.geometry(f'+{px}+{py}')
            progress.update()

            try:
                with tempfile.TemporaryDirectory(prefix='gamma_icon_dds_') as temp_dir:
                    temp_root = Path(temp_dir)
                    input_path = temp_root / 'icon_atlas.png'
                    output_dir = temp_root / 'output'
                    output_dir.mkdir()
                    self.image.convert('RGBA').save(input_path, format='PNG')
                    command = args + ['-o', str(output_dir), str(input_path)]
                    result = subprocess.run(command, capture_output=True, text=True,
                                            timeout=300, check=False)
                    generated = output_dir / 'icon_atlas.dds'
                    if result.returncode != 0 or not generated.is_file():
                        details = '\n'.join(part for part in
                                               (result.stdout.strip(), result.stderr.strip()) if part)
                        raise RuntimeError(details or f'texconv exited with code {result.returncode}')
                    verification = self._verify_dds_export(
                        texconv, generated, self.image.copy(), dxgi_format, mipmaps_var.get())
                    shutil.copy2(generated, output)
            except subprocess.TimeoutExpired:
                messagebox.showerror('DDS export timed out',
                                     'Texture compression exceeded five minutes.', parent=dialog)
                return
            except (OSError, RuntimeError) as exc:
                messagebox.showerror('DDS export failed', str(exc), parent=dialog)
                return
            finally:
                try:
                    progress.destroy()
                except tk.TclError:
                    pass

            dialog.destroy()
            self._set_status(f'Exported {Path(output).name} — {dxgi_format}')
            messagebox.showinfo('DDS export complete',
                                f'Created {output}\nFormat: {dxgi_format}\n'
                                f'Quality: {"Recommended" if recommended else quality_var.get()}\n'
                                f'Color space: {"Linear (fixed)" if recommended else color_var.get()}\n'
                                f'Mipmaps: {"disabled (fixed)" if recommended else ("full chain" if mipmaps_var.get() else "disabled")}\n'
                                f'{verification}')

        buttons = ttk.Frame(content)
        buttons.grid(row=6, column=0, columnspan=2, pady=(4, 0))
        ttk.Button(buttons, text='Cancel', command=dialog.destroy).pack(side='left', padx=5)
        ttk.Button(buttons, text='Export', command=export).pack(side='left', padx=5)
        content.columnconfigure(1, weight=1)
        dialog.bind('<Escape>', lambda _event: dialog.destroy())
        dialog.bind('<Return>', lambda _event: export())
        self._center_dialog(dialog)

    def _texture_export_stem(self, texture_name):
        return Path(str(texture_name).replace('\\', '/')).stem or 'texture'

    def export_configs(self):
        if not self.entries:
            messagebox.showwarning('Nothing to export', 'Add or import at least one entry first.')
            return
        folder = filedialog.askdirectory(title='Choose output folder', initialdir=self.config_dir.get() or None)
        if not folder:
            return
        output = Path(folder)
        groups = {}
        for name, entry in self.entries.items():
            groups.setdefault(self._texture_export_stem(entry['texture']), []).append((name, entry))
        created = []
        try:
            for stem, items in sorted(groups.items()):
                override, system = [], []
                for name, entry in sorted(items):
                    texture_ref = ltx_texture_value(entry['texture'])
                    override.extend([f'@[{name}]', f'icons_texture = {texture_ref}',
                        f'inv_grid_x = {entry["x"]}', f'inv_grid_y = {entry["y"]}',
                        f'inv_grid_width = {entry["w"]}', f'inv_grid_height = {entry["h"]}', ''])
                    system.extend([f'![{name}]', f'icons_texture = {texture_ref}',
                        f'inv_grid_x = {entry["x"]}', f'inv_grid_y = {entry["y"]}', ''])
                p1 = output / f'mod_icon_override__{stem}.ltx'
                p2 = output / f'mod_system__{stem}.ltx'
                p1.write_text('\n'.join(override), encoding='utf-8')
                p2.write_text('\n'.join(system), encoding='utf-8')
                created.extend([p1, p2])
        except OSError as exc:
            messagebox.showerror('Export failed', str(exc))
            return
        self._entries_modified = False
        if self.active_view:
            self.active_view['base_entries_modified'] = False
            self.active_view['saved_entries_snapshot'] = copy.deepcopy(self.active_view.get('entries', {}))
            self._refresh_history_dirty_state(self.active_view)
        self._save_settings()
        self._set_status(f'Exported {len(self.entries)} entries into {len(created)} config files')
        messagebox.showinfo('Export complete', 'Created:\n' + '\n'.join(str(path) for path in created))

    def open_selected_config(self, event=None):
        selection = list(self.config_file_list.curselection())
        if event is not None and getattr(event, 'type', None) == tk.EventType.ButtonPress:
            clicked = self.config_file_list.nearest(event.y)
            if clicked not in selection:
                self.config_file_list.selection_clear(0, 'end')
                self.config_file_list.selection_set(clicked)
                selection = [clicked]
        if not selection:
            return 'break'
        paths = [Path(self.config_dir.get()) / self.config_file_list.get(index) for index in selection]
        self._start_file_batch('config', paths)
        return 'break'

    def open_config_document(self, path, content=None):
        path = Path(path).resolve()
        key = str(path).casefold()
        if key in self.config_documents:
            self.config_tabs.select(self.config_documents[key]['frame'])
            return
        if content is None:
            try:
                content = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Could not open config', f'{path}\n{exc}')
                return

        frame = ttk.Frame(self.config_tabs)
        search_bar = ttk.Frame(frame)
        search_bar.pack(fill='x', padx=6, pady=(6, 3))
        ttk.Label(search_bar, text='Find:').pack(side='left', padx=(0, 5))
        search_var = tk.StringVar()
        search_entry = ttk.Entry(search_bar, textvariable=search_var, width=34)
        search_entry.pack(side='left', padx=(0, 5))

        body = ttk.Panedwindow(frame, orient='horizontal')
        body.pack(fill='both', expand=True, padx=4, pady=(0, 4))
        text_frame = ttk.Frame(body)
        body.add(text_frame, weight=3)
        entry_lists_panel = ttk.Frame(body, padding=(4, 0, 0, 0))
        body.add(entry_lists_panel, weight=3)
        line_numbers = tk.Text(
            text_frame, width=5, padx=5, pady=6, wrap='none',
            font=('Consolas', 10), takefocus=0, state='disabled',
            background='#eeeeee', foreground='#777777',
            borderwidth=0, highlightthickness=0
        )
        editor = tk.Text(
            text_frame, wrap='none', undo=True, font=('Consolas', 10),
            foreground='#000000', padx=8, pady=6, tabs=('4c',)
        )
        def refresh_line_numbers(_event=None):
            try:
                if not editor.winfo_exists() or not line_numbers.winfo_exists():
                    return
                count = int(editor.index('end-1c').split('.')[0])
                width = max(4, len(str(count)) + 1)
                line_numbers.configure(width=width, state='normal')
                line_numbers.delete('1.0', 'end')
                line_numbers.insert('1.0', '\n'.join(str(number) for number in range(1, count + 1)))
                line_numbers.configure(state='disabled')
                first, _last = editor.yview()
                line_numbers.yview_moveto(first)
            except tk.TclError:
                pass
        def sync_editor_scroll(first, last):
            yscroll.set(first, last)
            try:
                line_numbers.yview_moveto(first)
            except tk.TclError:
                pass
        yscroll = ttk.Scrollbar(text_frame, orient='vertical', command=editor.yview)
        xscroll = ttk.Scrollbar(text_frame, orient='horizontal', command=editor.xview)
        editor.configure(yscrollcommand=sync_editor_scroll, xscrollcommand=xscroll.set)
        line_numbers.grid(row=0, column=0, sticky='ns')
        editor.grid(row=0, column=1, sticky='nsew')
        yscroll.grid(row=0, column=2, sticky='ns')
        xscroll.grid(row=1, column=1, sticky='ew')
        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(1, weight=1)
        editor.insert('1.0', content)
        editor.edit_modified(False)
        refresh_line_numbers()

        syntax_colors = {
            'comment': '#918B6B',
            'section': '#6b6b6b',
            'icons_texture': '#52a5ff',
            'inv_grid_xy': '#00cc58',
            'inv_grid_wh': '#cc618f',
            'search': '#665c00',
            'current_search': '#a65e00',
        }
        for tag, color in syntax_colors.items():
            if tag in ('search', 'current_search'):
                editor.tag_configure(tag, background=color, foreground='#ffffff')
            else:
                editor.tag_configure(tag, foreground=color)
        editor.tag_raise('search')
        editor.tag_raise('current_search')

        doc = {
            'path': path, 'frame': frame, 'editor': editor,
            'search_var': search_var, 'search_entry': search_entry,
            'syntax_colors': syntax_colors, 'highlight_after': None,
            'line_numbers': line_numbers, 'refresh_line_numbers': refresh_line_numbers,
            'search_matches': [], 'search_index': -1,
            'selected_entry_name': None, 'entry_line_map': {},
            'entry_refresh_after': None,
        }
        self.config_documents[key] = doc
        self._build_document_entry_lists(doc, entry_lists_panel)
        self._refresh_document_entry_lists(doc)

        def highlight_syntax(_event=None, d=doc):
            widget = d['editor']
            if d.get('highlight_after') is not None:
                try:
                    widget.after_cancel(d['highlight_after'])
                except tk.TclError:
                    pass

            def apply():
                d['highlight_after'] = None
                try:
                    if not widget.winfo_exists():
                        return
                    for tag in ('comment', 'section', 'icons_texture', 'inv_grid_xy', 'inv_grid_wh'):
                        widget.tag_remove(tag, '1.0', 'end')

                    line_count = int(widget.index('end-1c').split('.')[0])
                    assignment_tags = {
                        'icons_texture': 'icons_texture',
                        'inv_grid_x': 'inv_grid_xy',
                        'inv_grid_y': 'inv_grid_xy',
                        'inv_grid_width': 'inv_grid_wh',
                        'inv_grid_height': 'inv_grid_wh',
                    }
                    for line_no in range(1, line_count + 1):
                        line = widget.get(f'{line_no}.0', f'{line_no}.end')
                        stripped = line.lstrip()
                        if not stripped:
                            continue

                        if stripped.startswith(';'):
                            widget.tag_add('comment', f'{line_no}.0', f'{line_no}.end')
                            continue

                        if stripped.startswith(('!', '@')):
                            widget.tag_add('section', f'{line_no}.0', f'{line_no}.end')
                            continue

                        if '=' not in line:
                            continue
                        key = line.split('=', 1)[0].strip().casefold()
                        tag = assignment_tags.get(key)
                        if tag:
                            widget.tag_add(tag, f'{line_no}.0', f'{line_no}.end')
                except tk.TclError:
                    return

            try:
                d['highlight_after'] = widget.after(90, apply)
            except tk.TclError:
                d['highlight_after'] = None

        def refresh_search(d=doc):
            widget = d['editor']
            try:
                widget.tag_remove('search', '1.0', 'end')
                widget.tag_remove('current_search', '1.0', 'end')
                term = d['search_var'].get()
                d['search_matches'] = []
                d['search_index'] = -1
                if not term:
                    return
                pos = '1.0'
                while True:
                    found = widget.search(term, pos, stopindex='end', nocase=True)
                    if not found:
                        break
                    end = f'{found}+{len(term)}c'
                    d['search_matches'].append((found, end))
                    widget.tag_add('search', found, end)
                    pos = end
            except tk.TclError:
                return

        def move_search(step, d=doc):
            term = d['search_var'].get()
            if not term:
                d['search_entry'].focus_set()
                return
            refresh_search(d)
            matches = d['search_matches']
            if not matches:
                self._set_status(f'No matches for “{term}”')
                return
            index = d['search_index']
            index = ((0 if step > 0 else len(matches) - 1) if index < 0
                     else (index + step) % len(matches))
            d['search_index'] = index
            for tag in ('search', 'current_search'):
                d['editor'].tag_remove(tag, '1.0', 'end')
            for i, (match_start, match_end) in enumerate(matches):
                d['editor'].tag_add(
                    'current_search' if i == index else 'search',
                    match_start, match_end
                )
            match_start, match_end = matches[index]
            d['editor'].see(match_start)
            d['editor'].mark_set('insert', match_end)
            d['editor'].focus_set()
            self._set_status(f'Match {index + 1} of {len(matches)}')

        ttk.Button(search_bar, text='↑', width=3,
                   command=lambda: move_search(-1)).pack(side='left', padx=(0, 3))
        ttk.Button(search_bar, text='↓', width=3,
                   command=lambda: move_search(1)).pack(side='left', padx=(0, 5))
        ttk.Button(search_bar, text='×', width=3,
                   command=lambda: search_var.set('')).pack(side='left')
        ttk.Button(search_bar, text='Check', command=lambda d=doc: self.check_config_document(d)).pack(side='left', padx=(6, 0))
        ttk.Checkbutton(search_bar, text='Track entry', variable=self.track_entry).pack(side='left', padx=(6, 0))
        search_var.trace_add('write', lambda *_args: refresh_search())
        search_entry.bind('<Return>', lambda _event: move_search(1))
        search_entry.bind('<Shift-Return>', lambda _event: move_search(-1))
        search_entry.bind(
            '<Escape>',
            lambda _event: (search_var.set(''), editor.focus_set(), 'break')[-1]
        )
        editor.bind('<KeyRelease>', highlight_syntax, add='+')
        editor.bind('<KeyRelease>', refresh_line_numbers, add='+')
        editor.bind('<KeyRelease>', lambda _event, d=doc: self._schedule_document_entry_refresh(d), add='+')
        editor.bind(
            '<<Paste>>', lambda _event: editor.after_idle(
                lambda: (highlight_syntax(), refresh_line_numbers(), self._schedule_document_entry_refresh(doc))), add='+'
        )
        editor.bind(
            '<<Cut>>', lambda _event: editor.after_idle(
                lambda: (highlight_syntax(), refresh_line_numbers(), self._schedule_document_entry_refresh(doc))), add='+'
        )
        editor.bind(
            '<Control-f>',
            lambda _event: (search_entry.focus_set(), search_entry.select_range(0, 'end'), 'break')[-1]
        )
        editor.bind(
            '<Control-F>',
            lambda _event: (search_entry.focus_set(), search_entry.select_range(0, 'end'), 'break')[-1]
        )
        doc['highlight_syntax'] = highlight_syntax
        highlight_syntax()

        self.config_tabs.add(frame, text='')
        self._create_file_tab_header(
            self.config_tab_bar, self.config_tab_headers, key, path.name, frame,
            lambda d=doc: self.reload_config_tab(d),
            lambda d=doc: self.close_config_tab(d))
        self.config_tabs.select(frame)
        self._sync_file_tab_headers(self.config_tabs, self.config_tab_headers)
        self._update_config_tab_scrollregion()
        self._update_config_tab_actions()
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()

    def save_active_config(self):
        selected = self.config_tabs.select()
        if not selected:
            messagebox.showinfo('No config open', 'Open a config file before saving.')
            return
        doc = next(
            (item for item in self.config_documents.values()
             if str(item['frame']) == selected),
            None,
        )
        if not doc:
            return
        path = doc['path'].resolve()
        assigned = [
            (view_key, view) for view_key, view in self.texture_views.items()
            if view.get('config_path') and view['config_path'].resolve() == path
        ]
        if assigned:
            answer = messagebox.askyesno(
                'Update Editor data?',
                f'This config is assigned to {len(assigned)} Editor tab(s). Save and update those workspaces?'
            )
            if not answer:
                return
        content = doc['editor'].get('1.0', 'end-1c')
        try:
            path.write_text(content, encoding='utf-8')
            doc['editor'].edit_modified(False)
        except OSError as exc:
            messagebox.showerror('Save failed', str(exc))
            return
        if assigned:
            previous_key = self.active_texture_path
            for view_key, view in assigned:
                self.texture_tabs.select(view['frame'])
                self.on_texture_tab_changed()
                self.import_config_paths(path, view_key)
            if previous_key in self.texture_views:
                self.texture_tabs.select(self.texture_views[previous_key]['frame'])
                self.on_texture_tab_changed()
        self._set_status(
            f'Saved {path.name}' +
            (f' and refreshed {len(assigned)} Editor workspace(s)' if assigned else '')
        )
        messagebox.showinfo('Saved', f'Saved {path.name}.')

if __name__ == '__main__':
    root = tk.Tk()
    app = IconStudio(root)
    root.mainloop()
, re.IGNORECASE)
        values = {
            'inv_grid_x': coordinates['x'],
            'inv_grid_y': coordinates['y'],
            'inv_grid_width': coordinates['w'],
            'inv_grid_height': coordinates['h'],
        }
        found_section = False
        changed_lines = []
        index = 0
        while index < len(lines):
            header = header_re.match(lines[index])
            if not header or header.group(2) != name:
                changed_lines.append(lines[index])
                index += 1
                continue

            found_section = True
            marker = header.group(1)
            changed_lines.append(lines[index])
            index += 1
            block = []
            while index < len(lines) and not header_re.match(lines[index]):
                block.append(lines[index])
                index += 1

            # System sections conventionally contain only X/Y. Override sections
            # carry all four coordinates. Preserve any existing width/height in
            # system sections, but do not add fields that were not there.
            required = ['inv_grid_x', 'inv_grid_y']
            if marker == '@':
                required.extend(('inv_grid_width', 'inv_grid_height'))
            else:
                required.extend(
                    key for key in ('inv_grid_width', 'inv_grid_height')
                    if any((m := assignment_re.match(line)) and
                           m.group(2).casefold() == key for line in block)
                )

            present = set()
            for line in block:
                match = assignment_re.match(line)
                if match:
                    key = match.group(2).casefold()
                    if key in values:
                        line = (match.group(1) + match.group(2) + match.group(3) +
                                str(values[key]) + match.group(5))
                        present.add(key)
                changed_lines.append(line)

            missing = [key for key in required if key not in present]
            if missing:
                block_start = len(changed_lines) - len(block)
                coordinate_positions = [
                    position for position, line in enumerate(block)
                    if (match := assignment_re.match(line)) and
                    match.group(2).casefold() in values
                ]
                texture_positions = [
                    position for position, line in enumerate(block)
                    if re.match(r'^\\s*icons_texture\\s*=', line, re.IGNORECASE)
                ]
                if coordinate_positions:
                    insert_at = block_start + max(coordinate_positions) + 1
                elif texture_positions:
                    insert_at = block_start + max(texture_positions) + 1
                else:
                    insert_at = block_start
                additions = [f'{key} = {values[key]}' for key in missing]
                changed_lines[insert_at:insert_at] = additions

        if not found_section:
            return False

        updated_content = '\\n'.join(changed_lines)
        if content.endswith('\\n'):
            updated_content += '\\n'
        if updated_content != content:
            editor.delete('1.0', 'end')
            editor.insert('1.0', updated_content)
            editor.edit_modified(True)
            if doc.get('highlight_syntax'):
                doc['highlight_syntax']()
            if doc.get('refresh_line_numbers'):
                doc['refresh_line_numbers']()
            self._schedule_document_entry_refresh(doc)
        return True

    def match_selected_entry_to_grid(self):
        name = self.selected_name
        if not name or name not in self.entries:
            messagebox.showinfo(
                'No entry selected',
                'Select an existing configured entry before matching its grid coordinates.')
            return

        try:
            matched = {
                'x': max(0, int(self.x.get())),
                'y': max(0, int(self.y.get())),
                'w': max(1, int(self.w.get())),
                'h': max(1, int(self.h.get())),
            }
        except (tk.TclError, TypeError, ValueError):
            messagebox.showwarning(
                'Invalid grid coordinates',
                'Select a valid grid area before matching the entry.')
            return

        current = self.entries[name]
        if all(current.get(key, 1 if key in ('w', 'h') else 0) == value
               for key, value in matched.items()):
            self._set_status(f'[{name}] already matches the selected grid coordinates')
            return

        # Prefer the LTX file assigned to this Editor workspace. If it is not
        # open, fall back to the currently selected open document when it is
        # one of this entry's source files.
        source_paths = {
            str(Path(source).resolve()).casefold()
            for source in self.entry_sources.get(name, set())
        }
        assigned_path = self.active_view.get('config_path') if self.active_view else None
        preferred_key = (str(assigned_path.resolve()).casefold()
                         if assigned_path else None)
        selected_doc = None
        selected_tab = self.config_tabs.select() if hasattr(self, 'config_tabs') else ''
        if selected_tab:
            selected_doc = next(
                (doc for doc in self.config_documents.values()
                 if str(doc['frame']) == selected_tab and
                 str(doc['path'].resolve()).casefold() in source_paths),
                None)
        document = None
        if preferred_key and preferred_key in source_paths:
            document = self.config_documents.get(preferred_key)
        if document is None:
            document = selected_doc
        if document is None:
            document = next(
                (doc for key, doc in self.config_documents.items()
                 if key in source_paths),
                None)

        # If a source document is open, keep its LTX text synchronized with
        # the Editor coordinates. The normal Save action persists it to disk.
        if document and not self._update_entry_coordinates_in_config_document(
                document, name, matched):
            messagebox.showwarning(
                'Entry not found in open config',
                f'Could not find [{name}] in {document["path"].name}. '
                'The entry coordinates were not changed.')
            return

        before_state = self._entry_state_snapshot(self.active_view)
        updated = dict(current)
        updated.update(matched)
        self.entries[name] = updated
        self.entry_x.set(matched['x'])
        self.entry_y.set(matched['y'])
        self.entry_w.set(matched['w'])
        self.entry_h.set(matched['h'])
        self._entries_modified = True
        self._record_entry_change(
            self.active_view, before_state, 'match icon grid coordinates')
        self._refresh_entry_list()
        self.show_entries_for_selection()
        self._refresh_all_document_entry_lists()
        self.update_selection_rect()
        self._set_status(
            f'Matched [{name}] to selected grid coordinates '
            f'({matched["x"]}, {matched["y"]}) {matched["w"]}×{matched["h"]}' +
            (f' and updated {document["path"].name}' if document else ''))

    def create_entry(self):
        dialog = tk.Toplevel(self.root)
        dialog.title('Create new entry')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        content = ttk.Frame(dialog, padding=12)
        content.pack(fill='both', expand=True)
        ttk.Label(content, text='New entry name:').pack(anchor='w')
        new_name = tk.StringVar()
        name_entry = ttk.Entry(content, textvariable=new_name, width=36)
        name_entry.pack(fill='x', pady=(5, 12))
        buttons = ttk.Frame(content)
        buttons.pack(anchor='center')

        def create():
            name = new_name.get().strip()
            if not name:
                messagebox.showwarning('Entry name required', 'Enter a name for the new entry.', parent=dialog)
                return
            if any(char in name for char in '[]\r\n') or name.startswith(('@', '!')):
                messagebox.showwarning('Invalid entry name', 'Enter the section name without brackets or @/! prefix.', parent=dialog)
                return
            if name in self.entries:
                messagebox.showwarning('Entry already exists', f'An entry named [{name}] already exists.', parent=dialog)
                return
            new_entry = self._entry_from_current_selection()
            if new_entry is None:
                return
            before_state = self._entry_state_snapshot(self.active_view)
            self.entries[name] = new_entry
            self.selected_name = name
            self._entries_modified = True
            self._record_entry_change(self.active_view, before_state, 'create entry')
            self.section.set(name)
            self.entry_x.set(new_entry['x'])
            self.entry_y.set(new_entry['y'])
            self.entry_w.set(new_entry['w'])
            self.entry_h.set(new_entry['h'])
            self._refresh_entry_list()
            self.update_selection_rect()
            self.show_entries_for_selection()
            self._set_status(f'Created [{name}]')
            dialog.destroy()

        ttk.Button(buttons, text='Cancel', command=dialog.destroy).pack(side='left', padx=6)
        ttk.Button(buttons, text='Create', command=create).pack(side='left', padx=6)
        buttons.pack_configure(anchor='center')
        self._center_dialog(dialog)
        name_entry.focus_set()
        dialog.bind('<Return>', lambda _event: create())
        dialog.bind('<Escape>', lambda _event: dialog.destroy())

    def remove_entry(self):
        name = self.selected_name
        if not name or name not in self.entries:
            return
        before_state = self._entry_state_snapshot(self.active_view)
        del self.entries[name]
        self._entries_modified = True
        self.entry_sources.pop(name, None)
        self.selected_name = None
        self.section.set('')
        self.entry_x.set(0)
        self.entry_y.set(0)
        self.entry_w.set(1)
        self.entry_h.set(1)
        self._refresh_entry_list()
        self.update_selection_rect()
        self.show_entries_for_selection()
        self._record_entry_change(self.active_view, before_state, 'remove entry')
        self._set_status(f'Removed [{name}]')

    def _entry_rectangles_overlap(self, first, second):
        try:
            ax, ay = int(first.get('x', 0)), int(first.get('y', 0))
            aw, ah = max(1, int(first.get('w', 1))), max(1, int(first.get('h', 1)))
            bx, by = int(second.get('x', 0)), int(second.get('y', 0))
            bw, bh = max(1, int(second.get('w', 1))), max(1, int(second.get('h', 1)))
        except (TypeError, ValueError):
            return False
        return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by

    def _refresh_shared_tile_list(self, selected_name=None):
        if not hasattr(self, 'shared_tile_list'):
            return
        self.shared_tile_matches = []
        self.shared_tile_list.delete(0, 'end')
        selected = self.entries.get(selected_name) if selected_name else None
        if not selected:
            return
        for name, entry in sorted(self.entries.items()):
            if name == selected_name or not self._entry_rectangles_overlap(selected, entry):
                continue
            self.shared_tile_matches.append(name)
            x, y = int(entry.get('x', 0)), int(entry.get('y', 0))
            w, h = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
            self.shared_tile_list.insert('end', f'[{name}]  ({x},{y}) {w}×{h}')

    def _build_document_entry_lists(self, doc, parent):
        """Create the three entry browsers beside a Data-tab config editor."""
        definitions = (
            ('Configured entries', 'configured'),
            ('Entries sharing tiles with this entry', 'shared'),
            ('Entries using selected tiles', 'tiles'),
        )
        doc['entry_list_widgets'] = {}
        doc['entry_list_names'] = {}
        for column in range(len(definitions)):
            parent.columnconfigure(column, weight=1, uniform='entry_lists')
        parent.rowconfigure(0, weight=1)
        for column, (title, kind) in enumerate(definitions):
            group = ttk.LabelFrame(parent, text=title, padding=4)
            group.grid(row=0, column=column, sticky='nsew',
                       padx=(0 if column == 0 else 4, 0 if column == len(definitions) - 1 else 4))
            holder = ttk.Frame(group)
            holder.pack(fill='both', expand=True)
            list_options = {'height': 10, 'activestyle': 'dotbox', 'exportselection': False}
            if kind == 'configured':
                list_options.update(selectbackground='#ffdf4d', selectforeground='#202020')
            listing = tk.Listbox(holder, **list_options)
            scrollbar = ttk.Scrollbar(holder, orient='vertical', command=listing.yview)
            listing.configure(yscrollcommand=scrollbar.set)
            listing.pack(side='left', fill='both', expand=True)
            scrollbar.pack(side='right', fill='y')
            listing.bind('<<ListboxSelect>>',
                         lambda _event, d=doc, k=kind: self.on_data_entry_list_select(d, k))
            doc['entry_list_widgets'][kind] = listing
            doc['entry_list_names'][kind] = []

    def _document_entry_data(self, doc):
        content = doc['editor'].get('1.0', 'end-1c')
        parsed = self.parse_config_text(content)
        line_map = {}
        for line_no, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(('@[', '![')) and stripped.endswith(']'):
                name = stripped[2:-1].strip()
                if name:
                    line_map[name] = line_no
        doc['entry_line_map'] = line_map
        return parsed

    def _refresh_document_entry_lists(self, doc):
        if not doc or 'entry_list_widgets' not in doc:
            return
        try:
            entries = self._document_entry_data(doc)
            active_path = self.active_view.get('config_path') if self.active_view else None
            same_workspace = bool(active_path and active_path.resolve() == doc['path'].resolve())
            selected_name = doc.get('selected_entry_name')
            if selected_name not in entries:
                selected_name = self.selected_name if same_workspace and self.selected_name in entries else None
                doc['selected_entry_name'] = selected_name

            if same_workspace:
                area = {'x': self.x.get(), 'y': self.y.get(),
                        'w': max(1, self.w.get()), 'h': max(1, self.h.get())}
            elif selected_name and selected_name in entries:
                area = entries[selected_name]
            else:
                area = None

            shared_names = [
                name for name, entry in sorted(entries.items())
                if selected_name and name != selected_name
                and self._entry_rectangles_overlap(entries[selected_name], entry)
            ]
            tile_names = [
                name for name, entry in sorted(entries.items())
                if area and self._entry_rectangles_overlap(area, entry)
            ]
            values = {'configured': sorted(entries), 'shared': shared_names, 'tiles': tile_names}
            self._syncing_entry_lists = True
            try:
                for kind, names in values.items():
                    listing = doc['entry_list_widgets'][kind]
                    # Preserve the visible position when refreshing this list.
                    old_top = None
                    old_top_index = 0
                    old_names = doc['entry_list_names'].get(kind, [])
                    if listing.size():
                        try:
                            old_top_index = listing.nearest(0)
                            if old_top_index < len(old_names):
                                old_top = old_names[old_top_index]
                        except tk.TclError:
                            pass
                    listing.delete(0, 'end')
                    doc['entry_list_names'][kind] = names
                    for name in names:
                        entry = entries[name]
                        x, y = int(entry.get('x', 0)), int(entry.get('y', 0))
                        w, h = max(1, int(entry.get('w', 1))), max(1, int(entry.get('h', 1)))
                        label = name if kind == 'configured' else f'[{name}]  ({x},{y}) {w}×{h}'
                        listing.insert('end', label)
                    if old_top in names:
                        listing.yview(names.index(old_top))
                    elif names:
                        listing.yview(max(0, min(len(names) - 1, old_top_index)))
                    if selected_name in names:
                        listing.selection_set(names.index(selected_name))
            finally:
                self._syncing_entry_lists = False
        except (tk.TclError, ValueError, TypeError):
            return

    def _refresh_all_document_entry_lists(self):
        for doc in list(getattr(self, 'config_documents', {}).values()):
            self._refresh_document_entry_lists(doc)

    def _refresh_active_document_entry_lists(self):
        if not self.active_view:
            return
        path = self.active_view.get('config_path')
        if not path:
            return
        doc = self.config_documents.get(str(path.resolve()).casefold())
        if doc:
            self._refresh_document_entry_lists(doc)

    def _schedule_document_entry_refresh(self, doc):
        if not doc or 'entry_list_widgets' not in doc:
            return
        pending = doc.get('entry_refresh_after')
        if pending is not None:
            try:
                doc['editor'].after_cancel(pending)
            except tk.TclError:
                pass
        try:
            doc['entry_refresh_after'] = doc['editor'].after(
                120, lambda d=doc: (
                    d.update(entry_refresh_after=None),
                    self._refresh_document_entry_lists(d)
                ))
        except tk.TclError:
            doc['entry_refresh_after'] = None

    def _focus_config_entry(self, doc, name):
        if not self.track_entry.get() or not doc:
            return
        self._document_entry_data(doc)
        line_no = doc.get('entry_line_map', {}).get(name)
        if not line_no:
            return
        self.main_tabs.select(self.data_page)
        self.config_tabs.select(doc['frame'])
        editor = doc['editor']
        editor.see(f'{line_no}.0')
        editor.mark_set('insert', f'{line_no}.0')
        editor.focus_set()

    def _track_editor_entry(self, name):
        if not self.track_entry.get() or not name:
            return
        sources = sorted(self.entry_sources.get(name, set()))
        preferred = self.current_editor_config_path
        if preferred:
            preferred_key = str(Path(preferred).resolve()).casefold()
            sources.sort(key=lambda item: str(Path(item).resolve()).casefold() != preferred_key)
        for source in sources:
            path = Path(source).resolve()
            key = str(path).casefold()
            doc = self.config_documents.get(key)
            if doc is None and path.is_file():
                self.open_config_document(path)
                doc = self.config_documents.get(key)
            if doc:
                self._focus_config_entry(doc, name)
                return

    def _sync_data_document_selection(self, name):
        if not name or not self.active_view:
            return
        path = self.active_view.get('config_path')
        if not path:
            return
        doc = self.config_documents.get(str(path.resolve()).casefold())
        if doc:
            doc['selected_entry_name'] = name
            self._refresh_document_entry_lists(doc)

    def _select_editor_entry_from_document(self, name, entry, doc):
        matching = next(
            ((key, view) for key, view in self.texture_views.items()
             if view.get('config_path') and view['config_path'].resolve() == doc['path'].resolve()),
            None)
        if not matching:
            return
        key, view = matching
        if self.active_texture_path != key:
            self.texture_tabs.select(view['frame'])
            self.on_texture_tab_changed()
        if name not in self.entries:
            return
        self.selected_name = name
        self.section.set(name)
        self.texture.set(self._texture_with_extension(entry.get('texture', '')))
        self.current_editor_config_path = doc['path']
        self.active_view['current_editor_config_path'] = doc['path']
        self.config_file.set(doc['path'].name)
        self.entry_x.set(entry.get('x', 0))
        self.entry_y.set(entry.get('y', 0))
        self.entry_w.set(entry.get('w', 1))
        self.entry_h.set(entry.get('h', 1))
        names = sorted(self.entries)
        self.entry_list.selection_clear(0, 'end')
        self.entry_list.selection_set(names.index(name))
        self.entry_list.activate(names.index(name))
        if name in self.tile_matches:
            match_index = self.tile_matches.index(name)
            self.tile_match_list.selection_clear(0, 'end')
            self.tile_match_list.selection_set(match_index)
        self._refresh_shared_tile_list(name)
        self.update_selection_rect()

    def on_data_entry_list_select(self, doc, kind):
        if self._syncing_entry_lists:
            return
        listing = doc.get('entry_list_widgets', {}).get(kind)
        selection = listing.curselection() if listing else ()
        if not selection:
            return
        names = doc.get('entry_list_names', {}).get(kind, [])
        if selection[0] >= len(names):
            return
        name = names[selection[0]]
        entries = self._document_entry_data(doc)
        entry = entries.get(name)
        if not entry:
            return
        doc['selected_entry_name'] = name
        self._refresh_document_entry_lists(doc)
        self._select_editor_entry_from_document(name, entry, doc)
        if self.track_entry.get():
            self._focus_config_entry(doc, name)

    def _refresh_entry_list(self):
        # Preserve the first visible entry when the list is rebuilt.
        old_top = None
        old_top_index = 0
        if self.entry_list.size():
            try:
                old_top_index = self.entry_list.nearest(0)
                old_top = self.entry_list.get(old_top_index)
            except tk.TclError:
                pass

        self.entry_list.delete(0, 'end')
        names = sorted(self.entries)
        for name in names:
            self.entry_list.insert('end', name)
        if old_top in names:
            self.entry_list.yview(names.index(old_top))
        elif names:
            self.entry_list.yview(max(0, min(self.entry_list.size() - 1, old_top_index)))
        if self.selected_name in self.entries:
            index = names.index(self.selected_name)
            self.entry_list.selection_set(index)
        self._refresh_shared_tile_list(self.selected_name)
        self._refresh_all_document_entry_lists()

    def on_entry_select(self, event=None):
        selection = self.entry_list.curselection()
        if not selection:
            return
        name = self.entry_list.get(selection[0])
        entry = self.entries[name]
        self.selected_name = name
        self.section.set(name)
        self.texture.set(self._texture_with_extension(entry.get('texture', '')))
        sources = self.entry_sources.get(name, set())
        source_path = next(iter(sorted(sources)), None)
        if source_path:
            self.current_editor_config_path = Path(source_path)
            self.active_view['current_editor_config_path'] = self.current_editor_config_path
            self.config_file.set(Path(source_path).name)
        elif self.current_editor_config_path:
            self.active_view['current_editor_config_path'] = self.current_editor_config_path
            self.config_file.set(self.current_editor_config_path.name)
        else:
            self.config_file.set('')
        self.entry_x.set(entry['x'])
        self.entry_y.set(entry['y'])
        self.entry_w.set(entry.get('w', 1))
        self.entry_h.set(entry.get('h', 1))
        self._refresh_shared_tile_list(name)
        self._sync_data_document_selection(name)
        self.update_selection_rect()

    def on_shared_tile_entry_select(self, event=None):
        if self._syncing_entry_lists:
            return
        selection = self.shared_tile_list.curselection()
        if not selection:
            return
        name = self.shared_tile_matches[selection[0]]
        names = sorted(self.entries)
        if name in names:
            self.entry_list.selection_clear(0, 'end')
            self.entry_list.selection_set(names.index(name))
            self.on_entry_select()

    def _show_diagnostic_results(self, title, issues, line_navigator=None):
        """Render diagnostic results in the persistent Editor workspace list."""
        if not hasattr(self, 'diagnostic_list'):
            return
        self.diagnostic_list.delete(0, 'end')
        self._diagnostic_issues = list(issues)
        self._diagnostic_line_navigator = line_navigator
        if issues:
            for issue in issues:
                self.diagnostic_list.insert('end', issue.get('message', str(issue)))
        else:
            self.diagnostic_list.insert('end', 'No errors found.')
        if line_navigator:
            self.main_tabs.select(self.editor_page)
        self.diagnostic_list.selection_clear(0, 'end')
        self.diagnostic_list.yview_moveto(0)

    def _navigate_diagnostic_issue(self, event=None):
        selection = self.diagnostic_list.curselection()
        if not selection or not self._diagnostic_line_navigator:
            return
        issue = self._diagnostic_issues[selection[0]]
        line_no = issue.get('line')
        if line_no:
            self._diagnostic_line_navigator(line_no)

    def check_config_document(self, doc):
        editor = doc['editor']
        lines = editor.get('1.0', 'end-1c').splitlines()
        issues = []
        current_section = None
        section_lines = {}
        section_keys = {}
        section_entries = {}
        required = {'icons_texture', 'inv_grid_x', 'inv_grid_y'}
        numeric = {'inv_grid_x', 'inv_grid_y', 'inv_grid_width', 'inv_grid_height'}
        known_properties = required | {'inv_grid_width', 'inv_grid_height'}
        texture_root = Path(self.texture_dir.get()) if self.texture_dir.get().strip() else None

        # Clear all diagnostics from the previous check before applying fresh results.
        editor.tag_configure('error_line', foreground='#D00000',
                             font=('Consolas', 10, 'bold'))
        editor.tag_remove('error_line', '1.0', 'end')
        editor.tag_remove('empty_tile', '1.0', 'end')

        for line_no, line in enumerate(lines, 1):
            stripped = line.strip()
            if not stripped or stripped.startswith((';', '#')):
                continue

            if stripped.startswith(('!', '@')):
                header = stripped[1:]
                if not (header.startswith('[') and header.endswith(']') and
                        header.count('[') == 1 and header.count(']') == 1):
                    issues.append({'line': line_no, 'message': f'Line {line_no}: malformed entry section header; expected ![name] or @[name].',
                                   'kind': 'header'})
                    current_section = None
                    continue
                current_section = header[1:-1].strip()
                if not current_section:
                    issues.append({'line': line_no, 'message': f'Line {line_no}: empty entry name.',
                                   'kind': 'header'})
                    continue
                if current_section in section_lines:
                    issues.append({'line': line_no, 'message': f'Line {line_no}: duplicate section [{current_section}] (first defined on line {section_lines[current_section]}).'})
                else:
                    section_lines[current_section] = line_no
                section_keys.setdefault(current_section, {})
                section_entries.setdefault(current_section, {})
                continue

            if stripped.startswith('[') and stripped.endswith(']') and stripped.count('[') == 1 and stripped.count(']') == 1:
                issues.append({
                    'line': line_no,
                    'message': f'Line {line_no}: section header is missing its ! or @ prefix; expected ![name] or @[name].',
                    'kind': 'header_missing_prefix'
                })
                current_section = None
                continue

            if '=' not in line:
                if current_section:
                    # Catch recognized properties written without an equals sign,
                    # including bare keys and lines such as "inv_grid_y  0".
                    malformed_parts = stripped.split(None, 1)
                    malformed_key = malformed_parts[0].casefold() if malformed_parts else ''
                    if malformed_key in known_properties:
                        section_keys[current_section].setdefault(malformed_key, line_no)
                        detail = (
                            f'{malformed_key} is missing its "=" assignment operator'
                            if len(malformed_parts) > 1
                            else f'{malformed_key} has no value or "=" assignment operator'
                        )
                        issues.append({
                            'line': line_no,
                            'message': f'Line {line_no}: {detail}; expected {malformed_key} = value.',
                            'kind': 'malformed_assignment'
                        })
                    else:
                        issues.append({'line': line_no, 'message': f'Line {line_no}: expected a key = value assignment.'})
                continue
            if not current_section:
                continue

            key, value = line.split('=', 1)
            key = key.strip().casefold()
            value = value.split(';', 1)[0].strip()
            if key not in known_properties:
                suggestions = difflib.get_close_matches(
                    key, sorted(known_properties), n=len(known_properties), cutoff=0.55
                )
                if suggestions:
                    choices = ', '.join(f'"{item}"' for item in suggestions)
                    issues.append({
                        'line': line_no,
                        'message': f'Line {line_no}: unknown property "{key}" in [{current_section}]; possible matches: {choices}.',
                        'kind': 'property_typo'
                    })
                continue

            first_line = section_keys[current_section].get(key)
            if first_line is not None:
                issues.append({
                    'line': line_no,
                    'message': f'Line {line_no}: duplicate {key} property in [{current_section}] (first assigned on line {first_line}).'
                })
            else:
                section_keys[current_section][key] = line_no
            section_entries[current_section][key] = value

            if not value:
                issues.append({'line': line_no, 'message': f'Line {line_no}: {key} has an empty value.'})
                continue

            if key in numeric:
                try:
                    number = int(value)
                    if key in ('inv_grid_width', 'inv_grid_height') and number <= 0:
                        raise ValueError
                    if key in ('inv_grid_x', 'inv_grid_y') and number < 0:
                        raise ValueError
                except ValueError:
                    rule = 'positive' if key in ('inv_grid_width', 'inv_grid_height') else 'non-negative'
                    issues.append({'line': line_no, 'message': f'Line {line_no}: {key} must be a {rule} integer.'})
            elif key == 'icons_texture':
                normalized = value.replace('/', chr(92))
                if not normalized.casefold().startswith('ui' + chr(92)):
                    issues.append({'line': line_no, 'message': f'Line {line_no}: icons_texture should start with ui{chr(92)} (currently {value}).'})
                if texture_root and texture_root.is_dir():
                    # LTX stores extensionless game paths such as
                    # ui\\gamma_rich_base_000, which resolve to
                    # gamedata/textures/ui/gamma_rich_base_000.dds.
                    # The configured root may be gamedata/textures OR its
                    # ui subdirectory, so try both layouts without duplicating ui.
                    relative_text = value.replace('/', chr(92)).lstrip(chr(92))
                    relative = Path(relative_text.replace(chr(92), '/'))
                    path_variants = [relative]
                    parts = relative.parts
                    if parts and parts[0].casefold() == 'ui':
                        path_variants.append(Path(*parts[1:]))
                    else:
                        path_variants.append(Path('ui') / relative)
                    candidates = []
                    for variant in path_variants:
                        candidate = texture_root / variant
                        if candidate.suffix:
                            candidates.append(candidate)
                        else:
                            candidates.extend(candidate.with_suffix(ext)
                                              for ext in sorted(TEXTURE_EXTENSIONS))
                    # Also support a configured root that already points at ui.
                    if texture_root.name.casefold() == 'ui' and parts and parts[0].casefold() == 'ui':
                        candidate = texture_root / Path(*parts[1:])
                        if candidate.suffix:
                            candidates.append(candidate)
                        else:
                            candidates.extend(candidate.with_suffix(ext)
                                              for ext in sorted(TEXTURE_EXTENSIONS))
                    if not any(item.is_file() for item in candidates):
                        issues.append({'line': line_no, 'message': f'Line {line_no}: texture {value} was not found. Checked extensionless texture paths under {texture_root} (including .dds and other supported formats).'})

        for name, first_line in section_lines.items():
            keys = section_keys.get(name, {})
            for key in sorted(required - keys.keys()):
                issues.append({'line': first_line, 'message': f'Line {first_line}: [{name}] is missing required {key}.'})

        # Compare tile footprints across entries. Reusing an identical
        # multi-tile footprint is valid; a partial overlap usually means one
        # entry is referencing only part of a composite icon.
        footprints = []
        for name, values in section_entries.items():
            try:
                if not all(k in values for k in ('inv_grid_x', 'inv_grid_y')):
                    continue
                x = int(values['inv_grid_x'])
                y = int(values['inv_grid_y'])
                w = int(values.get('inv_grid_width', 1) or 1)
                h = int(values.get('inv_grid_height', 1) or 1)
                if x < 0 or y < 0 or w <= 0 or h <= 0:
                    continue
                footprints.append((name, x, y, w, h))
            except (TypeError, ValueError):
                continue

        reported_partial_pairs = set()
        for index, first in enumerate(footprints):
            first_name, ax, ay, aw, ah = first
            for second in footprints[index + 1:]:
                second_name, bx, by, bw, bh = second
                if (ax, ay, aw, ah) == (bx, by, bw, bh):
                    continue
                overlaps = (ax < bx + bw and bx < ax + aw and
                            ay < by + bh and by < ay + ah)
                if not overlaps:
                    continue
                pair = tuple(sorted((first_name, second_name)))
                if pair in reported_partial_pairs:
                    continue
                reported_partial_pairs.add(pair)
                first_line = section_lines.get(first_name)
                second_line = section_lines.get(second_name)
                issues.append({
                    'line': first_line,
                    'message': (
                        f'Line {first_line}: [{first_name}] shares only part of its '
                        f'tile area with [{second_name}]. Their tile footprints overlap '
                        'but are not identical; verify that both entries should use '
                        'the same complete multi-tile icon.'
                    ),
                    'kind': 'partial_tile_overlap'
                })
                issues.append({
                    'line': second_line,
                    'message': (
                        f'Line {second_line}: [{second_name}] shares only part of its '
                        f'tile area with [{first_name}]. Their tile footprints overlap '
                        'but are not identical; verify that both entries should use '
                        'the same complete multi-tile icon.'
                    ),
                    'kind': 'partial_tile_overlap'
                })

        # If this config is assigned to one or more Editor atlases, run the
        # same alpha/pixel-region test used by the Editor's Check entries tool.
        assigned_views = [
            (view_key, view) for view_key, view in self.texture_views.items()
            if view.get('config_path') and view['config_path'].resolve() == doc['path'].resolve()
        ]
        for _view_key, view in assigned_views:
            tile_size = max(1, int(view.get('settings', {}).get('tile_size', self.tile.get())))
            for name, entry in section_entries.items():
                try:
                    if not all(k in entry for k in ('inv_grid_x', 'inv_grid_y')):
                        continue
                    pixel_entry = {
                        'x': int(entry['inv_grid_x']), 'y': int(entry['inv_grid_y']),
                        'w': int(entry.get('inv_grid_width', 1) or 1),
                        'h': int(entry.get('inv_grid_height', 1) or 1),
                    }
                    if self._entry_region_is_transparent(view, pixel_entry, tile_size):
                        line_no = section_lines.get(name)
                        if line_no:
                            editor.tag_add('empty_tile', f'{line_no}.0', f'{line_no}.end')
                        issues.append({
                            'line': section_lines.get(name),
                            'message': f'Line {section_lines.get(name)}: [{name}] — assigned atlas region contains no visible pixels in {view["path"].name}.',
                            'kind': 'empty_tile'
                        })
                except (KeyError, TypeError, ValueError, OSError):
                    continue

        issues.sort(key=lambda item: (item.get('line') or 0, item['message']))

        # Highlight every line implicated by the current check. The tag is
        # cleared at the start of the next check, so corrected lines return
        # to their ordinary syntax-highlighted appearance.
        error_lines = sorted({
            item.get('line') for item in issues
            if isinstance(item.get('line'), int) and 1 <= item['line'] <= len(lines)
        })
        for line_no in error_lines:
            editor.tag_add('error_line', f'{line_no}.0', f'{line_no}.end')
        editor.tag_raise('error_line')

        def navigate(line_no):
            self.main_tabs.select(self.data_page)
            editor.mark_set('insert', f'{line_no}.0')
            editor.see(f'{line_no}.0')
            editor.focus_set()

        self._show_diagnostic_results(
            f'Config check — {doc["path"].name}', issues, navigate
        )


    def check_editor_entries(self):
        view = self.active_view
        if not view:
            messagebox.showinfo('No texture open', 'Open a texture in the Editor before checking entries.')
            return

        tile_size = max(1, int(view.get('settings', {}).get('tile_size', self.tile.get())))
        issues = []

        # Imported config entries are stored in the shared entry registry
        # (self.entries / self.entry_sources). The per-view "entries" snapshot
        # is used for workspace history and may not contain a newly assigned
        # config yet. Check the entries actually sourced from this texture's
        # assigned config instead of silently checking an empty/stale snapshot.
        config_path = view.get('config_path')
        config_key = str(config_path.resolve()) if config_path else None
        if config_key:
            assigned_entries = {
                name: entry for name, entry in self.entries.items()
                if config_key in {
                    str(Path(source).resolve())
                    for source in self.entry_sources.get(name, set())
                }
            }
        else:
            assigned_entries = view.get('entries', {})

        for name, entry in sorted(assigned_entries.items()):
            try:
                empty = self._entry_region_is_transparent(view, entry, tile_size)
            except (KeyError, TypeError, ValueError, OSError):
                empty = True
            if empty:
                message = '[%s] — assigned area contains no visible pixels (X=%s, Y=%s, W=%s, H=%s).' % (
                    name, entry.get('x', 0), entry.get('y', 0),
                    entry.get('w', 1), entry.get('h', 1))
                issues.append({'message': message})

        self._show_diagnostic_results(
            f'Editor check — {view["path"].name}', issues)
        self._set_status(f'Entry check complete — {len(issues)} empty assignment(s) found')

    def parse_config_text(self, text):
        parsed = {}
        current = None
        data = {}
        def commit():
            if current and data:
                item = dict(data)
                item.setdefault('w', 1)
                item.setdefault('h', 1)
                parsed[current] = item
        for line in text.splitlines():
            match = re.match(r'^\s*[@!]\[([^\]]+)\]\s*$', line)
            if match:
                commit()
                current = match.group(1).strip()
                data = {}
                continue
            if current and '=' in line and not line.lstrip().startswith((';', '#')):
                key, value = line.split('=', 1)
                key = key.strip().lower()
                value = value.split(';', 1)[0].strip()
                if key == 'icons_texture':
                    data['texture'] = value
                elif key == 'inv_grid_x':
                    try: data['x'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_y':
                    try: data['y'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_width':
                    try: data['w'] = int(value)
                    except ValueError: pass
                elif key == 'inv_grid_height':
                    try: data['h'] = int(value)
                    except ValueError: pass
        commit()
        return parsed

    def import_config_dialog(self, texture_key_value):
        view = self.texture_views.get(texture_key_value)
        if not view:
            return
        self.texture_tabs.select(view['frame'])
        self.on_texture_tab_changed()
        current = view.get('config_path')
        title = ('Reassign config for ' if current else 'Assign config to ') + view['path'].name
        path = filedialog.askopenfilename(title=title,
            initialdir=self.config_dir.get() or None,
            filetypes=[('Config files', '*.ltx *.ini *.cfg *.xml *.txt *.script'), ('All files', '*.*')])
        if not path:
            return
        path = Path(path).resolve()
        if current and current.resolve() != path:
            if not messagebox.askyesno('Replace assigned config?',
                    f'{view["path"].name} currently uses {current.name}.\n\nAssign {path.name} instead?'):
                return
        if view.get('entries_modified', False) and not messagebox.askyesno(
                'Replace unsaved entry changes?',
                f'{view["path"].name} has unsaved configured-entry changes.\n\n'
                'Assigning this config will replace those entry changes. Continue?'):
            return
        try:
            content = path.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError) as exc:
            messagebox.showerror('Import failed', f'{path}\n{exc}')
            return
        self.open_config_document(path, content=content)
        doc = self.config_documents.get(str(path).casefold())
        if doc:
            self._assign_config_to_editor_view(
                doc, texture_key_value, destination_page=self.data_page,
                confirm_replacement=False, confirm_entries=False)

    def import_config_paths(self, path, texture_key_value, content=None):
        view = self.texture_views.get(texture_key_value)
        if not view:
            return False
        path = Path(path).resolve()
        if content is None:
            try:
                text = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Import failed', f'{path}\n{exc}')
                return False
        else:
            text = content
        entries_were_dirty = bool(view.get('entries_modified', False))
        entries_before_import = self._entry_state_snapshot(view)
        old_path = view.get('config_path')
        if old_path:
            old_key = str(old_path.resolve())
            for name in list(self.entries):
                sources = self.entry_sources.get(name, set())
                if old_key in sources:
                    sources.discard(old_key)
                    if not sources:
                        self.entry_sources.pop(name, None)
                        self.entries.pop(name, None)
        parsed = self.parse_config_text(text)
        source_key = str(path)
        for name, entry in parsed.items():
            entry['texture'] = self._texture_with_extension(entry.get('texture', ''))
            self.entries[name] = entry
            self.entry_sources.setdefault(name, set()).add(source_key)
        if not entries_were_dirty:
            view['saved_entries_snapshot'] = copy.deepcopy(view.get('entries', {}))
            view['base_entries_modified'] = False
            view['entries_modified'] = False
            applied_history = view.get('history', [])[:view.get('history_index', 0)]
            view['history'] = [item for item in applied_history if item.get('kind') == 'image']
            view['history_index'] = len(view['history'])
        else:
            self._push_history(view, {'kind': 'entries', 'label': 'import config',
                                      'before': entries_before_import,
                                      'after': self._entry_state_snapshot(view)})
        view['config_path'] = path
        view['current_editor_config_path'] = path
        self.editor_config_paths.add(source_key)
        # Persist assignments immediately during normal use, but do not truncate
        # the saved tab list while restoring several workspaces at startup.
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()
        if self.active_texture_path == texture_key_value:
            self.current_editor_config_path = path
            self.config_file.set(path.name)
        self._refresh_entry_list()
        self.show_entries_for_selection()
        self._refresh_all_document_entry_lists()
        self._set_status(f'Imported {len(parsed)} entries from {path.name}')
        return True

    def reload_assigned_config(self, texture_key_value):
        view = self.texture_views.get(texture_key_value)
        if not view or not view.get('config_path'):
            messagebox.showinfo('No config assigned', 'Assign a config to this texture before reloading it.')
            return
        path = view['config_path'].resolve()
        if view.get('entries_modified', False) and not messagebox.askyesno(
                'Replace unsaved entry changes?',
                f'{view["path"].name} has unsaved configured-entry changes.\n\n'
                'Reloading its assigned config will replace those entry changes. Continue?'):
            return
        doc = self.config_documents.get(str(path).casefold())
        if doc:
            if not self.reload_config_tab(doc):
                return
            content = doc['editor'].get('1.0', 'end-1c')
        else:
            try:
                content = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Could not reload config', f'{path}\n{exc}')
                return
            # Restore the matching Data-tab document when its tab was closed.
            self.open_config_document(path, content=content)
        if self.import_config_paths(path, texture_key_value, content=content):
            self._set_status(f'Reloaded config {path.name} for {view["path"].name}')


    def _verify_dds_export(self, texconv, dds_path, source_image, expected_format, mipmaps_enabled):
        data = Path(dds_path).read_bytes()
        if len(data) < 128 or data[:4] != b'DDS ':
            raise RuntimeError('The encoder did not produce a valid DDS header.')
        if struct.unpack_from('<I', data, 4)[0] != 124:
            raise RuntimeError('The DDS header size is invalid.')

        fourcc = data[84:88]
        dxgi_format = None
        if fourcc == b'DX10':
            if len(data) < 148:
                raise RuntimeError('The DDS DX10 header is incomplete.')
            dxgi_format = struct.unpack_from('<I', data, 128)[0]
        elif fourcc == b'DXT5' and expected_format == 'BC3_UNORM':
            dxgi_format = 77
        elif not any(fourcc) and expected_format == 'B8G8R8A8_UNORM':
            # Legacy uncompressed BGRA8 DDS files have no FourCC. Validate
            # their RGB bit depth and channel masks instead.
            pixel_flags = struct.unpack_from('<I', data, 80)[0]
            rgb_bit_count = struct.unpack_from('<I', data, 88)[0]
            masks = struct.unpack_from('<4I', data, 92)
            expected_masks = (0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)
            if (pixel_flags & 0x40) and rgb_bit_count == 32 and masks == expected_masks:
                dxgi_format = 87
            else:
                raise RuntimeError(
                    'The DDS has a zero FourCC marker, but its legacy pixel-format '
                    'fields are not a recognized 32-bit BGRA8 layout.')
        else:
            raise RuntimeError(f'Unexpected DDS pixel format marker: {fourcc!r}')

        expected_codes = {
            'BC3_UNORM': 77, 'BC3_UNORM_SRGB': 78,
            'BC7_UNORM': 98, 'BC7_UNORM_SRGB': 99,
            'R8G8B8A8_UNORM': 28, 'R8G8B8A8_UNORM_SRGB': 29,
            'B8G8R8A8_UNORM': 87,
        }
        if dxgi_format != expected_codes.get(expected_format):
            raise RuntimeError(
                f'DDS format verification failed: expected {expected_format}, '
                f'found DXGI format {dxgi_format}.')

        mip_count = struct.unpack_from('<I', data, 28)[0] or 1
        if not mipmaps_enabled and mip_count != 1:
            raise RuntimeError(f'Expected one mip level, but the DDS contains {mip_count}.')

        with tempfile.TemporaryDirectory(prefix='gamma_icon_dds_verify_') as temp_dir:
            decoded_dir = Path(temp_dir)
            result = subprocess.run(
                [texconv, '-nologo', '-ft', 'png', '-y', '-o', str(decoded_dir), str(dds_path)],
                capture_output=True, text=True, timeout=300, check=False)
            decoded_path = decoded_dir / (Path(dds_path).stem + '.png')
            if result.returncode != 0 or not decoded_path.is_file():
                details = '\n'.join(part for part in
                                       (result.stdout.strip(), result.stderr.strip()) if part)
                raise RuntimeError('DDS decode verification failed: ' +
                                   (details or f'texconv exited with code {result.returncode}'))
            with Image.open(decoded_path) as decoded_file:
                decoded = decoded_file.convert('RGBA')

        original = source_image.convert('RGBA')
        if decoded.size != original.size:
            raise RuntimeError(
                f'DDS dimensions changed during export: {original.width}×{original.height} '
                f'to {decoded.width}×{decoded.height}.')
        stats = ImageStat.Stat(ImageChops.difference(original, decoded))
        means = stats.mean
        max_error = max(high for _low, high in stats.extrema)
        return (f'Header verified: {expected_format}; {mip_count} mip level(s).\n'
                f'Round-trip mean absolute error — RGB: '
                f'{sum(means[:3]) / 3:.3f}/255; alpha: {means[3]:.3f}/255; '
                f'max channel error: {max_error:.0f}/255.')

    def _find_texconv(self):
        # PyInstaller extracts bundled binaries into its private runtime folder.
        # Prefer this copy so packaged builds never prompt for an external texconv.
        if getattr(sys, 'frozen', False):
            bundled = Path(getattr(sys, '_MEIPASS', Path(sys.executable).resolve().parent)) / 'texconv.exe'
            if bundled.is_file():
                return str(bundled)

        configured = str(self.settings.get('texconv_path', '') or '').strip()
        if configured and Path(configured).is_file():
            return configured
        discovered = shutil.which('texconv')
        if discovered:
            return discovered
        selected = filedialog.askopenfilename(
            title='Locate DirectXTex texconv.exe',
            filetypes=[('texconv executable', 'texconv.exe'), ('Executable files', '*.exe'), ('All files', '*.*')])
        if not selected:
            return None
        self.settings['texconv_path'] = selected
        self._save_settings()
        return selected

    def export_dds_dialog(self):
        if not self.active_view or self.image is None:
            messagebox.showinfo('No texture loaded', 'Open a texture in the Editor before exporting DDS.')
            return

        dialog = tk.Toplevel(self.root)
        dialog.title('Export DDS')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        content = ttk.Frame(dialog, padding=14)
        content.pack(fill='both', expand=True)

        ttk.Label(content, text=f'Export current edited texture: {self.image_path.name}',
                  font=('Segoe UI', 10, 'bold')).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 12))

        format_var = tk.StringVar(value='BC7')
        quality_var = tk.StringVar(value='Fine / Maximum')
        color_var = tk.StringVar(value='Linear')
        mipmaps_var = tk.BooleanVar(value=False)

        ttk.Label(content, text='DDS format').grid(row=1, column=0, sticky='w', padx=(0, 16), pady=4)
        format_box = ttk.Combobox(content, textvariable=format_var,
                                  values=('Recommended (Anomaly)', 'BC3', 'BC7', 'RGBA8 (uncompressed)'),
                                  state='readonly', width=24)
        format_box.grid(row=1, column=1, sticky='ew', pady=4)

        ttk.Label(content, text='Quality').grid(row=2, column=0, sticky='w', padx=(0, 16), pady=4)
        quality_box = ttk.Combobox(content, textvariable=quality_var,
                                   values=('Quick', 'Standard', 'Fine / Maximum'),
                                   state='readonly', width=24)
        quality_box.grid(row=2, column=1, sticky='ew', pady=4)

        ttk.Label(content, text='Color space').grid(row=3, column=0, sticky='w', padx=(0, 16), pady=4)
        color_box = ttk.Combobox(content, textvariable=color_var,
                                 values=('Linear', 'sRGB'), state='readonly', width=24)
        color_box.grid(row=3, column=1, sticky='ew', pady=4)

        mipmaps_check = ttk.Checkbutton(content, text='Generate full mipmap chain',
                                        variable=mipmaps_var)
        mipmaps_check.grid(row=4, column=0, columnspan=2, sticky='w', pady=(8, 4))

        explanation = ttk.Label(
            content,
            text=('Recommended (Anomaly) exports 32-bit BGRA8 / ARGB8 (DXGI B8G8R8A8_UNORM), '
                  'the compatibility-oriented format documented for Anomaly inventory atlases. '
                  'It uses linear color and no mipmaps. BC7 Fine / Maximum uses DirectXTex’s '
                  'maximum mode search; it is not the same encoder as Intel Texture Works Fine. '
                  'Linear/sRGB changes color interpretation, not compression quality. '
                  'BC3 has a fixed quality path; RGBA8 is uncompressed. Mipmaps are off by default '
                  'to avoid blending neighboring atlas icons.'),
            wraplength=390, justify='left')
        explanation.grid(row=5, column=0, columnspan=2, sticky='w', pady=(6, 12))

        def update_quality_state(_event=None):
            recommended = format_var.get() == 'Recommended (Anomaly)'
            if format_var.get() in ('BC3', 'RGBA8 (uncompressed)', 'Recommended (Anomaly)'):
                quality_var.set('Standard')
                quality_box.configure(state='disabled')
            else:
                quality_box.configure(state='readonly')
                if quality_var.get() == 'Standard':
                    quality_var.set('Fine / Maximum')
            color_box.configure(state='disabled' if recommended else 'readonly')
            mipmaps_check.configure(state='disabled' if recommended else 'normal')
            if recommended:
                color_var.set('Linear')
                mipmaps_var.set(False)

        format_box.bind('<<ComboboxSelected>>', update_quality_state)
        update_quality_state()

        def export():
            output = filedialog.asksaveasfilename(
                parent=dialog, title='Save DDS texture',
                initialdir=str(self.image_path.parent),
                initialfile=f'{self.image_path.stem}.dds',
                defaultextension='.dds',
                filetypes=[('DDS texture', '*.dds')])
            if not output:
                return
            texconv = self._find_texconv()
            if not texconv:
                return

            selected_format = format_var.get()
            recommended = selected_format == 'Recommended (Anomaly)'
            color_suffix = '_SRGB' if color_var.get() == 'sRGB' and not recommended else ''
            if recommended:
                dxgi_format = 'B8G8R8A8_UNORM'
            else:
                format_base = 'R8G8B8A8' if selected_format == 'RGBA8 (uncompressed)' else selected_format
                dxgi_format = f'{format_base}_UNORM{color_suffix}'
            args = [texconv, '-nologo', '-f', dxgi_format,
                    '-m', '1' if recommended or not mipmaps_var.get() else '0', '-y']
            if color_var.get() == 'sRGB' and not recommended:
                args.append('-srgb')
            if selected_format == 'BC7':
                quality_flag = {'Quick': 'q', 'Standard': None,
                                 'Fine / Maximum': 'x'}.get(quality_var.get())
                if quality_flag:
                    args.extend(['-bc', quality_flag])

            progress = tk.Toplevel(dialog)
            progress.title('Exporting DDS')
            progress.transient(dialog)
            progress.resizable(False, False)
            is_uncompressed = selected_format in ('Recommended (Anomaly)', 'RGBA8 (uncompressed)')
            progress_message = 'Writing uncompressed DDS...' if is_uncompressed else 'Compressing texture...'
            ttk.Label(progress, text=progress_message, padding=(22, 14)).pack()
            progress.update_idletasks()
            px = self.root.winfo_rootx() + (self.root.winfo_width() - progress.winfo_reqwidth()) // 2
            py = self.root.winfo_rooty() + (self.root.winfo_height() - progress.winfo_reqheight()) // 2
            progress.geometry(f'+{px}+{py}')
            progress.update()

            try:
                with tempfile.TemporaryDirectory(prefix='gamma_icon_dds_') as temp_dir:
                    temp_root = Path(temp_dir)
                    input_path = temp_root / 'icon_atlas.png'
                    output_dir = temp_root / 'output'
                    output_dir.mkdir()
                    self.image.convert('RGBA').save(input_path, format='PNG')
                    command = args + ['-o', str(output_dir), str(input_path)]
                    result = subprocess.run(command, capture_output=True, text=True,
                                            timeout=300, check=False)
                    generated = output_dir / 'icon_atlas.dds'
                    if result.returncode != 0 or not generated.is_file():
                        details = '\n'.join(part for part in
                                               (result.stdout.strip(), result.stderr.strip()) if part)
                        raise RuntimeError(details or f'texconv exited with code {result.returncode}')
                    verification = self._verify_dds_export(
                        texconv, generated, self.image.copy(), dxgi_format, mipmaps_var.get())
                    shutil.copy2(generated, output)
            except subprocess.TimeoutExpired:
                messagebox.showerror('DDS export timed out',
                                     'Texture compression exceeded five minutes.', parent=dialog)
                return
            except (OSError, RuntimeError) as exc:
                messagebox.showerror('DDS export failed', str(exc), parent=dialog)
                return
            finally:
                try:
                    progress.destroy()
                except tk.TclError:
                    pass

            dialog.destroy()
            self._set_status(f'Exported {Path(output).name} — {dxgi_format}')
            messagebox.showinfo('DDS export complete',
                                f'Created {output}\nFormat: {dxgi_format}\n'
                                f'Quality: {"Recommended" if recommended else quality_var.get()}\n'
                                f'Color space: {"Linear (fixed)" if recommended else color_var.get()}\n'
                                f'Mipmaps: {"disabled (fixed)" if recommended else ("full chain" if mipmaps_var.get() else "disabled")}\n'
                                f'{verification}')

        buttons = ttk.Frame(content)
        buttons.grid(row=6, column=0, columnspan=2, pady=(4, 0))
        ttk.Button(buttons, text='Cancel', command=dialog.destroy).pack(side='left', padx=5)
        ttk.Button(buttons, text='Export', command=export).pack(side='left', padx=5)
        content.columnconfigure(1, weight=1)
        dialog.bind('<Escape>', lambda _event: dialog.destroy())
        dialog.bind('<Return>', lambda _event: export())
        self._center_dialog(dialog)

    def _texture_export_stem(self, texture_name):
        return Path(str(texture_name).replace('\\', '/')).stem or 'texture'

    def export_configs(self):
        if not self.entries:
            messagebox.showwarning('Nothing to export', 'Add or import at least one entry first.')
            return
        folder = filedialog.askdirectory(title='Choose output folder', initialdir=self.config_dir.get() or None)
        if not folder:
            return
        output = Path(folder)
        groups = {}
        for name, entry in self.entries.items():
            groups.setdefault(self._texture_export_stem(entry['texture']), []).append((name, entry))
        created = []
        try:
            for stem, items in sorted(groups.items()):
                override, system = [], []
                for name, entry in sorted(items):
                    texture_ref = ltx_texture_value(entry['texture'])
                    override.extend([f'@[{name}]', f'icons_texture = {texture_ref}',
                        f'inv_grid_x = {entry["x"]}', f'inv_grid_y = {entry["y"]}',
                        f'inv_grid_width = {entry["w"]}', f'inv_grid_height = {entry["h"]}', ''])
                    system.extend([f'![{name}]', f'icons_texture = {texture_ref}',
                        f'inv_grid_x = {entry["x"]}', f'inv_grid_y = {entry["y"]}', ''])
                p1 = output / f'mod_icon_override__{stem}.ltx'
                p2 = output / f'mod_system__{stem}.ltx'
                p1.write_text('\n'.join(override), encoding='utf-8')
                p2.write_text('\n'.join(system), encoding='utf-8')
                created.extend([p1, p2])
        except OSError as exc:
            messagebox.showerror('Export failed', str(exc))
            return
        self._entries_modified = False
        if self.active_view:
            self.active_view['base_entries_modified'] = False
            self.active_view['saved_entries_snapshot'] = copy.deepcopy(self.active_view.get('entries', {}))
            self._refresh_history_dirty_state(self.active_view)
        self._save_settings()
        self._set_status(f'Exported {len(self.entries)} entries into {len(created)} config files')
        messagebox.showinfo('Export complete', 'Created:\n' + '\n'.join(str(path) for path in created))

    def open_selected_config(self, event=None):
        selection = list(self.config_file_list.curselection())
        if event is not None and getattr(event, 'type', None) == tk.EventType.ButtonPress:
            clicked = self.config_file_list.nearest(event.y)
            if clicked not in selection:
                self.config_file_list.selection_clear(0, 'end')
                self.config_file_list.selection_set(clicked)
                selection = [clicked]
        if not selection:
            return 'break'
        paths = [Path(self.config_dir.get()) / self.config_file_list.get(index) for index in selection]
        self._start_file_batch('config', paths)
        return 'break'

    def open_config_document(self, path, content=None):
        path = Path(path).resolve()
        key = str(path).casefold()
        if key in self.config_documents:
            self.config_tabs.select(self.config_documents[key]['frame'])
            return
        if content is None:
            try:
                content = path.read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError) as exc:
                messagebox.showerror('Could not open config', f'{path}\n{exc}')
                return

        frame = ttk.Frame(self.config_tabs)
        search_bar = ttk.Frame(frame)
        search_bar.pack(fill='x', padx=6, pady=(6, 3))
        ttk.Label(search_bar, text='Find:').pack(side='left', padx=(0, 5))
        search_var = tk.StringVar()
        search_entry = ttk.Entry(search_bar, textvariable=search_var, width=34)
        search_entry.pack(side='left', padx=(0, 5))

        body = ttk.Panedwindow(frame, orient='horizontal')
        body.pack(fill='both', expand=True, padx=4, pady=(0, 4))
        text_frame = ttk.Frame(body)
        body.add(text_frame, weight=3)
        entry_lists_panel = ttk.Frame(body, padding=(4, 0, 0, 0))
        body.add(entry_lists_panel, weight=3)
        line_numbers = tk.Text(
            text_frame, width=5, padx=5, pady=6, wrap='none',
            font=('Consolas', 10), takefocus=0, state='disabled',
            background='#eeeeee', foreground='#777777',
            borderwidth=0, highlightthickness=0
        )
        editor = tk.Text(
            text_frame, wrap='none', undo=True, font=('Consolas', 10),
            foreground='#000000', padx=8, pady=6, tabs=('4c',)
        )
        def refresh_line_numbers(_event=None):
            try:
                if not editor.winfo_exists() or not line_numbers.winfo_exists():
                    return
                count = int(editor.index('end-1c').split('.')[0])
                width = max(4, len(str(count)) + 1)
                line_numbers.configure(width=width, state='normal')
                line_numbers.delete('1.0', 'end')
                line_numbers.insert('1.0', '\n'.join(str(number) for number in range(1, count + 1)))
                line_numbers.configure(state='disabled')
                first, _last = editor.yview()
                line_numbers.yview_moveto(first)
            except tk.TclError:
                pass
        def sync_editor_scroll(first, last):
            yscroll.set(first, last)
            try:
                line_numbers.yview_moveto(first)
            except tk.TclError:
                pass
        yscroll = ttk.Scrollbar(text_frame, orient='vertical', command=editor.yview)
        xscroll = ttk.Scrollbar(text_frame, orient='horizontal', command=editor.xview)
        editor.configure(yscrollcommand=sync_editor_scroll, xscrollcommand=xscroll.set)
        line_numbers.grid(row=0, column=0, sticky='ns')
        editor.grid(row=0, column=1, sticky='nsew')
        yscroll.grid(row=0, column=2, sticky='ns')
        xscroll.grid(row=1, column=1, sticky='ew')
        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(1, weight=1)
        editor.insert('1.0', content)
        editor.edit_modified(False)
        refresh_line_numbers()

        syntax_colors = {
            'comment': '#918B6B',
            'section': '#6b6b6b',
            'icons_texture': '#52a5ff',
            'inv_grid_xy': '#00cc58',
            'inv_grid_wh': '#cc618f',
            'search': '#665c00',
            'current_search': '#a65e00',
        }
        for tag, color in syntax_colors.items():
            if tag in ('search', 'current_search'):
                editor.tag_configure(tag, background=color, foreground='#ffffff')
            else:
                editor.tag_configure(tag, foreground=color)
        editor.tag_raise('search')
        editor.tag_raise('current_search')

        doc = {
            'path': path, 'frame': frame, 'editor': editor,
            'search_var': search_var, 'search_entry': search_entry,
            'syntax_colors': syntax_colors, 'highlight_after': None,
            'line_numbers': line_numbers, 'refresh_line_numbers': refresh_line_numbers,
            'search_matches': [], 'search_index': -1,
            'selected_entry_name': None, 'entry_line_map': {},
            'entry_refresh_after': None,
        }
        self.config_documents[key] = doc
        self._build_document_entry_lists(doc, entry_lists_panel)
        self._refresh_document_entry_lists(doc)

        def highlight_syntax(_event=None, d=doc):
            widget = d['editor']
            if d.get('highlight_after') is not None:
                try:
                    widget.after_cancel(d['highlight_after'])
                except tk.TclError:
                    pass

            def apply():
                d['highlight_after'] = None
                try:
                    if not widget.winfo_exists():
                        return
                    for tag in ('comment', 'section', 'icons_texture', 'inv_grid_xy', 'inv_grid_wh'):
                        widget.tag_remove(tag, '1.0', 'end')

                    line_count = int(widget.index('end-1c').split('.')[0])
                    assignment_tags = {
                        'icons_texture': 'icons_texture',
                        'inv_grid_x': 'inv_grid_xy',
                        'inv_grid_y': 'inv_grid_xy',
                        'inv_grid_width': 'inv_grid_wh',
                        'inv_grid_height': 'inv_grid_wh',
                    }
                    for line_no in range(1, line_count + 1):
                        line = widget.get(f'{line_no}.0', f'{line_no}.end')
                        stripped = line.lstrip()
                        if not stripped:
                            continue

                        if stripped.startswith(';'):
                            widget.tag_add('comment', f'{line_no}.0', f'{line_no}.end')
                            continue

                        if stripped.startswith(('!', '@')):
                            widget.tag_add('section', f'{line_no}.0', f'{line_no}.end')
                            continue

                        if '=' not in line:
                            continue
                        key = line.split('=', 1)[0].strip().casefold()
                        tag = assignment_tags.get(key)
                        if tag:
                            widget.tag_add(tag, f'{line_no}.0', f'{line_no}.end')
                except tk.TclError:
                    return

            try:
                d['highlight_after'] = widget.after(90, apply)
            except tk.TclError:
                d['highlight_after'] = None

        def refresh_search(d=doc):
            widget = d['editor']
            try:
                widget.tag_remove('search', '1.0', 'end')
                widget.tag_remove('current_search', '1.0', 'end')
                term = d['search_var'].get()
                d['search_matches'] = []
                d['search_index'] = -1
                if not term:
                    return
                pos = '1.0'
                while True:
                    found = widget.search(term, pos, stopindex='end', nocase=True)
                    if not found:
                        break
                    end = f'{found}+{len(term)}c'
                    d['search_matches'].append((found, end))
                    widget.tag_add('search', found, end)
                    pos = end
            except tk.TclError:
                return

        def move_search(step, d=doc):
            term = d['search_var'].get()
            if not term:
                d['search_entry'].focus_set()
                return
            refresh_search(d)
            matches = d['search_matches']
            if not matches:
                self._set_status(f'No matches for “{term}”')
                return
            index = d['search_index']
            index = ((0 if step > 0 else len(matches) - 1) if index < 0
                     else (index + step) % len(matches))
            d['search_index'] = index
            for tag in ('search', 'current_search'):
                d['editor'].tag_remove(tag, '1.0', 'end')
            for i, (match_start, match_end) in enumerate(matches):
                d['editor'].tag_add(
                    'current_search' if i == index else 'search',
                    match_start, match_end
                )
            match_start, match_end = matches[index]
            d['editor'].see(match_start)
            d['editor'].mark_set('insert', match_end)
            d['editor'].focus_set()
            self._set_status(f'Match {index + 1} of {len(matches)}')

        ttk.Button(search_bar, text='↑', width=3,
                   command=lambda: move_search(-1)).pack(side='left', padx=(0, 3))
        ttk.Button(search_bar, text='↓', width=3,
                   command=lambda: move_search(1)).pack(side='left', padx=(0, 5))
        ttk.Button(search_bar, text='×', width=3,
                   command=lambda: search_var.set('')).pack(side='left')
        ttk.Button(search_bar, text='Check', command=lambda d=doc: self.check_config_document(d)).pack(side='left', padx=(6, 0))
        ttk.Checkbutton(search_bar, text='Track entry', variable=self.track_entry).pack(side='left', padx=(6, 0))
        search_var.trace_add('write', lambda *_args: refresh_search())
        search_entry.bind('<Return>', lambda _event: move_search(1))
        search_entry.bind('<Shift-Return>', lambda _event: move_search(-1))
        search_entry.bind(
            '<Escape>',
            lambda _event: (search_var.set(''), editor.focus_set(), 'break')[-1]
        )
        editor.bind('<KeyRelease>', highlight_syntax, add='+')
        editor.bind('<KeyRelease>', refresh_line_numbers, add='+')
        editor.bind('<KeyRelease>', lambda _event, d=doc: self._schedule_document_entry_refresh(d), add='+')
        editor.bind(
            '<<Paste>>', lambda _event: editor.after_idle(
                lambda: (highlight_syntax(), refresh_line_numbers(), self._schedule_document_entry_refresh(doc))), add='+'
        )
        editor.bind(
            '<<Cut>>', lambda _event: editor.after_idle(
                lambda: (highlight_syntax(), refresh_line_numbers(), self._schedule_document_entry_refresh(doc))), add='+'
        )
        editor.bind(
            '<Control-f>',
            lambda _event: (search_entry.focus_set(), search_entry.select_range(0, 'end'), 'break')[-1]
        )
        editor.bind(
            '<Control-F>',
            lambda _event: (search_entry.focus_set(), search_entry.select_range(0, 'end'), 'break')[-1]
        )
        doc['highlight_syntax'] = highlight_syntax
        highlight_syntax()

        self.config_tabs.add(frame, text='')
        self._create_file_tab_header(
            self.config_tab_bar, self.config_tab_headers, key, path.name, frame,
            lambda d=doc: self.reload_config_tab(d),
            lambda d=doc: self.close_config_tab(d))
        self.config_tabs.select(frame)
        self._sync_file_tab_headers(self.config_tabs, self.config_tab_headers)
        self._update_config_tab_scrollregion()
        self._update_config_tab_actions()
        if not getattr(self, '_restoring_tabs', False):
            self._save_settings()

    def save_active_config(self):
        selected = self.config_tabs.select()
        if not selected:
            messagebox.showinfo('No config open', 'Open a config file before saving.')
            return
        doc = next(
            (item for item in self.config_documents.values()
             if str(item['frame']) == selected),
            None,
        )
        if not doc:
            return
        path = doc['path'].resolve()
        assigned = [
            (view_key, view) for view_key, view in self.texture_views.items()
            if view.get('config_path') and view['config_path'].resolve() == path
        ]
        if assigned:
            answer = messagebox.askyesno(
                'Update Editor data?',
                f'This config is assigned to {len(assigned)} Editor tab(s). Save and update those workspaces?'
            )
            if not answer:
                return
        content = doc['editor'].get('1.0', 'end-1c')
        try:
            path.write_text(content, encoding='utf-8')
            doc['editor'].edit_modified(False)
        except OSError as exc:
            messagebox.showerror('Save failed', str(exc))
            return
        if assigned:
            previous_key = self.active_texture_path
            for view_key, view in assigned:
                self.texture_tabs.select(view['frame'])
                self.on_texture_tab_changed()
                self.import_config_paths(path, view_key)
            if previous_key in self.texture_views:
                self.texture_tabs.select(self.texture_views[previous_key]['frame'])
                self.on_texture_tab_changed()
        self._set_status(
            f'Saved {path.name}' +
            (f' and refreshed {len(assigned)} Editor workspace(s)' if assigned else '')
        )
        messagebox.showinfo('Saved', f'Saved {path.name}.')

if __name__ == '__main__':
    root = tk.Tk()
    app = IconStudio(root)
    root.mainloop()
