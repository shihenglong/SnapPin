"""截图覆盖层 — 暗化遮罩 + 窗口吸附 + 选区 + PixPin 风格工具栏 + 标注。"""
import ctypes
import math
import os
import shutil
import tempfile
import time

import numpy as np
from ctypes import wintypes

from PySide6.QtCore import (QEvent, QMimeData, QObject, QPoint, QRect, QRectF,
                            QSize, Qt, QThread, QTimer, QUrl, Signal)
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QImage,
                           QMovie, QPolygon, QRegion,
                           QKeySequence, QPainter, QPainterPath, QPen, QPixmap,
                           QShortcut)
from PySide6.QtWidgets import (QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QScrollArea, QSlider, QTextEdit, QToolButton, QToolTip, QVBoxLayout,
                               QWidget, QGraphicsDropShadowEffect)

from icons import icon
import clipimg
import longshot_pixpin
import theme

ACCENT = "#2563EB"
_COLORS = ["#EF4444", "#16A34A", "#2563EB", "#F59E0B", "#171A21", "#FFFFFF", "#EC4899", "#7C3AED"]
_DRAW_TOOLS = ("rect", "line", "arrow", "ellipse", "pen", "marker", "mosaic")
# 线条粗细：滑块值即像素宽（1:1 线性），只作用于形状/画笔类工具
_WIDTH_TOOLS = ("rect", "line", "arrow", "ellipse", "pen")
_WIDTH_MIN, _WIDTH_MAX = 1, 10
_WIDTH_DEFAULT = 3
_LIVE_TRANSLATORS = []


def _clamp_width(v, default=_WIDTH_DEFAULT):
    """粗细小工具：配置被手改成非数字/越界时退回默认，不让截图整体崩。"""
    try:
        return max(_WIDTH_MIN, min(_WIDTH_MAX, int(v)))
    except (TypeError, ValueError):
        return default


_TEXT_MIN_W = 60
_TEXT_GRIP = 14


class _ResizeGrip(QWidget):
    """文本框右下角的拖柄：只拖宽度，高度由内容决定。"""
    dragged = Signal(int)

    def __init__(self, ed):
        super().__init__(ed)
        self._ed = ed
        self._x0 = self._w0 = 0
        self.setFixedSize(_TEXT_GRIP, _TEXT_GRIP)
        self.setCursor(QCursor(Qt.SizeHorCursor))

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(ACCENT)))
        g = _TEXT_GRIP
        p.drawPolygon(QPolygon([QPoint(g - 2, g - 9), QPoint(g - 9, g - 2), QPoint(g - 2, g - 2)]))

    def mousePressEvent(self, e):
        self._x0 = e.globalPosition().x()
        self._w0 = self._ed.width()
        self._ed._resizing = True
        self.grabMouse()

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self.dragged.emit(max(_TEXT_MIN_W, int(self._w0 + e.globalPosition().x() - self._x0)))

    def mouseReleaseEvent(self, _e):
        self._ed._resizing = False
        self.releaseMouse()

    def hideEvent(self, ev):
        self._ed._resizing = False
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()
        super().hideEvent(ev)


class _TextEditor(QTextEdit):
    """标注文本输入框：宽度可拖，内容按宽度自动换行，高度始终贴合内容。

    边框 1px + 内边距 2px，排版宽度 = 框宽 - 6，与最终绘制（_draw_ann 的
    text 分支同样内缩 3px、同字体同 WordWrap）一致，所见即所得。"""
    PAD = 3

    def __init__(self, color, parent=None, on_focus_out=None):
        super().__init__(parent)
        self._resizing = False
        self._on_focus_out = on_focus_out
        self.setFont(QFont("Microsoft YaHei", 14))
        self.setLineWrapMode(QTextEdit.WidgetWidth)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.set_text_color(color)
        self.document().documentLayout().documentSizeChanged.connect(self._sync_height)
        self._grip = _ResizeGrip(self)
        self._grip.dragged.connect(self.setFixedWidth)
        self.setFixedWidth(240)
        self._sync_height()

    def set_text_color(self, color: str):
        self.setStyleSheet(
            f"QTextEdit{{background:rgba(255,255,255,240);color:{color};"
            f"border:1px dashed {ACCENT};border-radius:4px;padding:2px 2px;}}")

    def focusOutEvent(self, ev):
        super().focusOutEvent(ev)
        if self._resizing:
            return
        if self._on_focus_out:
            self._on_focus_out(ev)

    def _sync_height(self):
        h = math.ceil(self.document().size().height()) + 2 * self.PAD
        if h != self.height():
            self.setFixedHeight(h)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)      # 文档页宽随视口更新 → 触发 _sync_height
        self._sync_height()
        self._grip.move(self.width() - _TEXT_GRIP, self.height() - _TEXT_GRIP)

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

_WDA_EXCLUDEFROMCAPTURE = 0x11      # SetWindowDisplayAffinity：窗口不进抓屏结果
_SRCCOPY = 0x00CC0020
_SM_REMOTESESSION = 0x1000
_REMOTE_PROCS = (
    "todesk", "sunlogin", "oray", "gameviewer", "rustdesk",
    "anydesk", "teamviewer", "parsec", "sunshine", "rdpclip",
    "tvnserver", "winvnc", "ultravnc", "vncserver", "mstsc",
    "awesun", "向日葵",
)


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


class _BIH32(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


try:
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.BitBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.BitBlt.restype = wintypes.BOOL
except Exception:
    pass


def _is_remote_display() -> bool:
    """检测当前是否处于远程桌面（RDP）或常见远程控屏软件会话。

    远程屏幕本身通过 DWM/DXGI 抓屏推流，对窗口设置 WDA_EXCLUDEFROMCAPTURE
    会让窗口在远端彻底隐身——检测到远程显示时必须禁止该标志。"""
    try:
        if user32.GetSystemMetrics(_SM_REMOTESESSION):
            return True
    except Exception:
        pass
    try:
        TH32CS_SNAPPROCESS = 0x00000002

        class _PE32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                        ("szExeFile", wintypes.WCHAR * 260)]

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return False
        try:
            pe = _PE32()
            pe.dwSize = ctypes.sizeof(_PE32)
            ok = kernel32.Process32FirstW(wintypes.HANDLE(snap), ctypes.byref(pe))
            while ok:
                exe = (pe.szExeFile or "").lower()
                if any(k in exe for k in _REMOTE_PROCS):
                    return True
                ok = kernel32.Process32NextW(wintypes.HANDLE(snap), ctypes.byref(pe))
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(snap))
    except Exception:
        pass
    return False


def _grab_phys_rgb(px: int, py: int, pw: int, ph: int):
    """用 Win32 BitBlt 按真实虚拟桌面物理像素抓取矩形为 RGB888 ndarray。

    绕开 Qt6 多屏/混合 DPI 下 QScreen.grabWindow(0, x, y, w, h) 的坐标偏移问题；
    离屏模式或系统调用失败时返回 None，由调用方回退到 QScreen.grabWindow(0) 裁切。"""
    if pw <= 0 or ph <= 0:
        return None
    if (QApplication.platformName() or "").lower() == "offscreen":
        return None
    hdc = mdc = hbmp = old = None
    try:
        hdc = user32.GetDC(None)
        if not hdc:
            return None
        mdc = gdi32.CreateCompatibleDC(hdc)
        if not mdc:
            return None
        bih = _BIH32(40, pw, -ph, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mdc, ctypes.byref(bih), 0,
                                      ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            return None
        old = gdi32.SelectObject(mdc, hbmp)
        if not gdi32.BitBlt(mdc, 0, 0, pw, ph, hdc, px, py, _SRCCOPY):
            return None
        buf = (ctypes.c_uint8 * (pw * ph * 4)).from_address(bits.value)
        bgra = np.ctypeslib.as_array(buf).reshape(ph, pw, 4)
        return np.ascontiguousarray(bgra[:, :, 2::-1])   # BGRA → RGB（真拷贝）
    except Exception:
        return None
    finally:
        try:
            if mdc and old:
                gdi32.SelectObject(mdc, old)
            if hbmp:
                gdi32.DeleteObject(hbmp)
            if mdc:
                gdi32.DeleteDC(mdc)
            if hdc:
                user32.ReleaseDC(None, hdc)
        except Exception:
            pass


def _exclude_from_capture(widget, on: bool = True) -> bool:
    """把窗口从屏幕抓取里剔除（仅用于本地屏全屏重叠时的兜底，远程屏禁用）。"""
    try:
        return bool(user32.SetWindowDisplayAffinity(
            wintypes.HWND(int(widget.winId())),
            _WDA_EXCLUDEFROMCAPTURE if on else 0))
    except Exception:
        return False



# ---------------------------------------------------------------- 工具栏
class CaptureToolbar(QWidget):
    """现代极简悬浮工具栏（Light/Dark 双主题）；选中绘图工具时在第二栏展开色板/模糊切换。"""

    action = Signal(str)
    _TOOLS_WITH_COLOR = ("rect", "line", "arrow", "ellipse", "pen", "marker",
                         "text", "serial")
    _TOOLS_WITH_SUBBAR = _TOOLS_WITH_COLOR + ("mosaic",)
    # 工具名与图标名不同名的例外（icons 里翻译图标叫 nav_tr）
    _ICON_ALIAS = {"translate": "nav_tr"}

    def __init__(self, parent=None, color="#2563EB", width=_WIDTH_DEFAULT,
                 cfg=None, mosaic_mode="mosaic"):
        super().__init__(parent)
        self.setObjectName("capToolbar")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._t = theme.tokens(cfg)
        self._color = color
        self._width = _clamp_width(width)
        self._mosaic_mode = "blur" if mosaic_mode == "blur" else "mosaic"
        self._active_tool = None

        col = QVBoxLayout(self)
        col.setContentsMargins(6, 5, 6, 5)
        col.setSpacing(5)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self._tool_buttons = {}
        self._seps = []

        seq = [
            "rect", "ellipse", "line", "arrow", "pen", "marker", "text",
            "mosaic", "serial", "eraser", "sep",
            "undo", "redo", "sep",
            "longshot", "gif", "qrcode", "live_tr", "sep",
            "pin", "translate", "close", "save", "copy",
        ]
        tips = {
            "rect": "矩形", "line": "直线", "arrow": "箭头", "ellipse": "椭圆",
            "pen": "画笔", "marker": "马克笔", "mosaic": "马赛克 / 高斯模糊", "text": "文字",
            "serial": "标记序号（单击放置，序号自动递增）",
            "eraser": "橡皮擦", "save": "保存", "close": "关闭 (Esc)",
            "longshot": "长截图（滚动拼接，支持固定栏自动剔除）",
            "gif": "GIF 录制（选区固定，10fps）",
            "qrcode": "识别二维码 (Q)",
            "live_tr": "屏幕区域实时自动翻译",
            "pin": "贴图 (Ctrl+D)", "translate": "贴图并翻译（段落级原位译文）",
            "copy": "截图并复制 (Enter)",
            "undo": "撤销 (Ctrl+Z)", "redo": "重做 (Ctrl+Y)",
        }
        ic_color = self._t["text2"]
        for name in seq:
            if name == "sep":
                line = QWidget(self)
                line.setFixedSize(1, 18)
                line.setStyleSheet(f"background:{self._t['border']};")
                row.addWidget(line)
                self._seps.append(line)
                continue
            b = QToolButton(self)
            b.setFixedSize(28, 28)
            b.setIconSize(QSize(17, 17))
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(tips.get(name, name))
            b.setIcon(icon(self._ICON_ALIAS.get(name, name), ic_color, 18, 1.5))
            b.setProperty("tool", name)
            b.clicked.connect(self._on_btn_clicked)
            row.addWidget(b)
            self._tool_buttons[name] = b
        col.addLayout(row)

        # 第二栏：色板 + 粗细 / 马赛克模糊模式切换（按需展开）
        self.color_row = QWidget(self)
        crow = QHBoxLayout(self.color_row)
        crow.setContentsMargins(2, 2, 2, 0)
        crow.setSpacing(6)

        self._dots_box = QWidget(self.color_row)
        drow = QHBoxLayout(self._dots_box)
        drow.setContentsMargins(0, 0, 0, 0)
        drow.setSpacing(6)
        self._dots = {}
        for c in _COLORS[:8]:
            d = QToolButton(self._dots_box)
            d.setFixedSize(16, 16)
            d.setCursor(Qt.PointingHandCursor)
            d.setFocusPolicy(Qt.NoFocus)
            d.setToolTip("画笔颜色")
            d.setProperty("dot_color", c)
            d.clicked.connect(self._on_dot_clicked)
            drow.addWidget(d)
            self._dots[c] = d
        crow.addWidget(self._dots_box)

        # 马赛克 / 高斯模糊分段切换（仅选中 mosaic 工具时显示）
        self._mosaic_box = QWidget(self.color_row)
        mrow = QHBoxLayout(self._mosaic_box)
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.setSpacing(4)
        self._btn_mm_mosaic = QPushButton("马赛克", self._mosaic_box)
        self._btn_mm_blur = QPushButton("高斯模糊", self._mosaic_box)
        for btn, mode_key in ((self._btn_mm_mosaic, "mosaic"),
                              (self._btn_mm_blur, "blur")):
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setFixedHeight(22)
            btn.setProperty("mosaic_mode", mode_key)
            btn.clicked.connect(self._on_mosaic_mode_clicked)
            mrow.addWidget(btn)
        self._mosaic_box.hide()
        crow.addWidget(self._mosaic_box)

        # 线条粗细滑块（1-10）
        self.width_row = QWidget(self.color_row)
        wrow = QHBoxLayout(self.width_row)
        wrow.setContentsMargins(8, 0, 2, 0)
        wrow.setSpacing(5)
        self._wlabel = QLabel(str(self._width), self.width_row)
        self._wlabel.setFixedWidth(16)
        self._wlabel.setAlignment(Qt.AlignCenter)
        self._slider = QSlider(Qt.Horizontal, self.width_row)
        self._slider.setRange(_WIDTH_MIN, _WIDTH_MAX)
        self._slider.setValue(self._width)
        self._slider.setFixedSize(88, 16)
        self._slider.setCursor(Qt.PointingHandCursor)
        self._slider.setToolTip("线条粗细 1-10")
        self._slider.valueChanged.connect(self._on_width)
        wrow.addWidget(self._wlabel)
        wrow.addWidget(self._slider)
        self.width_row.hide()
        crow.addWidget(self.width_row)
        crow.addStretch(1)
        col.addWidget(self.color_row)
        self.color_row.hide()

        eff = QGraphicsDropShadowEffect(self)
        eff.setBlurRadius(20)
        eff.setOffset(0, 4)
        eff.setColor(self._t["toolbar_shadow"])
        self.setGraphicsEffect(eff)
        self._apply_theme_styles()
        self.adjustSize()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor(self._t["toolbar_border"]), 1))
        p.setBrush(QColor(self._t["toolbar_bg"]))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 10, 10)
        p.end()

    def _apply_theme_styles(self):
        t = self._t
        self._wlabel.setStyleSheet(
            f"color:{t['text2']};font-size:11px;font-family:{theme.FONT_MONO};")
        self._slider.setStyleSheet(
            "QSlider{background:transparent;}"
            f"QSlider::groove:horizontal{{height:4px;background:{t['border']};border-radius:2px;}}"
            f"QSlider::sub-page:horizontal{{background:{t['accent']};border-radius:2px;}}"
            f"QSlider::handle:horizontal{{width:12px;height:12px;margin:-5px 0;"
            f"background:{t['card']};border:2px solid {t['accent']};border-radius:7px;}}")
        self.setStyleSheet(
            f"QToolButton{{border:none;border-radius:7px;padding:2px;background:transparent;}}"
            f"QToolButton:hover{{background:{t['toolbar_btn_hover']};}}"
            f"QToolButton[active=\"true\"]{{background:{t['toolbar_active']};}}"
            f"QToolButton:disabled{{color:{t['muted']};}}")
        self._update_dots()
        self._update_mosaic_pills()
        self._refresh_icons()

    def _refresh_icons(self):
        t = self._t
        for n, b in self._tool_buttons.items():
            active = (n == self._active_tool)
            col = t["accent"] if active else t["text2"]
            ic_name = self._ICON_ALIAS.get(n, n)
            if n == "mosaic" and self._mosaic_mode == "blur":
                ic_name = "blur"
            b.setIcon(icon(ic_name, col, 18, 1.5))

    def _on_btn_clicked(self):
        btn = self.sender()
        if btn is not None:
            n = btn.property("tool")
            if n:
                self.action.emit(str(n))

    def _on_dot_clicked(self):
        btn = self.sender()
        if btn is not None:
            c = btn.property("dot_color")
            if c:
                self._pick(str(c))

    def _on_mosaic_mode_clicked(self):
        btn = self.sender()
        if btn is not None:
            m = btn.property("mosaic_mode")
            if m in ("mosaic", "blur"):
                self.set_mosaic_mode(m)
                self.action.emit("mosaic_mode:" + m)

    def set_mosaic_mode(self, mode: str):
        self._mosaic_mode = "blur" if mode == "blur" else "mosaic"
        self._update_mosaic_pills()
        self._refresh_icons()

    def _update_mosaic_pills(self):
        t = self._t
        for btn, key in ((self._btn_mm_mosaic, "mosaic"),
                         (self._btn_mm_blur, "blur")):
            on = (self._mosaic_mode == key)
            if on:
                btn.setStyleSheet(
                    f"QPushButton{{background:{t['toolbar_active']};color:{t['accent']};"
                    f"border:1px solid {t['accent']};border-radius:6px;"
                    f"padding:0 10px;font-size:11px;font-weight:600;font-family:{theme.FONT_UI};}}")
            else:
                btn.setStyleSheet(
                    f"QPushButton{{background:transparent;color:{t['text2']};"
                    f"border:1px solid {t['border']};border-radius:6px;"
                    f"padding:0 10px;font-size:11px;font-family:{theme.FONT_UI};}}"
                    f"QPushButton:hover{{background:{t['toolbar_btn_hover']};}}")

    def _pick(self, c):
        self._color = c
        self._update_dots()
        self.action.emit("color:" + c)

    def set_current_color(self, c):
        self._color = c
        self._update_dots()

    def _on_width(self, v):
        self._width = _clamp_width(v)
        self._wlabel.setText(str(self._width))
        self.action.emit(f"width:{self._width}")

    def set_current_width(self, w):
        w = _clamp_width(w)
        self._width = w
        self._wlabel.setText(str(w))
        if self._slider.value() != w:
            self._slider.blockSignals(True)
            self._slider.setValue(w)
            self._slider.blockSignals(False)

    def _update_dots(self):
        t = self._t
        is_dark = (t["name"] == "dark")
        for c, d in self._dots.items():
            lum = QColor(c).lightness()
            if c == self._color:
                ring = t["accent"]
                bw = 2
            elif (not is_dark and lum > 220) or (is_dark and lum < 55):
                ring = t["border_strong"]
                bw = 1
            else:
                ring = "transparent"
                bw = 2
            d.setStyleSheet(
                f"QToolButton{{background:{c};border-radius:8px;"
                f"border:{bw}px solid {ring};}}")

    def highlight_tool(self, name):
        self._active_tool = name
        t = self._t
        for n, b in self._tool_buttons.items():
            on = (n == name)
            b.setProperty("active", "true" if on else "false")
            b.setStyleSheet(
                f"background:{t['toolbar_active']};border-radius:7px;" if on else "")
        self._refresh_icons()
        is_mosaic = (name == "mosaic")
        self._dots_box.setVisible(name in self._TOOLS_WITH_COLOR)
        self._mosaic_box.setVisible(is_mosaic)
        self.width_row.setVisible(name in _WIDTH_TOOLS)
        self.color_row.setVisible(name in self._TOOLS_WITH_SUBBAR)
        self.adjustSize()

# ---------------------------------------------------------------- 长截图预览窗
class LongshotPreview(QWidget):
    """长截图侧边预览（参照 PixPin）：
    首次打开按**选区比例**定缩放比，内容增长时沿拼接方向延伸；面板内自动
    滚动跟随当前视口，绿框标出视口段。鼠标移上去时整窗变淡并**点击穿透**
    （按住 Alt 悬停可临时解除穿透以拖拽首尾裁切线，或用 `[` / `]` 键微调裁切）。"""

    trim_changed = Signal(float, float)

    V_W = 204                    # 竖向面板宽度（内容 200 + 边框/边距 4）
    MAX_W = 460                  # 横向面板最大宽度：长图变长时固定住，内部滚动
    MAX_H = 560                  # 竖向面板最大高度
    CAP_V_W = 200                # 竖向目标内容宽（缩放基准）
    CAP_H_H = 150                # 横向目标内容高（缩放基准，用户要求再缩小）
    HOVER_OPACITY = 0.22         # 悬停时的不透明度
    PAD = 4                      # 上下边距合计（contentsMargins 2+2）

    def __init__(self, target_screen=None, cfg=None):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("SnapPin 长截图预览")
        self._target_screen = target_screen
        self._t = theme.tokens(cfg)
        self._v_w = self.V_W
        self._cap_v_w = self.CAP_V_W
        self._trim_top = 0.0     # 首部裁切比例 0.0..0.45
        self._trim_bottom = 0.0  # 尾部裁切比例 0.0..0.45
        self._trim_drag = None   # "top" | "bottom" | None
        # 透明背景 + 自绘 1px 细边框：面板里不出现任何深色底衬（黑边）
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        col = QVBoxLayout(self)
        col.setContentsMargins(2, 2, 2, 2)     # 只给边框留位置，内容贴边
        col.setSpacing(0)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(False)
        self.scroll.setFocusPolicy(Qt.NoFocus)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        self.scroll.viewport().setStyleSheet("background:transparent;")
        self.scroll.viewport().setAutoFillBackground(False)
        self.lab = QLabel()
        self.lab.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.lab.setStyleSheet(
            f"background:transparent;color:{self._t['muted']};font-size:11px;")
        self.lab.setAttribute(Qt.WA_TranslucentBackground, True)
        self.lab.setText("滚动页面\n开始拼接")
        self.lab.resize(160, 200)
        self.scroll.setWidget(self.lab)
        col.addWidget(self.scroll, 1)
        self.status = QLabel("")
        self.status.setAlignment(Qt.AlignHCenter)
        self.status.setStyleSheet(
            f"color:{self._t['muted']};font-size:10px;background:transparent;padding-top:1px;")
        col.addWidget(self.status)
        self._hdir = False
        self._frozen = False
        self._scale = 0.25
        self._hovered = False
        self.setFixedSize(self.V_W, 180)
        self._hover_timer = QTimer(self, interval=90)
        self._hover_timer.timeout.connect(self._check_hover)
        self._hover_timer.start()

    # ---------------------------------------------------------- 首尾裁切
    def set_trim_ratios(self, top: float, bottom: float):
        top = max(0.0, min(0.45, float(top)))
        bottom = max(0.0, min(0.45, float(bottom)))
        if top + bottom > 0.85:
            bottom = max(0.0, 0.85 - top)
        if abs(top - self._trim_top) > 1e-4 or abs(bottom - self._trim_bottom) > 1e-4:
            self._trim_top = top
            self._trim_bottom = bottom
            self.trim_changed.emit(self._trim_top, self._trim_bottom)

    def reset_trim(self):
        self.set_trim_ratios(0.0, 0.0)

    def trim_rows(self, total_len: int):
        """将比例转为实际拼接轴裁切行/列数 (trim_top, trim_bottom)。"""
        if total_len <= 2:
            return 0, 0
        t = int(round(total_len * self._trim_top))
        b = int(round(total_len * self._trim_bottom))
        if t + b >= total_len - 2:
            b = max(0, total_len - 2 - t)
        return max(0, t), max(0, b)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and (QApplication.keyboardModifiers() & Qt.AltModifier):
            pos = e.position().toPoint()
            if self._hdir:
                span = max(1, self.width())
                self._trim_drag = "top" if pos.x() < span // 2 else "bottom"
            else:
                span = max(1, self.height())
                self._trim_drag = "top" if pos.y() < span // 2 else "bottom"
            self._apply_trim_drag(pos)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._trim_drag and (e.buttons() & Qt.LeftButton):
            self._apply_trim_drag(e.position().toPoint())
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._trim_drag:
            self._trim_drag = None
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def _apply_trim_drag(self, pos: QPoint):
        if self._hdir:
            span = max(1, self.width() - self.PAD)
            coord = max(0, min(span, pos.x() - 2))
        else:
            span = max(1, self.height() - self.PAD)
            coord = max(0, min(span, pos.y() - 2))
        if self._trim_drag == "top":
            self.set_trim_ratios(coord / span, self._trim_bottom)
        else:
            self.set_trim_ratios(self._trim_top, (span - coord) / span)

    # ---------------------------------------------------------- 悬停穿透
    def _check_hover(self):
        if not self.isVisible():
            return
        # 按住 Alt 时临时解除穿透，允许直接拖拽首尾裁切手柄
        alt_down = bool(QApplication.keyboardModifiers() & Qt.AltModifier)
        inside = self.frameGeometry().contains(QCursor.pos()) and not alt_down and not self._trim_drag
        if inside == self._hovered:
            return
        self._hovered = inside
        self.setWindowOpacity(self.HOVER_OPACITY if inside else 1.0)
        self._set_click_through(inside)

    def _set_click_through(self, on: bool):
        """切 WS_EX_TRANSPARENT：预览窗盖住滚动条时，点击/滚轮落到下面窗口。"""
        try:
            hwnd = wintypes.HWND(int(self.winId()))
            user32.GetWindowLongW.restype = ctypes.c_long
            user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int,
                                              ctypes.c_long]
            GWL_EXSTYLE = -20
            WS_EX_TRANSPARENT = 0x00000020
            ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            new = (ex | WS_EX_TRANSPARENT) if on else (ex & ~WS_EX_TRANSPARENT)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new)
        except Exception:
            pass

    def freeze(self, hdir: bool, sel_w: int, sel_h: int, max_v_w: int = 0):
        """首次打开只确定**缩放比**：按选区尺寸等比铺满面板的跨轴。

        缩放比一经确定不再变（内容只沿拼接方向延伸），保证长图不被压扁。
        当选区两侧边距略窄时，允许将竖向预览宽度适度收窄（≥116px）以完全避开选区。"""
        if self._frozen:
            return
        self._hdir = hdir
        if not hdir:
            if 116 <= max_v_w < self.V_W:
                self._v_w = int(max_v_w)
                self._cap_v_w = self._v_w - self.PAD
            else:
                self._v_w = self.V_W
                self._cap_v_w = self.CAP_V_W
            self._scale = self._cap_v_w / max(1, sel_w)
        else:
            self._scale = self.CAP_H_H / max(1, sel_h)
        self._frozen = True

    def unfreeze(self):
        self._frozen = False
        self._v_w = self.V_W
        self._cap_v_w = self.CAP_V_W
        self._trim_top = 0.0
        self._trim_bottom = 0.0

    def inner_wh(self):
        """面板内已给状态行留白后的可用尺寸。"""
        if self._hdir:
            return max(1, self.width() - 16), max(1, self.height() - 52)
        return max(1, self.width() - 16), max(1, self.height() - 52)

    def set_pix(self, pix, note: str = "", vp=None):
        """pix 已按固定比例缩好；vp=(视口起,视口止) 为 pix 坐标区间。
        图像只延伸不改比例，面板滚动跟随视口；存在首尾裁切时绘制暗遮罩与裁切线。"""
        if pix is None or pix.isNull():
            return
        if self._trim_top > 0.0 or self._trim_bottom > 0.0:
            pix = QPixmap(pix)
            p = QPainter(pix)
            shade = QColor(15, 23, 42, 130)
            line_pen = QPen(QColor(self._t["accent"]), 2)
            pw, ph = pix.width(), pix.height()
            if self._hdir:
                x0 = int(round(pw * self._trim_top))
                x1 = pw - int(round(pw * self._trim_bottom))
                if x0 > 0:
                    p.fillRect(0, 0, x0, ph, shade)
                    p.setPen(line_pen)
                    p.drawLine(x0, 0, x0, ph)
                if x1 < pw:
                    p.fillRect(x1, 0, pw - x1, ph, shade)
                    p.setPen(line_pen)
                    p.drawLine(x1, 0, x1, ph)
            else:
                y0 = int(round(ph * self._trim_top))
                y1 = ph - int(round(ph * self._trim_bottom))
                if y0 > 0:
                    p.fillRect(0, 0, pw, y0, shade)
                    p.setPen(line_pen)
                    p.drawLine(0, y0, pw, y0)
                if y1 < ph:
                    p.fillRect(0, y1, pw, ph - y1, shade)
                    p.setPen(line_pen)
                    p.drawLine(0, y1, pw, y1)
            p.end()
        self.lab.setPixmap(pix)
        self.lab.resize(max(1, pix.width()), max(1, pix.height()))
        scr = self._target_screen or self.screen() or QApplication.primaryScreen()
        g = scr.availableGeometry() if scr else None
        if self._hdir:
            avail = (g.width() - 60) if g else self.MAX_W
            w = min(pix.width() + self.PAD, max(120, avail))
            self.setFixedSize(w, pix.height() + self.PAD)
        else:
            avail = (g.height() - 90) if g else self.MAX_H
            h = min(pix.height() + self.PAD, self.MAX_H, avail)
            self.setFixedSize(self._v_w, max(24, h))
        sb = (self.scroll.horizontalScrollBar() if self._hdir
              else self.scroll.verticalScrollBar())
        span = (self.scroll.viewport().width() if self._hdir
                else self.scroll.viewport().height())
        if vp and vp[1] > vp[0]:
            sb.setValue(max(0, min(sb.maximum(), int(vp[1] - span))))
        if note:
            self.status.setText(note)
            self.status.show()
        else:
            self.status.hide()

    def closeEvent(self, ev):
        if getattr(self, "_hover_timer", None) is not None:
            self._hover_timer.stop()
        super().closeEvent(ev)

    def paintEvent(self, _):
        """只画 1px 细边框，不铺任何底色——面板贴在网页上时不出黑边。"""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor(self._t["toolbar_border"]), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 8, 8)
        p.end()

    def clear(self):
        self.lab.clear()
        self.lab.setText("滚动页面\n开始拼接")
        self.status.hide()

    def placeholder_off(self):
        self.lab.setText("")


# ---------------------------------------------------------------- 长截图工具栏
class LongshotToolbar(QWidget):
    """长截图专用工具栏（全图标，与 CaptureToolbar 完全同源的 Light/Dark 视觉语言）：
    [宽 × 高] | [钉图][译图][取消][保存][复制] | [方向][↑][↓] | [完成]"""

    sig_dir = Signal()
    sig_auto = Signal(int)      # +1 向下自动滚 / -1 向上自动滚（重复点击=停止）
    sig_close = Signal()
    sig_save = Signal()
    sig_copy = Signal()
    sig_finish = Signal()
    sig_pin = Signal()
    sig_pin_translate = Signal()        # 钉图并翻译

    def __init__(self, parent=None, cfg=None):
        super().__init__(parent)
        self.setObjectName("lsBar")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._t = theme.tokens(cfg)
        self.ICON_COLOR = self._t["text2"]
        self._btn_qss = (
            "QToolButton{border:none;border-radius:7px;padding:2px;background:transparent;}"
            f"QToolButton:hover{{background:{self._t['toolbar_btn_hover']};}}"
            f"QToolButton:pressed{{background:{self._t['active_bg']};}}")
        self._btn_run_qss = (
            f"QToolButton{{border:none;border-radius:7px;background:{self._t['danger_bg']};}}"
            f"QToolButton:hover{{background:{self._t['danger_bg']};}}")
        self._dir = "v"
        self._w = self._h = 0
        self._flash_timer = QTimer(self, singleShot=True)
        self._flash_timer.timeout.connect(self._restore_size_label)

        row = QHBoxLayout(self)
        row.setContentsMargins(6, 5, 6, 5)
        row.setSpacing(2)
        self.size_lab = QLabel("0 × 0", self)
        self.size_lab.setStyleSheet(
            f"background:{self._t['raised']};color:{self._t['text2']};border-radius:6px;"
            f"padding:3px 9px;font-size:11px;font-weight:600;"
            f"font-family:{theme.FONT_MONO};")
        row.addWidget(self.size_lab)
        row.addWidget(self._sep())

        def ibtn(name, tip, color=None):
            b = QToolButton(self)
            b.setIcon(icon(name, color or self.ICON_COLOR, 18, 1.5))
            b.setIconSize(QSize(17, 17))
            b.setFixedSize(28, 28)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(tip)
            b.setStyleSheet(self._btn_qss)
            return b

        self.btn_pin = ibtn("pin", "钉到桌面")
        self.btn_translate = ibtn("nav_tr", "钉到桌面并翻译")
        self.btn_close = ibtn("close", "取消长截图 (Esc)")
        self.btn_save = ibtn("save", "保存为图片")
        self.btn_copy = ibtn("copy", "复制到剪贴板")
        self.btn_ok = ibtn("check", "完成并复制 (Enter)", self._t["accent_fg"])
        self.btn_ok.setStyleSheet(
            f"QToolButton{{border:none;border-radius:7px;background:{self._t['accent']};}}"
            f"QToolButton:hover{{background:{self._t['accent_hover']};}}"
            f"QToolButton:pressed{{background:{self._t['accent_press']};}}")
        for b in (self.btn_pin, self.btn_translate, self.btn_close,
                  self.btn_save, self.btn_copy):
            row.addWidget(b)
        row.addWidget(self._sep())
        self.btn_dir = ibtn("dir_v", "切换到横向拼接")
        self.btn_up = ibtn("auto_up", "自动向上滚动拼接")
        self.btn_down = ibtn("auto_down", "自动向下滚动拼接")
        for b in (self.btn_dir, self.btn_up, self.btn_down):
            row.addWidget(b)
        row.addWidget(self._sep())
        row.addWidget(self.btn_ok)

        self.btn_pin.clicked.connect(self.sig_pin.emit)
        self.btn_translate.clicked.connect(self.sig_pin_translate.emit)
        self.btn_save.clicked.connect(self.sig_save.emit)
        self.btn_copy.clicked.connect(self.sig_copy.emit)
        self.btn_ok.clicked.connect(self.sig_finish.emit)
        self.btn_dir.clicked.connect(self._emit_dir)
        self.btn_up.clicked.connect(self._emit_auto_up)
        self.btn_down.clicked.connect(self._emit_auto_down)
        self.btn_close.clicked.connect(self.sig_close.emit)
        for w in [self] + self.findChildren(QToolButton):
            w.installEventFilter(self)
        eff = QGraphicsDropShadowEffect(self)
        eff.setBlurRadius(20)
        eff.setOffset(0, 4)
        eff.setColor(self._t["toolbar_shadow"])
        self.setGraphicsEffect(eff)

    def _emit_dir(self):
        self.sig_dir.emit()

    def _emit_auto_up(self):
        self.sig_auto.emit(-1)

    def _emit_auto_down(self):
        self.sig_auto.emit(1)

    def _restore_size_label(self):
        self.set_size(self._w, self._h)

    def paintEvent(self, _):
        """与 CaptureToolbar 一致的 10px 精致圆角胶囊（支持浅/深色主题）。"""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        bg = QColor(self._t["toolbar_bg"])
        bg.setAlpha(242)
        p.setPen(QPen(QColor(self._t["toolbar_border"]), 1))
        p.setBrush(bg)
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 10, 10)
        p.end()

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.ToolTip:
            return True
        return super().eventFilter(obj, ev)

    def _sep(self):
        w = QWidget(self)
        w.setFixedSize(1, 18)
        w.setStyleSheet(f"background:{self._t['border']};")
        return w

    def set_dir(self, d: str):
        self._dir = d
        vertical = d == "v"
        self.btn_dir.setIcon(icon("dir_h" if vertical else "dir_v",
                                  self.ICON_COLOR, 18, 1.5))
        self.btn_dir.setToolTip("切换到横向拼接" if vertical else "切换到竖向拼接")

    def set_auto(self, direction: int):
        for b, d, name in ((self.btn_up, -1, "auto_up"),
                           (self.btn_down, 1, "auto_down")):
            running = direction == d
            b.setProperty("running", running)
            if running:
                b.setIcon(icon("stop", self._t["danger"], 17, 1.5))
                b.setStyleSheet(self._btn_run_qss)
            else:
                b.setIcon(icon(name, self.ICON_COLOR, 18, 1.5))
                b.setStyleSheet(self._btn_qss)

    def set_size(self, w: int, h: int):
        self._w, self._h = w, h
        text = f"{w} × {h}"
        if self._flash_timer is not None and self._flash_timer.isActive():
            return
        if text == self.size_lab.text():
            return
        self.size_lab.setText(text)
        self.size_lab.adjustSize()
        self.adjustSize()

    def flash(self, msg: str, ms: int = 2000):
        self.size_lab.setText(msg)
        self.size_lab.adjustSize()
        self._flash_timer.start(ms)

    def clear_flash(self):
        if self._flash_timer is not None and self._flash_timer.isActive():
            self._flash_timer.stop()
        self.set_size(self._w, self._h)


# ---------------------------------------------------------------- 屏幕区域实时翻译浮窗
class _LiveRegionFrame(QWidget):
    """屏幕区域实时翻译的选区框（纯点击穿透，仅标出监控区域）。"""

    def __init__(self, rect: QRect, color: str):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._color = color
        pad = 3
        self.setGeometry(rect.adjusted(-pad, -pad, pad, pad))
        self.show()
        try:
            hwnd = wintypes.HWND(int(self.winId()))
            ex = user32.GetWindowLongW(hwnd, -20)
            user32.SetWindowLongW(hwnd, -20, ex | 0x20)
        except Exception:
            pass

    def paintEvent(self, _):
        p = QPainter(self)
        pen = QPen(QColor(self._color), 2, Qt.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))
        p.end()


_LIVE_LANGS = (
    ("zh-CN", "简体中文"),
    ("zh-TW", "繁體中文"),
    ("en", "English"),
    ("ja", "日本語"),
    ("ko", "한국어"),
)


def _visual_weight(text: str) -> float:
    """估算文本的视觉宽度权重（CJK 宽字符 2、ASCII/空格 1）。"""
    w = 0.0
    for ch in text or "":
        w += 2.0 if ord(ch) > 0x2E80 else 1.0
    return max(1.0, w)


def _split_translation_to_lines(translated: str, src_lines: list[dict]) -> list[str]:
    """按语义整体翻译后，把译文按原图每一行的视觉权重与标点/词边界拆回对应行数。"""
    tr = " ".join((translated or "").splitlines()).strip()
    n = len(src_lines or [])
    if not tr:
        return []
    if n <= 1:
        return [tr]
    weights = [_visual_weight(ln.get("text", "")) for ln in src_lines]
    total_w = sum(weights)
    tr_w = _visual_weight(tr)
    if tr_w < n * 3.0:
        return [tr]

    prefix = [0.0]
    for ch in tr:
        prefix.append(prefix[-1] + (2.0 if ord(ch) > 0x2E80 else 1.0))
    L = len(tr)
    full_w = prefix[-1]
    strong_brks = set("，。；：！？,.;:!?")
    soft_brks = set("、 ")

    cuts = [0]
    acc_ratio = 0.0
    for i in range(n - 1):
        acc_ratio += weights[i] / total_w
        target_w = full_w * acc_ratio
        prev = cuts[-1] + 1
        max_pos = L - (n - 1 - i)
        if prev >= max_pos:
            cuts.append(max(cuts[-1], min(L, max_pos)))
            continue
        best_idx = min(range(prev, max_pos + 1), key=lambda k: abs(prefix[k] - target_w))
        win = max(6, int(L / n * 0.32))
        lo = max(prev, best_idx - win)
        hi = min(max_pos, best_idx + win)
        chosen = best_idx
        best_score = 1e9
        for k in range(lo, hi + 1):
            ch_prev = tr[k - 1]
            ch_cur = tr[k] if k < L else ""
            if ch_prev in strong_brks:
                penalty = 0.0
            elif ch_prev in soft_brks or ch_cur == " ":
                penalty = 1.6
            elif ord(ch_prev) <= 127 and ord(ch_cur) <= 127 and ch_prev.isalnum() and ch_cur.isalnum():
                penalty = 14.0
            else:
                penalty = 4.2
            score = abs(prefix[k] - target_w) + penalty
            if score < best_score:
                best_score = score
                chosen = k
        cuts.append(chosen)
    cuts.append(L)

    out = []
    for a, b in zip(cuts, cuts[1:]):
        seg = tr[a:b].strip()
        if seg:
            out.append(seg)
    return out or [tr]


def _format_live_translated(paras: list[dict], results: list[str]) -> str:
    """把整段翻译结果按原始截图的段落与行数排版回实时翻译窗。"""
    blocks = []
    for p, tr in zip(paras or [], results or []):
        if not (tr or "").strip():
            continue
        lines = _split_translation_to_lines(tr, p.get("lines") or [])
        if lines:
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks).strip()


class _QrResultDialog(QWidget):
    """Apple HIG 风格二维码识别结果浮窗（浅/深双主题，无边框圆角卡片，可划选复制）。"""

    def __init__(self, text: str, cfg: dict = None):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._text = text or ""
        self._is_url = self._text.lower().startswith(("http://", "https://"))
        self._t = theme.tokens(cfg)
        self._drag_off: QPoint | None = None
        t = self._t

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        card = QFrame(self)
        card.setObjectName("qrCard")
        card.setFixedWidth(408)
        card.setStyleSheet(
            f"#qrCard{{background:{t['card']};border:1px solid {t['border_strong']};"
            f"border-radius:14px;font-family:{theme.FONT_UI};}}")
        outer.addWidget(card)

        col = QVBoxLayout(card)
        col.setContentsMargins(18, 16, 16, 16)
        col.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        badge_ic = QLabel(card)
        badge_ic.setFixedSize(26, 26)
        badge_ic.setAlignment(Qt.AlignCenter)
        badge_ic.setPixmap(icon("qrcode", t["accent_fg"], 15, 1.8).pixmap(15, 15))
        badge_ic.setStyleSheet(
            f"background:{t['accent']};border-radius:7px;border:none;")
        hdr.addWidget(badge_ic)

        title = QLabel("二维码识别结果", card)
        title.setStyleSheet(
            f"font-size:14px;font-weight:700;color:{t['text']};background:transparent;border:none;")
        hdr.addWidget(title)

        copied_pill = QLabel("✓ 已复制", card)
        copied_pill.setStyleSheet(
            f"font-size:11px;font-weight:600;color:{t['success']};"
            f"background:{t['success_bg']};border-radius:6px;padding:2px 8px;border:none;")
        hdr.addWidget(copied_pill)
        hdr.addStretch(1)

        btn_x = QToolButton(card)
        btn_x.setIcon(icon("close", t["muted"], 14, 1.6))
        btn_x.setIconSize(QSize(13, 13))
        btn_x.setFixedSize(26, 26)
        btn_x.setCursor(Qt.PointingHandCursor)
        btn_x.setFocusPolicy(Qt.NoFocus)
        btn_x.setStyleSheet(
            f"QToolButton{{border:none;border-radius:7px;background:transparent;}}"
            f"QToolButton:hover{{background:{t['hover']};}}")
        btn_x.clicked.connect(self.close)
        hdr.addWidget(btn_x)
        col.addLayout(hdr)

        self._edit = QTextEdit(card)
        self._edit.setReadOnly(True)
        self._edit.setPlainText(self._text)
        self._edit.viewport().setCursor(Qt.IBeamCursor)
        self._edit.setFrameShape(QFrame.NoFrame)
        self._edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._edit.setStyleSheet(
            f"QTextEdit{{background:{t['raised']};color:{t['accent'] if self._is_url else t['text']};"
            f"border:1px solid {t['border']};border-radius:9px;padding:8px 10px;"
            f"font-size:12.5px;font-family:{theme.FONT_MONO if self._is_url else theme.FONT_UI};}}")
        self._edit.ensurePolished()
        fm = self._edit.fontMetrics()
        lines_est = max(1, (fm.horizontalAdvance(self._text) + 335) // 336)
        lines_est = max(lines_est, len(self._text.splitlines()))
        self._edit.setFixedHeight(max(44, min(160, lines_est * fm.lineSpacing() + 26)))
        col.addWidget(self._edit)

        btns = QHBoxLayout()
        btns.setContentsMargins(0, 0, 0, 0)
        btns.setSpacing(8)
        btns.addStretch(1)

        btn_close = QPushButton("关闭", card)
        btn_close.setCursor(Qt.PointingHandCursor)
        btn_close.setFocusPolicy(Qt.NoFocus)
        btn_close.setFixedHeight(32)
        btn_close.setStyleSheet(
            f"QPushButton{{background:transparent;color:{t['text2']};"
            f"border:1px solid {t['border_strong']};border-radius:8px;padding:0 16px;"
            f"font-size:12.5px;font-weight:500;}}"
            f"QPushButton:hover{{background:{t['hover']};color:{t['text']};}}")
        btn_close.clicked.connect(self.close)

        self._btn_copy = QPushButton("再次复制", card)
        self._btn_copy.setCursor(Qt.PointingHandCursor)
        self._btn_copy.setFocusPolicy(Qt.NoFocus)
        self._btn_copy.setFixedHeight(32)
        self._btn_copy.setStyleSheet(
            f"QPushButton{{background:{t['raised'] if self._is_url else t['accent']};"
            f"color:{t['text'] if self._is_url else t['accent_fg']};"
            f"border:{'1px solid ' + t['border_strong'] if self._is_url else 'none'};"
            f"border-radius:8px;padding:0 16px;font-size:12.5px;font-weight:600;}}"
            f"QPushButton:hover{{background:{t['hover'] if self._is_url else t['accent_hover']};}}")
        self._btn_copy.clicked.connect(self._copy_again)

        btns.addWidget(btn_close)
        btns.addWidget(self._btn_copy)

        if self._is_url:
            btn_open = QPushButton("打开链接", card)
            btn_open.setCursor(Qt.PointingHandCursor)
            btn_open.setFocusPolicy(Qt.NoFocus)
            btn_open.setFixedHeight(32)
            btn_open.setStyleSheet(
                f"QPushButton{{background:{t['accent']};color:{t['accent_fg']};"
                f"border:none;border-radius:8px;padding:0 18px;"
                f"font-size:12.5px;font-weight:600;}}"
                f"QPushButton:hover{{background:{t['accent_hover']};}}")
            btn_open.clicked.connect(self._open_url)
            btns.addWidget(btn_open)

        col.addLayout(btns)
        self.adjustSize()
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.close)
        if self._is_url:
            QShortcut(QKeySequence(Qt.Key_Return), self, activated=self._open_url)
            QShortcut(QKeySequence(Qt.Key_Enter), self, activated=self._open_url)

        scr = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        ag = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)
        self.move(ag.center().x() - self.width() // 2, ag.center().y() - self.height() // 2)

    def _copy_again(self):
        sel = self._edit.textCursor().selectedText().strip()
        QApplication.clipboard().setText(sel or self._text)
        self._btn_copy.setText("✓ 已复制")
        QTimer.singleShot(900, lambda: self._btn_copy.setText("再次复制") if not self.isHidden() else None)

    def _open_url(self):
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl(self._text))
        self.close()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_off = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_off is not None and (e.buttons() & Qt.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag_off)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._drag_off is not None:
            self._drag_off = None
            e.accept()
            return
        super().mouseReleaseEvent(e)


_QR_RESULTS = []   # 防止无父窗口的结果卡片被提前 GC


def _show_qr_result(text: str, cfg: dict = None):
    dlg = _QrResultDialog(text, cfg)
    _QR_RESULTS.append(dlg)
    dlg.destroyed.connect(lambda: _QR_RESULTS.remove(dlg) if dlg in _QR_RESULTS else None)
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    return dlg


class LiveTranslateOverlay(QWidget):
    """屏幕区域实时自动翻译浮窗：自动监测区域变化 → OCR → 独立通道译文展示。

    支持顶栏临时切换目标语言（不影响全局配置）、手动刷新、暂停与直接划选复制。"""

    def __init__(self, phys_rect: tuple, glob_rect: QRect, cfg: dict,
                 ocr_runner=None, translator=None, target_screen=None):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.ArrowCursor)
        self._phys = phys_rect          # (px, py, pw, ph)
        self._glob = QRect(glob_rect)
        self._screen = target_screen or QApplication.screenAt(glob_rect.center()) or QApplication.primaryScreen()
        self._cfg = cfg or {}
        self._t = theme.tokens(self._cfg)
        self._target_lang = self._cfg.get("translate", {}).get("target", "zh-CN")
        self._ocr = ocr_runner
        # 使用独立 TranslateClient 实例（除非测试显式注入），避免和贴图翻译互相抢占 busy()
        self._tr = translator
        self._ocr_hooked = False
        self._tr_hooked = False
        self._closed = False
        self._paused = False
        self._busy = False
        self._need_ocr = True           # 首帧必触发；若 OCR 正忙则保持 True 下拍自动重试
        self._last_thumb = None
        self._pending_change_t = 0.0
        self._last_src = ""
        self._last_key = ""
        self._cache = {}                # (target_lang, src) -> dst 缓存（上限 32）
        self._drag_off = None
        self._frame = _LiveRegionFrame(glob_rect, self._t["accent"])

        for old in list(_LIVE_TRANSLATORS):
            try:
                old.close()
            except Exception:
                pass
        _LIVE_TRANSLATORS.append(self)
        self.destroyed.connect(self._drop_ref)

        self.resize(max(360, min(560, glob_rect.width() + 24)), 166)
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        card = QFrame(self)
        card.setObjectName("liveCard")
        eff = QGraphicsDropShadowEffect(card)
        eff.setBlurRadius(20)
        eff.setOffset(0, 4)
        eff.setColor(self._t["shadow"])
        card.setGraphicsEffect(eff)
        root.addWidget(card)

        col = QVBoxLayout(card)
        col.setContentsMargins(12, 8, 12, 10)
        col.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self._badge = QLabel("● 实时翻译", card)
        self._badge.setStyleSheet(
            f"color:{self._t['accent']};font-size:11.5px;font-weight:600;"
            f"font-family:{theme.FONT_UI};")
        hdr.addWidget(self._badge)
        hdr.addStretch(1)

        # 独立目标语言选择器（不影响全局设置）
        self._lang_cb = theme.ModernComboBox(self._t, card)
        self._lang_cb.setFixedHeight(24)
        self._lang_cb.setMinimumWidth(86)
        for code, label in _LIVE_LANGS:
            self._lang_cb.addItem(label, code)
        idx = next((i for i, (c, _) in enumerate(_LIVE_LANGS) if c == self._target_lang), 0)
        self._lang_cb.setCurrentIndex(idx)
        self._lang_cb.setStyleSheet(
            f"QComboBox{{background:{self._t['raised']};color:{self._t['text']};"
            f"border:1px solid {self._t['border']};border-radius:6px;"
            f"padding:1px 22px 1px 8px;font-size:11px;font-family:{theme.FONT_UI};}}"
            f"QComboBox::drop-down{{border:none;width:18px;background:transparent;}}"
            f"QComboBox::down-arrow{{image:none;border:none;}}"
            f"QComboBox QAbstractItemView{{background:{self._t['card']};color:{self._t['text']};"
            f"border:1px solid {self._t['border_strong']};border-radius:8px;outline:0;padding:3px;}}"
            f"QComboBox QAbstractItemView::item{{background:{self._t['card']};color:{self._t['text']};"
            f"min-height:24px;padding:2px 8px;border-radius:5px;border:none;}}"
            f"QComboBox QAbstractItemView::item:hover{{background:{self._t['hover']};}}"
            f"QComboBox QAbstractItemView::item:selected{{background:{self._t['accent']};color:{self._t['accent_fg']};}}")
        self._lang_cb.currentIndexChanged.connect(self._on_lang_changed)
        hdr.addWidget(self._lang_cb)

        self._btn_refresh = QPushButton("刷新", card)
        self._btn_pause = QPushButton("暂停", card)
        self._btn_copy = QPushButton("复制", card)
        for b in (self._btn_refresh, self._btn_pause, self._btn_copy):
            b.setFixedHeight(24)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setStyleSheet(
                f"QPushButton{{background:transparent;color:{self._t['text2']};"
                f"border:1px solid {self._t['border']};border-radius:6px;padding:0 8px;"
                f"font-size:11px;font-family:{theme.FONT_UI};}}"
                f"QPushButton:hover{{background:{self._t['hover']};color:{self._t['text']};}}")
            hdr.addWidget(b)
        self._btn_refresh.clicked.connect(self._manual_refresh)
        self._btn_pause.clicked.connect(self._toggle_pause)
        self._btn_copy.clicked.connect(self._copy_out)

        btn_x = QToolButton(card)
        btn_x.setIcon(icon("close", self._t["muted"], 14, 1.5))
        btn_x.setFixedSize(24, 24)
        btn_x.setCursor(Qt.PointingHandCursor)
        btn_x.setStyleSheet(
            f"QToolButton{{border:none;border-radius:6px;background:transparent;}}"
            f"QToolButton:hover{{background:{self._t['hover']};}}")
        btn_x.clicked.connect(self.close)
        hdr.addWidget(btn_x)
        col.addLayout(hdr)

        self._out = QTextEdit(card)
        self._out.setReadOnly(True)
        self._out.viewport().setCursor(Qt.IBeamCursor)
        self._out.setPlaceholderText("正在识别监控区域文字…")
        self._out.setStyleSheet(
            f"QTextEdit{{background:transparent;color:{self._t['text']};border:none;"
            f"font-size:13px;font-family:{theme.FONT_UI};}}")
        col.addWidget(self._out, 1)

        bg = QColor(self._t["card"])
        bg.setAlpha(246)
        card.setStyleSheet(
            f"#liveCard{{background:rgba({bg.red()},{bg.green()},{bg.blue()},{bg.alpha()});"
            f"border:1px solid {self._t['border_strong']};border-radius:12px;}}")

        scr = self._screen or QApplication.primaryScreen()
        ag = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)
        x = max(ag.left() + 8, min(glob_rect.left(), ag.right() - self.width() - 8))
        y = glob_rect.bottom() + 10
        if y + self.height() > ag.bottom() - 8:
            if glob_rect.top() - self.height() - 10 >= ag.top() + 8:
                y = glob_rect.top() - self.height() - 10
            elif glob_rect.right() + 12 + self.width() <= ag.right() - 8:
                x = glob_rect.right() + 12
                y = max(ag.top() + 8, min(glob_rect.top(), ag.bottom() - self.height() - 8))
            else:
                y = max(ag.top() + 8, ag.bottom() - self.height() - 12)
        self.move(x, y)

        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.close)
        self._timer = QTimer(self, interval=450)
        self._timer.timeout.connect(self._tick)
        if (QApplication.platformName() or "").lower() != "offscreen":
            self._timer.start()
            # 延后 260ms 等截图覆盖层完全撤出桌面合成后再抓首帧，避免抓到暗化遮罩
            QTimer.singleShot(260, self._force_capture)

    def _drop_ref(self):
        try:
            _LIVE_TRANSLATORS.remove(self)
        except ValueError:
            pass

    def _on_lang_changed(self):
        lang = self._lang_cb.currentData()
        if not lang or lang == self._target_lang:
            return
        self._target_lang = str(lang)
        self._last_key = ""
        if getattr(self, "_last_paras", None):
            # 已有原文段落：直接切换语种按句子重译并映射回原始行，不改变全局配置
            self._translate_paras(self._last_paras)
        else:
            self._manual_refresh()

    def _manual_refresh(self):
        self._last_key = ""
        self._last_src = ""
        self._last_paras = []
        self._last_thumb = None
        self._need_ocr = True
        self._busy = False
        self._out.setPlaceholderText("正在识别监控区域文字…")
        self._tick()

    def _toggle_pause(self):
        self._paused = not self._paused
        self._btn_pause.setText("继续" if self._paused else "暂停")
        self._badge.setText("‖ 已暂停" if self._paused else "● 实时翻译")

    def _copy_out(self):
        t = self._out.toPlainText().strip()
        if t:
            QApplication.clipboard().setText(t)
            self._btn_copy.setText("已复制")
            QTimer.singleShot(900, self._restore_copy_btn)

    def _restore_copy_btn(self):
        if not self._closed:
            self._btn_copy.setText("复制")

    def _force_capture(self):
        if self._closed:
            return
        self._need_ocr = True
        self._tick()

    def _grab_live_rgb(self):
        """优先物理像素 BitBlt，失败时回退 QScreen.grabWindow(0) 裁切。"""
        px, py, pw, ph = self._phys
        arr = _grab_phys_rgb(px, py, pw, ph)
        if arr is not None and arr.size > 0:
            return arr
        scr = self._screen or QApplication.primaryScreen()
        if scr is None:
            return None
        full = scr.grabWindow(0)
        if full.isNull():
            return None
        dpr = full.devicePixelRatio() or 1.0
        sg = scr.geometry()
        loc = self._glob.translated(-sg.topLeft())
        src = QRect(int(round(loc.x() * dpr)), int(round(loc.y() * dpr)),
                    max(1, int(round(loc.width() * dpr))),
                    max(1, int(round(loc.height() * dpr)))) & QRect(0, 0, full.width(), full.height())
        if src.width() <= 0 or src.height() <= 0:
            return None
        img = full.copy(src).toImage().convertToFormat(QImage.Format_RGB888)
        h, w = img.height(), img.width()
        buf = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(h, img.bytesPerLine())
        return np.array(buf[:, :w * 3].reshape(h, w, 3))

    def _tick(self):
        if self._closed or self._paused or self._busy:
            return
        arr = self._grab_live_rgb()
        if arr is None or arr.size == 0:
            return
        sy = max(1, arr.shape[0] // 32)
        sx = max(1, arr.shape[1] // 32)
        thumb = arr[::sy, ::sx, 1].astype(np.int16)
        now = time.monotonic()
        if not self._need_ocr:
            if self._last_thumb is not None and thumb.shape == self._last_thumb.shape:
                diff = float(np.abs(thumb - self._last_thumb).mean())
                if diff >= 2.0:
                    self._last_thumb = thumb
                    self._pending_change_t = now
                    return
                if self._pending_change_t <= 0.0:
                    return
                if now - self._pending_change_t < 0.18:
                    return
            else:
                self._last_thumb = thumb
        else:
            self._last_thumb = thumb
        self._pending_change_t = 0.0
        self._run_ocr_frame(arr)

    def _run_ocr_frame(self, arr: np.ndarray):
        import ocr
        if self._closed:
            return
        if self._ocr is None:
            self._ocr = ocr.OcrRunner(self)
        if self._ocr.busy():
            # 共享 OCR 正忙（如刚启动预热）：保持 _need_ocr=True，下拍自动重抓，绝不锁死！
            self._need_ocr = True
            return
        self._need_ocr = False
        h, w = arr.shape[:2]
        data = arr.tobytes()
        img = QImage(data, w, h, w * 3, QImage.Format_RGB888).copy()
        pix = QPixmap.fromImage(img)
        self._busy = True
        self._badge.setText("● 识别中…")
        self._ocr.done.connect(self._on_ocr_done, Qt.UniqueConnection)
        self._ocr.failed.connect(self._on_ocr_fail, Qt.UniqueConnection)
        self._ocr_hooked = True
        self._ocr.run(pix)

    def _unhook_ocr(self):
        if self._ocr is not None and self._ocr_hooked:
            self._ocr_hooked = False
            for sig, fn in ((self._ocr.done, self._on_ocr_done),
                            (self._ocr.failed, self._on_ocr_fail)):
                try:
                    sig.disconnect(fn)
                except (RuntimeError, TypeError):
                    pass

    def _unhook_tr(self):
        if self._tr is not None and self._tr_hooked:
            self._tr_hooked = False
            for sig, fn in ((self._tr.done, self._on_tr_done),
                            (self._tr.failed, self._on_tr_fail)):
                try:
                    sig.disconnect(fn)
                except (RuntimeError, TypeError):
                    pass

    def _on_ocr_fail(self, msg):
        self._unhook_ocr()
        self._busy = False
        if not self._closed:
            self._badge.setText("● 实时翻译")
            self._out.setPlaceholderText(f"文字识别失败：{msg}")

    def _on_ocr_done(self, items):
        self._unhook_ocr()
        if self._closed:
            self._busy = False
            return
        import ocr_layout
        para_objs = [p for p in ocr_layout.merge_paragraphs(items or []) if p.get("text")]
        paras = [p["text"] for p in para_objs]
        src = "\n".join(paras).strip()
        if not src:
            self._busy = False
            self._badge.setText("● 实时翻译")
            if not self._out.toPlainText().strip():
                self._out.setPlaceholderText("监控区域未识别到文字，画面变化将自动更新")
            return
        self._last_src = src
        self._last_paras = para_objs
        key = f"{self._target_lang}|{src}"
        if key == self._last_key:
            self._busy = False
            self._badge.setText("● 实时翻译")
            return
        if key in self._cache:
            self._last_key = key
            self._out.setPlainText(self._cache[key])
            self._busy = False
            self._badge.setText("● 实时翻译")
            return
        self._translate_paras(para_objs, cache_key=key)

    def _translate_paras(self, para_objs: list[dict], cache_key: str = None):
        import translate
        paras = [p["text"] for p in (para_objs or []) if p.get("text")]
        if not paras:
            self._busy = False
            return
        if self._tr is None:
            self._tr = translate.TranslateClient(self._cfg, self)
        if self._tr.busy():
            # 翻译在途：标记下拍重推
            self._busy = False
            self._need_ocr = True
            return
        self._pending_paras = list(para_objs)
        self._pending_cache_key = cache_key or f"{self._target_lang}|{'\\n'.join(paras)}"
        self._busy = True
        self._badge.setText("● 翻译中…")
        self._tr.done.connect(self._on_tr_done, Qt.UniqueConnection)
        self._tr.failed.connect(self._on_tr_fail, Qt.UniqueConnection)
        self._tr_hooked = True
        self._tr.translate(paras, target=self._target_lang, tag=11)

    def _on_tr_done(self, results, tag):
        if tag != 11:
            return
        self._unhook_tr()
        self._busy = False
        if self._closed:
            return
        self._badge.setText("● 实时翻译")
        para_objs = getattr(self, "_pending_paras", None) or []
        if para_objs and len(para_objs) == len(results or []):
            text = _format_live_translated(para_objs, results)
        else:
            text = "\n".join(r for r in (results or []) if r).strip()
        if text:
            k = getattr(self, "_pending_cache_key", "")
            self._last_key = k
            if k:
                if len(self._cache) >= 32:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[k] = text
            self._out.setPlainText(text)

    def _on_tr_fail(self, msg, tag):
        if tag != 11:
            return
        self._unhook_tr()
        self._busy = False
        if self._closed:
            return
        self._badge.setText("● 实时翻译")
        self._out.setPlaceholderText(f"翻译暂不可用：{msg}")

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_off = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_off is not None and (e.buttons() & Qt.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag_off)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._drag_off = None
        super().mouseReleaseEvent(e)

    def closeEvent(self, ev):
        self._closed = True
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()
        self._unhook_ocr()
        self._unhook_tr()
        if getattr(self, "_frame", None) is not None:
            self._frame.close()
            self._frame = None
        super().closeEvent(ev)


# ---------------------------------------------------------------- GIF 录制状态条
class GifBar(QWidget):
    """GIF 录制状态条：深色卡片 + 红色主按钮，独立顶层窗口。"""

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("SnapPin GIF 录制")
        self.on_stop = None
        self.on_cancel = None
        col = QVBoxLayout(self)
        col.setContentsMargins(8, 8, 8, 8)
        col.setSpacing(6)
        self.status = QLabel("● 准备录制…")
        self.status.setStyleSheet(
            "color:#F53F3F;font:12px 'Microsoft YaHei';background:transparent;")
        col.addWidget(self.status)
        row = QHBoxLayout()
        row.setSpacing(8)
        btn_stop = QPushButton("停止并保存")
        btn_cancel = QPushButton("取消")
        self.btn_stop = btn_stop
        self.btn_cancel = btn_cancel
        for b in (btn_stop, btn_cancel):
            b.setFixedHeight(28)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
        btn_stop.setStyleSheet(
            "QPushButton{background:#F53F3F;color:#FFFFFF;border:none;"
            "border-radius:7px;font-size:12px;font-weight:600;}"
            "QPushButton:hover{background:#D93030;}"
            "QPushButton:pressed{background:#B92525;}")
        btn_cancel.setStyleSheet(
            "QPushButton{background:#2B3038;color:#C9CDD4;border:1px solid #3A4049;"
            "border-radius:7px;font-size:12px;}"
            "QPushButton:hover{background:#363C46;color:#FFFFFF;}"
            "QPushButton:pressed{background:#242930;}")
        btn_stop.clicked.connect(lambda: self.on_stop and self.on_stop())
        btn_cancel.clicked.connect(lambda: self.on_cancel and self.on_cancel())
        row.addWidget(btn_stop)
        row.addWidget(btn_cancel)
        col.addLayout(row)
        self.setStyleSheet(
            "GifBar{background:#1E2126;border:2px solid #F53F3F;border-radius:9px;}")
        self.setFixedWidth(210)

    def set_status(self, text: str):
        self.status.setText(text)


# ---------------------------------------------------------------- GIF 播放遮罩
class _GifPlayOverlay(QWidget):
    """覆盖在 GIF 上的播放按钮层：点击播放，按住可拖动预览窗。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.PointingHandCursor)
        self._press = None
        self._win_pos = None
        self._dragging = False

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 70))
        p.setRenderHint(QPainter.Antialiasing)
        c = self.rect().center()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 230))
        p.drawEllipse(c, 28, 28)
        p.setBrush(QColor("#1E2126"))
        p.drawPolygon(QPolygon([QPoint(c.x() - 8, c.y() - 13),
                                QPoint(c.x() - 8, c.y() + 13),
                                QPoint(c.x() + 13, c.y())]))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._win_pos = self.window().pos()
            self._dragging = False

    def mouseMoveEvent(self, e):
        if self._press is not None and e.buttons() & Qt.LeftButton:
            d = e.globalPosition().toPoint() - self._press
            if abs(d.x()) + abs(d.y()) > 3:
                self._dragging = True
                self.window().move(self._win_pos + d)

    def mouseReleaseEvent(self, e):
        if self._press is not None and not self._dragging:
            self.window()._play()
        self._press = None


# ---------------------------------------------------------------- GIF 结果预览
_GIF_RESULTS = []          # 顶层窗口无 parent，必须持有引用防 GC


class GifResult(QWidget):
    """GIF 结果：钉在桌面，点击画面播放/暂停，保存或复制后关闭。"""

    def __init__(self, path: str, pos: QPoint, frames=None):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self._path = path
        self._frames = frames or None      # 原始像素帧：预览所见即所得
        self._idx = -1
        self._timer = None
        self._press = None
        self._win_pos = None
        self._dragging = False
        self.setWindowTitle("SnapPin GIF 预览")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)
        self.lab = QLabel()
        self.lab.setAlignment(Qt.AlignCenter)
        self.lab.setStyleSheet("background:#111317;border-radius:6px;")
        if self._frames:
            h, w = self._frames[0].shape[:2]
        else:
            self.movie = QMovie(path)
            self.movie.jumpToFrame(0)
            img = self.movie.currentImage()
            w, h = max(1, img.width()), max(1, img.height())
        scr = QApplication.screenAt(pos) or QApplication.primaryScreen()
        avail = scr.availableGeometry()
        scale = min(1.0, max(1, avail.width() - 80) / w, max(1, avail.height() - 120) / h)
        self._disp = QSize(max(1, int(w * scale)), max(1, int(h * scale)))
        if self._frames:
            self.lab.setScaledContents(True)
            self._timer = QTimer(self, interval=100)
            self._timer.timeout.connect(self._next_frame)
        else:
            self.movie.setScaledSize(self._disp)
            self.lab.setMovie(self.movie)
        self.lab.setFixedSize(self._disp)
        lay.addWidget(self.lab)
        self.overlay = _GifPlayOverlay(self.lab)
        self.overlay.setGeometry(self.lab.rect())
        self.overlay.show()
        self.overlay.raise_()
        tip = QLabel("点击画面播放 / 暂停")
        tip.setAlignment(Qt.AlignHCenter)
        tip.setStyleSheet("color:#8A9099;font-size:10px;background:transparent;")
        lay.addWidget(tip)
        row = QHBoxLayout()
        row.setSpacing(8)
        btn_save = QPushButton("保存")
        btn_copy = QPushButton("复制")
        btn_close = QPushButton("关闭")
        for b in (btn_save, btn_copy, btn_close):
            b.setFixedHeight(28)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
        btn_save.setStyleSheet(
            "QPushButton{background:#F53F3F;color:#FFFFFF;border:none;border-radius:7px;"
            "font-size:12px;font-weight:600;}QPushButton:hover{background:#D93030;}"
            "QPushButton:pressed{background:#B92525;}")
        btn_copy.setStyleSheet(
            "QPushButton{background:#2E7CF6;color:#FFFFFF;border:none;border-radius:7px;"
            "font-size:12px;font-weight:600;}QPushButton:hover{background:#1E66E0;}"
            "QPushButton:pressed{background:#1857C4;}")
        btn_close.setStyleSheet(
            "QPushButton{background:#2B3038;color:#C9CDD4;border:1px solid #3A4049;"
            "border-radius:7px;font-size:12px;}QPushButton:hover{background:#363C46;"
            "color:#FFFFFF;}")
        btn_save.clicked.connect(self._save)
        btn_copy.clicked.connect(self._copy)
        btn_close.clicked.connect(self.close)
        row.addWidget(btn_save)
        row.addWidget(btn_copy)
        row.addWidget(btn_close)
        lay.addLayout(row)
        self.setStyleSheet(
            "GifResult{background:#1E2126;border:2px solid #F53F3F;border-radius:9px;}")
        self.adjustSize()
        x = min(max(avail.left() + 8, pos.x()),
                max(avail.left() + 8, avail.right() - self.width() - 8))
        y = min(max(avail.top() + 8, pos.y()),
                max(avail.top() + 8, avail.bottom() - self.height() - 8))
        self.move(x, y)
        if self._frames:
            self._next_frame()      # 停在第 1 帧，点击后开始预览
        else:
            self.movie.start()
            self.movie.stop()
        self.show()
        _GIF_RESULTS.append(self)

    def _next_frame(self):
        if not self._frames:
            return
        self._idx = (self._idx + 1) % len(self._frames)
        f = self._frames[self._idx]
        h, w = f.shape[:2]
        self.lab.setPixmap(QPixmap.fromImage(
            QImage(f.data, w, h, w * 3, QImage.Format_RGB888)))

    def _play(self):
        if self._frames:
            self._timer.start()
        else:
            self.movie.start()
        self.overlay.hide()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._win_pos = self.pos()
            self._dragging = False

    def mouseMoveEvent(self, e):
        if self._press is not None and e.buttons() & Qt.LeftButton:
            d = e.globalPosition().toPoint() - self._press
            if abs(d.x()) + abs(d.y()) > 3:
                self._dragging = True
                self.move(self._win_pos + d)

    def mouseReleaseEvent(self, e):
        if self._press is not None and not self._dragging:
            running = self._timer.isActive() if self._frames else \
                self.movie.state() == QMovie.Running
            if running:
                if self._frames:
                    self._timer.stop()
                else:
                    self.movie.setPaused(True)
                self.overlay.show()
                self.overlay.raise_()
            else:
                self._play()
        self._press = None

    def _save(self):
        d = os.path.join(os.path.expanduser("~"), "Pictures", "SnapPin")
        os.makedirs(d, exist_ok=True)
        default = os.path.join(d, "GIF_" + time.strftime("%Y-%m-%d_%H%M%S") + ".gif")
        path, _ = QFileDialog.getSaveFileName(self, "保存 GIF", default, "GIF 动图 (*.gif)")
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".gif"
        try:
            shutil.copyfile(self._path, path)
        except Exception as e:
            QMessageBox.warning(self, "保存失败", str(e))
            return
        self.close()

    def _copy(self):
        d = os.path.join(os.path.expanduser("~"), "Pictures", "SnapPin")
        os.makedirs(d, exist_ok=True)
        auto = os.path.join(d, "GIF_" + time.strftime("%Y-%m-%d_%H%M%S") + ".gif")
        try:
            shutil.copyfile(self._path, auto)
        except Exception as e:
            QMessageBox.warning(self, "复制失败", str(e))
            return
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(auto)])
        md.setText(auto)
        QApplication.clipboard().setMimeData(md)
        self.close()

    def closeEvent(self, ev):
        if self._timer:
            self._timer.stop()
        if self._frames:
            self._frames = None
        elif hasattr(self, "movie"):
            self.movie.stop()
            self.movie.setFileName("")
        if self in _GIF_RESULTS:
            _GIF_RESULTS.remove(self)
        try:
            os.remove(self._path)
        except OSError:
            pass
        super().closeEvent(ev)


class _GifEncodeWorker(QObject):
    """后台线程编码 GIF，避免阻塞主线程界面与鼠标事件。"""
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, frames, path: str):
        super().__init__()
        self._frames = frames
        self._path = path

    def run(self):
        try:
            CaptureOverlay._encode_gif(self._frames, self._path)
            self.done.emit(self._path)
        except Exception as e:
            self.failed.emit(str(e))


# ---------------------------------------------------------------- 覆盖层
class CaptureOverlay(QWidget):
    sig_pin = Signal(QPixmap, QRect)
    sig_pin_translate = Signal(QPixmap, QRect)     # 钉图并翻译
    sig_saved = Signal(str)
    sig_copied = Signal()                          # 已复制到剪贴板（复制关闭/Enter）
    sig_cancelled = Signal()

    def __init__(self, screen, cfg, parent=None, ocr_runner=None, translator=None,
                 auto_action: str = ""):
        super().__init__(parent)
        self._screen = screen
        self._cfg = cfg
        self._ocr_runner = ocr_runner
        self._translator = translator
        self._auto_action = (auto_action or "").strip()
        self._t = theme.tokens(cfg)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)   # Esc 直接走 keyPressEvent，不依赖 QShortcut
        self.setCursor(Qt.CrossCursor)

        geo = screen.geometry()
        self.setGeometry(geo)
        self._origin = geo.topLeft()
        base = screen.grabWindow(0)
        self._dpr = base.devicePixelRatio() or 1.0
        self._base = base
        self._base_img = None
        # 预暗化底图：拖拽/悬停的每次重绘只剩两次位块拷贝（洞内回贴原屏），
        # 不再逐帧栅格化整屏路径填充
        self._dark = QPixmap(base)
        pd = QPainter(self._dark)
        pd.fillRect(self._dark.rect(), QColor(0, 0, 0, 90))
        pd.end()

        # 热键→覆盖层可见之间只保留抓屏这一步必须同步的操作：
        # 马赛克/模糊底图 / 工具栏 / 窗口枚举都改成惰性或显示后补做，消除触发卡顿
        self._mosaic_img = None
        self._blur_img = None
        self._toolbar = None
        self._mosaic_mode = cfg.get("capture", {}).get("mosaic_mode", "mosaic")
        if self._mosaic_mode not in ("mosaic", "blur"):
            self._mosaic_mode = "mosaic"
        self._cursor_local = None
        self._color_fmt = "hex"
        self._color_copied_t = 0.0
        self._color_copied_txt = ""
        self._ls_auto_step_scale = 1.0

        self._sel = QRect()
        self._selecting = False
        self._drag_start = QPoint()
        self._move_mode = None
        self._hover_win = QRect()
        self._win_cache = []
        self._anns = []
        self._redo_stack = []
        self._drawing = None
        self._tool = None
        self._color = cfg.get("capture", {}).get("last_color", _COLORS[0])
        self._width = _clamp_width(
            cfg.get("capture", {}).get("line_width", _WIDTH_DEFAULT))
        self._width_save_timer = None
        self._serial_no = 0
        self._press_pos = QPoint()
        self._drag_origin = QPoint()
        self._drag_moved = False
        self._outside_press = None   # 保留兼容字段
        self._text_edit = None
        self._longshot = False
        self._ls_prev = None
        self._ls_stitched = None
        self._ls_buf = None
        self._ls_len = 0
        self._ls_off = 0          # 长图首行在 _ls_buf 中的偏移（支持头部前插）
        self._ls_view = 0         # 参考帧视口顶部在长图中的行坐标（去重唯一事实）
        self._ls_cap = 0
        self._ls_full = False
        self._ls_ref_gray = None
        self._ls_preview_h = 0
        self._ls_preview_t = 0.0
        self._preview = None
        self._ls_auto = False
        self._ls_auto_timer = None
        self._ls_auto_last_len = 0
        self._ls_auto_stall = 0
        self._ls_rejected = 0
        self._ls_hint = 0          # 位移预估（上帧位移，加速候选搜索）
        self._ls_dir = "v"        # 长截图拼接方向：v=上下 / h=左右
        self._ls_remote = False
        self._ls_pv_excluded = False
        self._ls_begin_tries = 0
        self._ls_err_count = 0
        self._ls_wheel_hook = None
        self._ls_wheel_cb = None
        self._ls_wheel_dir = 0
        self._ls_wheel_t = 0.0
        self._gif = False
        self._gif_frames = []
        self._gif_t0 = 0.0
        self._gif_bar = None
        self._gif_timer = None
        self._gif_start_timer = None
        self._gif_encode_thread = None
        self._gif_encode_worker = None
        self._gif_pending_glob = None
        self._gif_pending_frames = None
        self._ls_mask_key = None
        self._gif_full = False
        self._gif_size = None               # 统一帧尺寸（超内存预算时等比缩小）
        self._gif_cursor = None
        self._gif_clicks = []               # (x, y, t)：点击水波纹
        self._gif_lbtn = False
        self._gif_hook = None
        self._gif_hook_cb = None
        self._gif_click_events = []         # 全局钩子捕获的 (gx, gy, t)
        self._gif_result = None
        self._gif_max_frames = 300          # 30s @ 10fps
        self._gif_max_bytes = 400 * 1024 * 1024

        self._tip = QLabel(self)
        self._tip.setStyleSheet(
            f"background:{self._t['toolbar_bg']};color:{self._t['text2']};"
            f"border:1px solid {self._t['toolbar_border']};"
            f"border-radius:6px;padding:2px 8px;font-size:11px;"
            f"font-family:{theme.FONT_MONO};")
        self._tip.hide()

        self._hint = QLabel(self)
        self._hint.setStyleSheet(
            "background:rgba(23,26,33,218);color:#F3F4F6;border-radius:10px;"
            "padding:10px 14px;font-size:12px;"
            f"font-family:{theme.FONT_UI};")
        self._hint.setText(
            "<b>拖拽</b> 框选区域&nbsp;&nbsp;|&nbsp;&nbsp;<b>单击</b> 选中窗口&nbsp;&nbsp;|&nbsp;&nbsp;"
            "<b>点选区外</b> 扩展选区&nbsp;&nbsp;|&nbsp;&nbsp;<b>C</b> 复制取色<br/>"
            "<b>双击/Enter</b> 复制&nbsp;&nbsp;|&nbsp;&nbsp;<b>Ctrl+D</b> 贴图&nbsp;&nbsp;|&nbsp;&nbsp;"
            "<b>Q</b> 扫码&nbsp;&nbsp;|&nbsp;&nbsp;<b>右键</b> 重选&nbsp;&nbsp;<b>Esc</b> 退出")
        self._hint.adjustSize()
        if cfg.get("capture", {}).get("show_hint", True):
            self._hint.move(24, self.height() - self._hint.height() - 24)
        else:
            self._hint.hide()

        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self._on_esc)
        QShortcut(QKeySequence(Qt.Key_Return), self, activated=self._on_enter)
        QShortcut(QKeySequence("Ctrl+D"), self, activated=self._finish_pin)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self._action_undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self._action_redo)

    # ------------------------------------------------ 生命周期
    @property
    def mosaic_img(self):
        """马赛克笔刷底图，首次使用马赛克工具时才生成（整屏两次缩放不便宜）。"""
        if self._mosaic_img is None:
            base = self._base
            small = base.scaled(max(1, base.width() // 14), max(1, base.height() // 14),
                                Qt.IgnoreAspectRatio, Qt.FastTransformation)
            self._mosaic_img = small.scaled(base.width(), base.height(),
                                            Qt.IgnoreAspectRatio, Qt.FastTransformation)
        return self._mosaic_img

    @property
    def blur_img(self):
        """高斯模糊笔刷底图，首次切换到高斯模糊模式时惰性生成。"""
        if self._blur_img is None:
            base = self._base
            cv2 = longshot_pixpin.cv2
            if cv2 is not None:
                try:
                    img = base.toImage().convertToFormat(QImage.Format_RGB888)
                    h, w = img.height(), img.width()
                    raw = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(
                        h, img.bytesPerLine())[:, :w * 3].reshape(h, w, 3).copy()
                    # 先降采样再高斯模糊再还原，耗时 <15ms 且模糊过渡极自然
                    sw, sh = max(1, w // 3), max(1, h // 3)
                    s_arr = cv2.resize(raw, (sw, sh), interpolation=cv2.INTER_AREA)
                    s_arr = cv2.GaussianBlur(s_arr, (19, 19), 0)
                    out = cv2.resize(s_arr, (w, h), interpolation=cv2.INTER_LINEAR)
                    data = out.tobytes()
                    qi = QImage(data, w, h, w * 3, QImage.Format_RGB888).copy()
                    qi.setDevicePixelRatio(self._dpr)
                    self._blur_img = QPixmap.fromImage(qi)
                except Exception:
                    self._blur_img = None
            if self._blur_img is None:
                small = base.scaled(max(1, base.width() // 12), max(1, base.height() // 12),
                                    Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                self._blur_img = small.scaled(base.width(), base.height(),
                                              Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        return self._blur_img

    @property
    def toolbar(self):
        """工具栏首次用到（选中区域/切工具）时才创建：图标渲染按需触发。"""
        if self._toolbar is None:
            self._toolbar = CaptureToolbar(
                self, color=self._color, width=self._width,
                cfg=self._cfg, mosaic_mode=self._mosaic_mode)
            self._toolbar.action.connect(self._on_tool_action)
            self._toolbar.hide()
        return self._toolbar

    def start(self):
        self.show()
        self.activateWindow()
        self.setFocus()
        # 窗口枚举/悬停吸附延后一轮事件循环：覆盖层先画出来，热键响应零顿挫
        QTimer.singleShot(0, self._after_show)

    def _finish_pin(self):
        self._finish("pin")

    def _action_undo(self):
        self._on_tool_action("undo")

    def _action_redo(self):
        self._on_tool_action("redo")

    def _toggle_ls_dir(self):
        self._set_ls_dir("h" if getattr(self, "_ls_dir", "v") == "v" else "v")

    def _pin_longshot_translate(self):
        self._pin_longshot(translate=True)

    def _after_show(self):
        self._win_cache = self._enum_windows()
        self._detect_hover(QCursor.pos())

    def keyPressEvent(self, e):
        # Esc 直接处理：QShortcut 在窗口未获得激活时（热键唤起被系统抢焦点）
        # 不触发，用户实测“框选时按 Esc 退不出去”。
        key = e.key()
        if key == Qt.Key_Escape and self._text_edit is None:
            self._on_esc()
            e.accept()
            return
        if getattr(self, "_longshot", False):
            if key == Qt.Key_Space and not e.isAutoRepeat():
                self._ls_manual_append()
                e.accept()
                return
            if key == Qt.Key_BracketLeft and self._preview is not None:
                self._preview.set_trim_ratios(
                    self._preview._trim_top + 0.03, self._preview._trim_bottom)
                e.accept()
                return
            if key == Qt.Key_BracketRight and self._preview is not None:
                self._preview.set_trim_ratios(
                    self._preview._trim_top, self._preview._trim_bottom + 0.03)
                e.accept()
                return
            if key == Qt.Key_Backspace and self._preview is not None:
                self._preview.reset_trim()
                e.accept()
                return
        elif self._text_edit is None and not getattr(self, "_gif", False):
            if self._sel.isNull():
                if key == Qt.Key_Shift:
                    self._color_fmt = "rgb" if self._color_fmt == "hex" else "hex"
                    self.update()
                    e.accept()
                    return
                if key == Qt.Key_C and not (e.modifiers() & Qt.ControlModifier):
                    self._copy_picked_color()
                    e.accept()
                    return
            else:
                if key == Qt.Key_Q and not (e.modifiers() & Qt.ControlModifier):
                    self._scan_qrcode()
                    e.accept()
                    return
        super().keyPressEvent(e)

    def _win_phys_origin(self):
        """覆盖层左上角在虚拟桌面上的真实物理像素坐标（兼容多屏混合 DPI）。"""
        dpr = getattr(self, "_dpr", 1.0) or 1.0
        if self.isVisible() and (QApplication.platformName() or "").lower() != "offscreen":
            try:
                if hasattr(user32, "GetWindowRect"):
                    rc = wintypes.RECT()
                    if user32.GetWindowRect(wintypes.HWND(int(self.winId())), ctypes.byref(rc)):
                        return int(rc.left), int(rc.top)
            except Exception:
                pass
        return int(round(self._origin.x() * dpr)), int(round(self._origin.y() * dpr))

    def _local_to_phys(self, pt: QPoint):
        """覆盖层局部逻辑像素 → 虚拟桌面真实物理像素。"""
        dpr = getattr(self, "_dpr", 1.0) or 1.0
        wx, wy = self._win_phys_origin()
        return wx + int(round(pt.x() * dpr)), wy + int(round(pt.y() * dpr))

    def _phys_to_local(self, px: int, py: int) -> QPoint:
        """虚拟桌面物理像素 → 覆盖层局部逻辑像素。"""
        dpr = getattr(self, "_dpr", 1.0) or 1.0
        wx, wy = self._win_phys_origin()
        return QPoint(int(round((px - wx) / dpr)), int(round((py - wy) / dpr)))

    def _clamp_pos(self, pos: QPoint) -> QPoint:
        return QPoint(max(0, min(pos.x(), max(0, self.width() - 1))),
                      max(0, min(pos.y(), max(0, self.height() - 1))))

    def _extend_to(self, pos):
        """已有选区时点击选区外：把朝向点击方向的边框延伸到点击位置。
        左/右/上/下各自独立判断，斜向点击同时延伸两侧（角点行为）；
        点击落在选区范围内则不处理。"""
        if self._sel.isNull() or self._sel.contains(pos):
            return ""
        p = self._clamp_pos(pos)
        r = QRect(self._sel)
        axes = ""
        if p.x() < r.left():
            r.setLeft(p.x())
            axes += "w"
        elif p.x() > r.right():
            r.setRight(p.x())
            axes += "e"
        if p.y() < r.top():
            r.setTop(p.y())
            axes += "n"
        elif p.y() > r.bottom():
            r.setBottom(p.y())
            axes += "s"
        if not axes:
            return ""
        self._sel = r.normalized()
        self._place_toolbar()
        self._update_tip(self._sel)
        self.update()
        return axes

    def _clear_selection(self):
        """清空当前选区与标注，回到初始自由框选/窗口吸附状态（右键重框）。"""
        if self._text_edit is not None:
            self._commit_text()
        self._sel = QRect()
        self._selecting = False
        self._move_mode = None
        self._drag_moved = False
        self._outside_press = None
        self._drawing = None
        self._tool = None
        self._anns.clear()
        self._redo_stack.clear()
        self._serial_no = 0
        if self._toolbar is not None:
            self._toolbar.highlight_tool(None)
            self._toolbar.hide()
        self._tip.hide()
        self.setCursor(Qt.CrossCursor)
        self._detect_hover(QCursor.pos())
        self.update()

    def reveal_active_mode(self):
        """长截图/GIF 期间再次触发截图热键时，把工具栏与预览窗抬升置顶并提示，
        避免覆盖层在远程/遮挡环境下让人误以为“工具失效”。"""
        self.raise_()
        if getattr(self, "_longshot", False):
            if getattr(self, "_ls_bar", None) is not None:
                self._ls_bar.show()
                self._ls_bar.raise_()
                self._ls_bar.flash("长截图进行中：点完成或连按两次 Esc 退出", 2600)
                self._place_ls_bar()
            if self._preview is not None:
                self._preview.show()
                self._preview.raise_()
                self._place_preview(getattr(self, "_ls_dir", "v") == "h")
            self.activateWindow()
            self.setFocus()
        elif getattr(self, "_gif", False):
            if self._gif_bar is not None:
                self._gif_bar.show()
                self._gif_bar.raise_()
            self.activateWindow()
            self.setFocus()
        else:
            self.show()
            self.raise_()
            self.activateWindow()
            self.setFocus()

    def _on_esc(self):
        if getattr(self, "_gif", False):
            self._stop_gif(save=False)
            return
        if getattr(self, "_longshot", False):
            # 长截图内容珍贵，一键 Esc 直接全丢太容易误触：两下才退出，
            # 第一下在工具栏提示（2 秒内再按生效）
            now = time.monotonic()
            if now - getattr(self, "_ls_esc_t", 0.0) < 2.0:
                self._exit_longshot()
                return
            self._ls_esc_t = now
            if self._ls_bar is not None:
                self._ls_bar.flash("再按一次 Esc 退出长截图")
            return
        self._cancel()

    def _on_enter(self):
        if self._text_edit is not None:
            self._commit_text()
            return
        if getattr(self, "_gif", False):
            self._stop_gif(save=True)
            return
        if getattr(self, "_longshot", False):
            self._finish_longshot()
            return
        self._finish("copy")

    def _cancel(self):
        self._exit_gif()
        self._exit_longshot()
        self.sig_cancelled.emit()
        self.close()

    # ------------------------------------------------ 窗口吸附
    def _enum_windows(self):
        """截图开始时枚举可见顶层窗口（Z 序，排除自身进程），用于吸附命中测试。

        Win32 DwmGetWindowAttribute / GetWindowRect 返回的是物理像素，必须先减
        覆盖层真实物理原点再除以当前屏 dpr 回到逻辑坐标，否则高 DPI 屏会严重错位。"""
        result = []
        pid_self = os.getpid()
        dpr = getattr(self, "_dpr", 1.0) or 1.0
        wx, wy = self._win_phys_origin()
        bounds = QRect(0, 0, self.width(), self.height())
        proto = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == pid_self:
                    return True
                # 跳过鼠标穿透的悬浮窗（GameViewer 等全屏透明层）
                ex = user32.GetWindowLongPtrW(hwnd, -20)
                if ex & 0x20:  # WS_EX_TRANSPARENT
                    return True
                cloaked = ctypes.c_int(0)
                dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
                if cloaked.value:
                    return True
                rect = wintypes.RECT()
                if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect),
                                                ctypes.sizeof(rect)) != 0:
                    user32.GetWindowRect(hwnd, ctypes.byref(rect))
                x0 = int(round((rect.left - wx) / dpr))
                y0 = int(round((rect.top - wy) / dpr))
                x1 = int(round((rect.right - wx) / dpr))
                y1 = int(round((rect.bottom - wy) / dpr))
                r = QRect(x0, y0, x1 - x0, y1 - y0) & bounds
                if r.width() >= 8 and r.height() >= 8:
                    result.append((r, hwnd))
            except Exception:
                pass
            return True

        user32.EnumWindows(proto(cb), 0)
        return result

    def _window_at(self, global_pos):
        if not self._cfg.get("capture", {}).get("ui_detect", True):
            return QRect()
        p = global_pos - self._origin
        for entry in getattr(self, "_win_cache", []):
            if entry[0].contains(p):
                return entry[0]
        return QRect()

    def _window_hwnd_at(self, global_pos):
        """光标处应吸顶的目标窗口 hwnd（已排除自身与穿透层）。"""
        p = global_pos - self._origin
        for entry in getattr(self, "_win_cache", []):
            if entry[0].contains(p):
                return entry[1]
        return None

    # ------------------------------------------------ 鼠标
    def _handle_outside_press(self, pos: QPoint):
        """已有选区且未激活标注工具时点击选区外：立即将对应方向边框扩展到点击处，
        并允许按住拖动顺滑微调这些边（不再因轻微滑移毁掉原选区重框）。"""
        axes = self._extend_to(pos)
        if axes:
            self._move_mode = axes
            self._press_pos = self._clamp_pos(pos)
            self._drag_origin = self._press_pos
            self._drag_moved = True

    def mousePressEvent(self, e):
        if self._longshot or getattr(self, "_gif", False):
            return
        if e.button() == Qt.RightButton:
            if self._text_edit is not None:
                self._commit_text()
                return
            if not self._sel.isNull():
                self._clear_selection()     # 有选区：清空选区重新框选
            else:
                self._cancel()              # 无选区：直接退出截图
            return
        if e.button() != Qt.LeftButton:
            return
        pos = e.position().toPoint()
        self._press_pos = pos
        self._drag_origin = pos
        self._drag_moved = False
        # 正在输入标注文字：点击外部仅提交文字，不顺带扩展选区或误画新标注
        if self._text_edit is not None:
            self._commit_text()
            return
        if not self._sel.isNull():
            # 已激活标注工具：只响应选区内部绘制，锁定选区防止靠边涂抹误改选区
            if self._tool is not None:
                if not self._sel.contains(pos):
                    return
                if self._tool == "text":
                    idx = self._text_ann_at(pos)
                    if idx is not None:
                        ann = self._anns[idx]
                        origin = ann.get("rect", QRect(pos, pos)).topLeft()
                        self._begin_text(origin, edit_index=idx,
                                         initial=ann.get("text", ""),
                                         color=ann.get("color", self._color))
                        return
                    self._begin_text(pos)
                    return
                if self._tool in _DRAW_TOOLS:
                    ann = {"tool": self._tool, "pts": [pos],
                           "color": self._color, "width": self._width}
                    if self._tool == "mosaic":
                        ann["mode"] = self._mosaic_mode
                    self._drawing = ann
                    return
                if self._tool == "serial":
                    self._place_serial(pos)
                    return
                if self._tool == "eraser":
                    self._erase_at(pos)
                    return
                return
            # 未激活标注工具：优先命中 8 个边框/角点缩放手柄（支持向内缩或向外拉）
            anchor = self._anchor_at(pos)
            if anchor is not None:
                self._move_mode = anchor
                return
            # 点击在选区范围内：不触发扩展；点中文字可编辑，拖动超过阈值才平移选区
            if self._sel.contains(pos):
                idx = self._text_ann_at(pos)
                if idx is not None:
                    ann = self._anns[idx]
                    origin = ann.get("rect", QRect(pos, pos)).topLeft()
                    self._begin_text(origin, edit_index=idx,
                                     initial=ann.get("text", ""),
                                     color=ann.get("color", self._color))
                    return
                self._move_mode = "move"
                return
            # 点击在选区范围外：立即将已选区域朝点击位置扩展
            self._handle_outside_press(pos)
            return
        self._selecting = True
        self._drag_start = pos
        self._sel = QRect(pos, pos)
        if self._toolbar is not None:
            self._toolbar.hide()
        self.update()

    def mouseDoubleClickEvent(self, e):
        if os.environ.get('SNAPPIN_DEBUG'):
            print('DBLCLICK event, button=', e.button(), 'pos=', e.pos(), flush=True)
        if getattr(self, "_longshot", False) or getattr(self, "_gif", False):
            return  # 长截图/GIF 进行中双击会误关覆盖层
        if e.button() != Qt.LeftButton or self._sel.isNull():
            return
        if self._text_edit is not None:
            self._commit_text()
            return
        pos = e.position().toPoint()
        # 仅选区内部双击 = 复制并关闭；选区外快速连点视为继续扩展选区，绝不误关
        if not self._sel.contains(pos):
            if self._tool is None and self._anchor_at(pos) is None:
                self._handle_outside_press(pos)
            return
        if self._text_ann_at(pos) is not None:
            return
        self._finish("copy")

    def mouseMoveEvent(self, e):
        if getattr(self, "_longshot", False) or getattr(self, "_gif", False):
            return              # 选区冻结：拖动不改框、不换光标
        pos = e.position().toPoint()
        self._cursor_local = pos
        if self._selecting:
            p = self._clamp_pos(pos)
            self._sel = QRect(QPoint(min(self._drag_start.x(), p.x()),
                                     min(self._drag_start.y(), p.y())),
                              QPoint(max(self._drag_start.x(), p.x()),
                                     max(self._drag_start.y(), p.y()))).normalized()
            self._update_tip(self._sel)
            self.update()
            return
        if self._drawing is not None:
            self._drawing["pts"].append(pos)
            self.update()
            return
        if self._tool == "eraser" and e.buttons() & Qt.LeftButton \
                and not self._sel.isNull() and self._sel.contains(pos):
            self._erase_at(pos)
            return
        if self._move_mode and not self._sel.isNull() and e.buttons() & Qt.LeftButton:
            p = self._clamp_pos(pos)
            if self._move_mode == "move":
                # 选区内单击不移动，拖动超过 3px 才平移整个选区
                if not self._drag_moved:
                    if (p - self._drag_origin).manhattanLength() <= 3:
                        return
                    self._drag_moved = True
                    self._press_pos = self._drag_origin
                d = p - self._press_pos
                self._press_pos = p
                self._apply_move(d)
                return
            d = p - self._press_pos
            self._press_pos = p
            self._apply_move(d)
            return
        if self._sel.isNull():
            self._detect_hover(QCursor.pos())
            if self._cfg.get("capture", {}).get("show_magnifier", True):
                self.update()
        else:
            if self._tool is not None:
                if self._sel.contains(pos):
                    self.setCursor(Qt.PointingHandCursor if self._tool == "eraser"
                                   else Qt.CrossCursor)
                else:
                    self.setCursor(Qt.ArrowCursor)
            else:
                self._update_cursor(self._anchor_at(pos), inside=self._sel.contains(pos))

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if getattr(self, "_longshot", False) or getattr(self, "_gif", False):
            return              # 选区冻结：单击不再延伸该侧边框
        self._move_mode = None
        self._drag_moved = False
        self._outside_press = None
        if self._selecting:
            self._selecting = False
            if self._sel.width() < 5 or self._sel.height() < 5:
                win = self._window_at(QCursor.pos())
                self._sel = win if not win.isNull() else QRect()
            if not self._sel.isNull():
                if self._auto_action:
                    QTimer.singleShot(0, self._dispatch_auto_action)
                else:
                    self._place_toolbar()
                    self._update_tip(self._sel)
            else:
                self._tip.hide()
            self.update()
            return
        if self._drawing is not None:
            ann, self._drawing = self._drawing, None
            if len(ann.get("pts", [])) > 1 or ann["tool"] in ("rect", "ellipse"):
                self._redo_stack.clear()
                self._anns.append(ann)
            self.update()

    # ------------------------------------------------ 选区移动/锚点
    def _anchors(self):
        r, c = self._sel, self._sel.center()
        return {"nw": r.topLeft(), "n": QPoint(c.x(), r.top()), "ne": r.topRight(),
                "w": QPoint(r.left(), c.y()), "e": QPoint(r.right(), c.y()),
                "sw": r.bottomLeft(), "s": QPoint(c.x(), r.bottom()), "se": r.bottomRight()}

    def _anchor_at(self, pos):
        """只检测 8 个圆点手柄与边框线（±5~8px），不吞掉选区内外点击。"""
        if self._sel.isNull():
            return None
        r, c, m = self._sel, 8, 5
        if abs(pos.x() - r.left()) <= c and abs(pos.y() - r.top()) <= c:
            return "nw"
        if abs(pos.x() - r.right()) <= c and abs(pos.y() - r.top()) <= c:
            return "ne"
        if abs(pos.x() - r.left()) <= c and abs(pos.y() - r.bottom()) <= c:
            return "sw"
        if abs(pos.x() - r.right()) <= c and abs(pos.y() - r.bottom()) <= c:
            return "se"
        if abs(pos.x() - r.left()) <= m and r.top() + c < pos.y() < r.bottom() - c:
            return "w"
        if abs(pos.x() - r.right()) <= m and r.top() + c < pos.y() < r.bottom() - c:
            return "e"
        if abs(pos.y() - r.top()) <= m and r.left() + c < pos.x() < r.right() - c:
            return "n"
        if abs(pos.y() - r.bottom()) <= m and r.left() + c < pos.x() < r.right() - c:
            return "s"
        return None

    def _apply_move(self, d):
        mode = self._move_mode
        if mode == "move":
            r = QRect(self._sel)
            dx = max(-r.left(), min(d.x(), max(0, self.width() - 1 - r.right())))
            dy = max(-r.top(), min(d.y(), max(0, self.height() - 1 - r.bottom())))
            r.translate(dx, dy)
            self._sel = r
        else:
            r = QRect(self._sel)
            if "w" in mode:
                r.setLeft(max(0, min(r.left() + d.x(), r.right() - 8)))
            if "e" in mode:
                r.setRight(min(max(0, self.width() - 1), max(r.right() + d.x(), r.left() + 8)))
            if "n" in mode:
                r.setTop(max(0, min(r.top() + d.y(), r.bottom() - 8)))
            if "s" in mode:
                r.setBottom(min(max(0, self.height() - 1), max(r.bottom() + d.y(), r.top() + 8)))
            self._sel = r.normalized()
        self._place_toolbar()
        self._update_tip(self._sel)
        self.update()

    def _update_cursor(self, anchor, inside: bool = False):
        shapes = {"nw": Qt.SizeFDiagCursor, "se": Qt.SizeFDiagCursor,
                  "ne": Qt.SizeBDiagCursor, "sw": Qt.SizeBDiagCursor,
                  "n": Qt.SizeVerCursor, "s": Qt.SizeVerCursor,
                  "w": Qt.SizeHorCursor, "e": Qt.SizeHorCursor}
        if anchor is not None:
            self.setCursor(shapes.get(anchor, Qt.ArrowCursor))
        elif inside:
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.setCursor(Qt.CrossCursor)

    def _detect_hover(self, global_pos):
        r = self._window_at(global_pos)
        if r != self._hover_win:
            self._hover_win = r
            self.update()
        if not r.isNull() and self._sel.isNull():
            self._update_tip(r, at_cursor=True)
        elif self._sel.isNull():
            self._tip.hide()

    def _update_tip(self, rect, at_cursor=False):
        if rect.isNull():
            self._tip.hide()
            return
        self._tip.setText(f"{rect.x() + self._origin.x()}, {rect.y() + self._origin.y()}  "
                          f"{rect.width()} × {rect.height()}")
        self._tip.adjustSize()
        if at_cursor:
            gp = QCursor.pos() - self._origin
            tx = max(4, min(gp.x() + 16, max(4, self.width() - self._tip.width() - 4)))
            ty = max(4, min(gp.y() + 18, max(4, self.height() - self._tip.height() - 4)))
            self._tip.move(tx, ty)
        else:
            x = rect.x()
            y = rect.y() - self._tip.height() - 6
            if y < 0:
                y = rect.y() + 6
            self._tip.move(max(0, min(x, self.width() - self._tip.width())), y)
        self._tip.show()

    def _place_toolbar(self):
        if self._sel.isNull():
            if self._toolbar is not None:
                self._toolbar.hide()
            return
        tb = self.toolbar
        tb.adjustSize()
        x = self._sel.right() - tb.width()
        y = self._sel.bottom() + 8
        if y + tb.height() > self.height() - 4:
            y = self._sel.y() - tb.height() - 8
        x = max(4, min(x, self.width() - tb.width() - 4))
        y = max(4, min(y, self.height() - tb.height() - 4))
        tb.move(x, y)
        tb.show()
        tb.raise_()
        import os
        if os.environ.get('SNAPPIN_DEBUG'):
            btns = [f"{b.property('tool')}:{b.x() + tb.x()},{b.y() + tb.y()}"
                    for b in tb.findChildren(QToolButton) if b.property('tool')]
            print('TOOLBAR', x, y, tb.width(), tb.height(), ' '.join(btns), flush=True)

    # ------------------------------------------------ 工具动作
    def _persist_width(self):
        """滑块停手后落盘：记住上次线条粗细。"""
        self._cfg.setdefault("capture", {})["line_width"] = self._width
        import config
        config.save(self._cfg)

    def _on_tool_action(self, name):
        if getattr(self, "_gif", False):
            if name == "gif":
                self._stop_gif(save=True)  # 录制中再点 GIF：停止并保存
            elif name == "close":
                self._stop_gif(save=False)
            return
        if getattr(self, "_longshot", False):
            if name == "save":
                self._save_longshot()      # 长截图另存为：选位置 → 保存 → 关闭
            elif name == "pin":
                self._pin_longshot()       # 长图直接钉到桌面（自动缩放适配屏幕）
            elif name == "translate":
                self._pin_longshot(translate=True)
            elif name == "close":
                self._cancel()
            return
        if name.startswith("color:"):
            self._color = name.split(":", 1)[1]
            self._cfg.setdefault("capture", {})["last_color"] = self._color
            import config
            config.save(self._cfg)
            # 正在编辑文字：实时更新当前输入框文字颜色而不提前提交关闭
            if self._text_edit is not None:
                ed, pos, idx, _old_c = self._text_edit
                ed.set_text_color(self._color)
                self._text_edit = (ed, pos, idx, self._color)
                ed.setFocus()
                return
            # 刚画完的最后一个标注立即换色（画完框 → 点颜色 → 当次生效）
            if self._anns and "color" in self._anns[-1]:
                self._anns[-1]["color"] = self._color
                self.update()
            return
        if name.startswith("width:"):
            try:
                w = _clamp_width(name.split(":", 1)[1])
            except ValueError:
                return
            self._width = w
            # 刚画完的形状立即换粗细（拖滑块时实时跟手）
            if self._anns and self._anns[-1].get("tool") in _WIDTH_TOOLS:
                self._anns[-1]["width"] = w
                self.update()
            # 滑块拖动会连发事件：400ms 无操作才落盘，避免每次移动都写配置
            if self._width_save_timer is None:
                self._width_save_timer = QTimer(self)
                self._width_save_timer.setSingleShot(True)
                self._width_save_timer.timeout.connect(self._persist_width)
            self._width_save_timer.start(400)
            return
        if name.startswith("mosaic_mode:"):
            m = name.split(":", 1)[1]
            if m in ("mosaic", "blur"):
                self._mosaic_mode = m
                self._cfg.setdefault("capture", {})["mosaic_mode"] = m
                import config
                config.save(self._cfg)
            return
        if name in ("rect", "line", "arrow", "ellipse", "pen", "marker", "mosaic",
                    "text", "serial", "eraser"):
            # 再次点击当前已激活的标注工具 → 取消标注工具（回到选区微调/点外扩展）
            if self._tool == name:
                self._tool = None
                self.toolbar.highlight_tool(None)
                self._place_toolbar()
                self.setCursor(Qt.CrossCursor)
                return
            self._tool = name
            self.toolbar.highlight_tool(name)
            self._place_toolbar()
            self.setCursor(Qt.PointingHandCursor if name == "eraser" else Qt.CrossCursor)
            return
        if name == "undo":
            if self._anns:
                self._redo_stack.append(self._anns.pop())
                self.update()
            return
        if name == "redo":
            if self._redo_stack:
                self._anns.append(self._redo_stack.pop())
                self.update()
            return
        if name == "pin":
            self._finish("pin")
        elif name == "translate":
            self._finish("pin_translate")
        elif name == "copy":
            self._finish("copy")
        elif name == "save":
            self._finish("save")
        elif name == "close":
            self._cancel()
        elif name == "longshot":
            self._enter_longshot()
        elif name == "gif":
            self._enter_gif()
        elif name == "qrcode":
            self._scan_qrcode()
        elif name == "live_tr":
            self._start_live_translate()

    def _dispatch_auto_action(self):
        act = self._auto_action
        self._auto_action = ""
        if not act or self._sel.isNull():
            return
        if act == "pin":
            self._finish("pin")
        elif act == "translate":
            self._finish("pin_translate")
        elif act == "live_tr":
            self._start_live_translate()
        elif act == "longshot":
            self._enter_longshot()
        elif act == "qrcode":
            self._scan_qrcode()
        elif act == "gif":
            self._enter_gif()

    def _begin_text(self, pos, edit_index=None, initial="", color=None):
        if self._text_edit is not None:
            self._commit_text()
        use_color = color or self._color
        ed = _TextEditor(use_color, self, on_focus_out=self._on_text_focus_out)
        if edit_index is not None and self._anns[edit_index].get("rect"):
            # 重新编辑：沿用上次的宽度，高度按内容重算
            ed.move(self._anns[edit_index]["rect"].topLeft())
            ed.setFixedWidth(max(_TEXT_MIN_W, self._anns[edit_index]["rect"].width()))
        else:
            ed.move(pos)
        if initial:
            ed.setPlainText(initial)
            cursor = ed.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            ed.setTextCursor(cursor)
        ed.show()
        ed.setFocus()
        self._text_edit = (ed, pos, edit_index, use_color)
        ed.installEventFilter(self)

    def _on_text_focus_out(self, _ev):
        """输入框失焦时提交；若焦点落在工具栏（点色板/按钮）则保持编辑不关闭。"""
        if self._text_edit is None:
            return
        fw = QApplication.focusWidget()
        if fw is not None and self._toolbar is not None and (
                fw is self._toolbar or self._toolbar.isAncestorOf(fw)):
            return
        self._commit_text()

    def eventFilter(self, obj, ev):
        if self._text_edit and obj is self._text_edit[0] and \
                ev.type() == ev.Type.KeyPress and ev.key() in (Qt.Key_Escape,):
            self._text_edit[0].deleteLater()
            self._text_edit = None
            return True
        return super().eventFilter(obj, ev)

    def _commit_text(self):
        if not self._text_edit:
            return
        ed, pos, idx, use_color = self._text_edit
        text = ed.toPlainText().strip()
        rect = QRect(ed.geometry())
        self._text_edit = None
        ed._on_focus_out = None
        ed.deleteLater()
        if not text:
            return
        ann = {"tool": "text", "pts": [rect.topLeft()], "text": text,
               "color": use_color, "rect": rect}
        if idx is None:
            self._anns.append(ann)
        else:
            self._anns[idx] = ann
        self._redo_stack.clear()
        self.update()

    def _text_ann_at(self, pos):
        for i in range(len(self._anns) - 1, -1, -1):
            ann = self._anns[i]
            if ann["tool"] == "text" and self._ann_bbox(ann).contains(pos):
                return i
        return None

    def _place_serial(self, pos):
        """放置序号标记：底色=当前色板色，文字白色，序号自动递增。"""
        self._serial_no += 1
        self._anns.append({"tool": "serial", "pts": [pos],
                           "num": self._serial_no, "color": self._color})
        self._redo_stack.clear()
        self.update()

    def _erase_at(self, pos):
        for i in range(len(self._anns) - 1, -1, -1):
            if self._ann_bbox(self._anns[i]).contains(pos):
                self._redo_stack.clear()
                self._anns.pop(i)
                self.update()
                return

    def _ann_bbox(self, ann):
        if ann.get("rect"):
            return QRect(ann["rect"])
        pts = ann.get("pts", [])
        if not pts:
            return QRect()
        r = QRect(pts[0], pts[0])
        for pt in pts[1:]:
            r = r.united(QRect(pt, pt))
        # 命中区随线条变粗：粗线擦不到边缘会很难用
        pad = 14
        if ann.get("tool") in _WIDTH_TOOLS:
            pad = max(pad, int(ann.get("width", self._width)) + 8)
        return r.adjusted(-pad, -pad, pad, pad)

    def _paint_annotations(self, p: QPainter):
        for ann in self._anns:
            self._draw_ann(p, ann)
        if self._drawing:
            self._draw_ann(p, self._drawing)

    def _draw_ann(self, p: QPainter, ann):
        tool = ann["tool"]
        pts = ann.get("pts", [])
        color = QColor(ann.get("color", self._color))
        w = _clamp_width(ann.get("width", self._width))
        p.setRenderHint(QPainter.Antialiasing, True)
        # 1px 描边落在整数坐标上，抗锯齿会把它摊到相邻两行各 50% 不透明 → 同一颜色
        # 看着比 2/3px 浅一半。整体平移到像素中心，细线整格覆盖，颜色与粗线一致。
        thin = w <= 1 and tool in _WIDTH_TOOLS
        if thin:
            p.save()
            p.translate(0.5, 0.5)
        try:
            if tool in ("pen", "marker", "mosaic") and len(pts) >= 2:
                pen = QPen()
                if tool == "pen":
                    pen = QPen(color, w)
                elif tool == "marker":
                    c = QColor(color)
                    c.setAlpha(110)
                    pen = QPen(c, 14)
                else:
                    tex = (self.blur_img if ann.get("mode", "mosaic") == "blur"
                           else self.mosaic_img)
                    pen = QPen(QBrush(tex), 18)
                pen.setCapStyle(Qt.RoundCap)
                pen.setJoinStyle(Qt.RoundJoin)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawPolyline(pts)
            if tool in ("pen", "marker", "mosaic"):
                return
            if tool == "line" and len(pts) >= 2:
                # 真直线：只取首尾两点（旧实现走拖拽轨迹点列，与手绘无异）
                p.setPen(QPen(color, w, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(pts[0], pts[-1])
                return
            if tool == "rect":
                p.setPen(QPen(color, w))
                p.setBrush(Qt.NoBrush)
                p.drawRect(QRect(pts[0], pts[-1]).normalized())
            elif tool == "ellipse":
                p.setPen(QPen(color, w))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QRect(pts[0], pts[-1]).normalized())
            elif tool == "arrow" and len(pts) >= 2:
                p.setPen(QPen(color, w, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(pts[0], pts[-1])       # 箭杆也是真直线
                a, b = pts[0], pts[-1]
                ang = math.atan2(b.y() - a.y(), b.x() - a.x())
                L = max(14, int(round(w * 4)))    # 线越粗箭头越大，3px 时保持原尺寸
                for da in (math.pi * 5 / 6, -math.pi * 5 / 6):
                    p.drawLine(b, QPoint(int(b.x() + L * math.cos(ang + da)),
                                         int(b.y() + L * math.sin(ang + da))))
            elif tool == "text":
                f = QFont("Microsoft YaHei", 14)
                p.setFont(f)
                p.setPen(QPen(color, 1))
                r = ann.get("rect")
                if r:
                    # 高度放开：按编辑时定下的宽度换行，行数以文字为准，不被框高裁掉
                    p.drawText(QRect(r.left() + _TextEditor.PAD, r.top() + _TextEditor.PAD,
                                     max(1, r.width() - 2 * _TextEditor.PAD), 1_000_000),
                               Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                               ann.get("text", ""))
                else:
                    p.drawText(QRect(pts[0], QSize(300, 300)), Qt.TextWordWrap,
                               ann.get("text", ""))
            elif tool == "serial":
                f = QFont("Microsoft YaHei", 11, QFont.Bold)
                p.setFont(f)
                c = pts[0]
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(ann.get("color", ACCENT))))
                p.drawEllipse(c, 11, 11)
                p.setPen(QPen(Qt.white, 1))
                p.drawText(QRect(c - QPoint(11, 11), QSize(22, 22)), Qt.AlignCenter,
                           str(ann.get("num", 1)))
        finally:
            if thin:
                p.restore()

    # ------------------------------------------------ GIF 录制（选区固定，10fps）
    def _enter_gif(self):
        if self._sel.isNull() or self._longshot:
            return
        self._gif = True
        self._tool = None
        self.toolbar.highlight_tool("gif")
        self._gif_frames = []
        self._gif_full = False
        self._gif_size = None
        self._gif_clicks = []
        self._gif_click_events = []
        self._gif_lbtn = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
        self._gif_install_hook()
        self._gif_t0 = time.monotonic()
        self._make_gif_cursor()
        self._make_gif_bar()
        # 录制期间背景解锁：只留选区边框和工具栏，选区外实时桌面
        ring = QRegion(self._sel.adjusted(-4, -4, 4, 4)) - QRegion(self._sel)
        ring += QRegion(self.toolbar.geometry())
        self.setMask(ring)
        self.update()        # 立即重绘为 GIF 红框，避免四边残留蓝框/圆点手柄
        if self._gif_timer is None:
            self._gif_timer = QTimer(self, interval=100)
            self._gif_timer.timeout.connect(self._gif_tick)
        if self._gif_start_timer is None:
            self._gif_start_timer = QTimer(self)
            self._gif_start_timer.setSingleShot(True)
            self._gif_start_timer.timeout.connect(self._gif_begin)
        self._gif_start_timer.start(100)      # 等镂空上屏，避免抓到自己
        self.activateWindow()
        self.setFocus()

    def _make_gif_bar(self):
        self._gif_bar = GifBar()
        r = self._sel.translated(self._origin)
        geo = self._screen.geometry()
        x = r.right() + 16
        if x + 220 > geo.right():
            x = r.left() - 230
        x = max(geo.left() + 4, min(x, max(geo.left() + 4, geo.right() - 214)))
        y = max(geo.top() + 4, min(r.top(), max(geo.top() + 4, geo.bottom() - 80)))
        self._gif_bar.move(x, y)
        self._gif_bar.on_stop = lambda: self._stop_gif(save=True)
        self._gif_bar.on_cancel = lambda: self._stop_gif(save=False)
        self._gif_bar.set_status("● 准备录制…")
        self._gif_bar.show()
        self._place_toolbar()

    def _gif_begin(self):
        if not self._gif:
            return
        self._gif_t0 = time.monotonic()
        self._gif_timer.start()
        self._gif_tick()

    def _gif_install_hook(self):
        """低级鼠标钩子：10fps 轮询会漏掉快速点击，钩子能可靠拿到按下事件。"""
        if self._gif_hook:
            return
        try:
            from ctypes import WINFUNCTYPE
            HOOKPROC = WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                                   wintypes.WPARAM, wintypes.LPARAM)
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC,
                                                 ctypes.c_void_p, wintypes.DWORD]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                              wintypes.WPARAM, wintypes.LPARAM]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]

            def _cb(code, wparam, lparam):
                if code >= 0 and wparam == 0x0201:      # WM_LBUTTONDOWN
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    self._gif_click_events.append((pt.x, pt.y, time.monotonic()))
                return user32.CallNextHookEx(None, code, wparam, lparam)

            self._gif_hook_cb = HOOKPROC(_cb)
            self._gif_hook = user32.SetWindowsHookExW(14, self._gif_hook_cb, None, 0) or None
        except Exception:
            self._gif_hook = None

    def _gif_remove_hook(self):
        if self._gif_hook:
            try:
                user32.UnhookWindowsHookEx(ctypes.c_void_p(self._gif_hook))
            except Exception:
                pass
            self._gif_hook = None
        self._gif_hook_cb = None

    def _gif_local(self, gx, gy, orig_h, orig_w, phys: bool = False):
        """屏幕坐标 → 录制帧坐标（裁 2px + 等比缩放）。
        phys=True 时 (gx, gy) 为 Win32 GetCursorPos 的物理像素；False 为 Qt 逻辑坐标。"""
        if phys:
            sx, sy = self._local_to_phys(self._sel.topLeft())
            mx = int(gx - sx) - 2
            my = int(gy - sy) - 2
        else:
            g = self._sel.translated(self._origin)
            mx = int((gx - g.x()) * self._dpr) - 2
            my = int((gy - g.y()) * self._dpr) - 2
        if self._gif_size:
            h0, w0 = max(1, orig_h - 4), max(1, orig_w - 4)
            mx = int(mx * self._gif_size[0] / w0)
            my = int(my * self._gif_size[1] / h0)
        return mx, my

    def _make_gif_cursor(self):
        """缓存一个带白边的黑色箭头，录制时叠加到鼠标位置。"""
        pm = QPixmap(26, 32)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.moveTo(1, 1)
        path.lineTo(1, 23)
        path.lineTo(6, 18)
        path.lineTo(10, 28)
        path.lineTo(14, 26)
        path.lineTo(10, 16)
        path.lineTo(18, 16)
        path.closeSubpath()
        p.setPen(QPen(QColor("#FFFFFF"), 2))
        p.setBrush(QColor("#000000"))
        p.drawPath(path)
        p.end()
        self._gif_cursor = pm.scaled(21, 26, Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation)

    def _draw_gif_overlay(self, frame, mx, my, now):
        """叠加点击水波纹（点击后约 0.45s 扩散淡出）与鼠标指针。"""
        h, w = frame.shape[:2]
        img = QImage(frame.data, w, h, w * 3, QImage.Format_RGB888)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        for x, y, t in self._gif_clicks:
            prog = (now - t) / 0.45
            if 0.0 <= prog <= 1.0:
                alpha = int(210 * (1.0 - prog))
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(255, 255, 255, alpha), 2))
                p.drawEllipse(QPoint(x, y), int(6 + 24 * prog), int(6 + 24 * prog))
                p.setPen(QPen(QColor(46, 124, 246, alpha // 2), 2))
                r2 = int(3 + 15 * prog)
                p.drawEllipse(QPoint(x, y), r2, r2)
        p.drawPixmap(mx - 1, my - 1, self._gif_cursor)
        p.end()

    def _prepare_gif_frame(self, cur):
        """裁掉选区边缘 2px（防边框抗锯齿渗色），并按 30s 内存预算缩放。"""
        if cur.shape[0] > 6 and cur.shape[1] > 6:
            cur = cur[2:-2, 2:-2]
        h, w = cur.shape[:2]
        if self._gif_size is None:
            budget = self._gif_max_bytes / (self._gif_max_frames * 3)
            scale = min(1.0, (budget / max(1, h * w)) ** 0.5)
            self._gif_size = (max(1, int(w * scale)), max(1, int(h * scale)))
        if (w, h) != self._gif_size:
            from PIL import Image
            cur = np.asarray(Image.fromarray(cur).resize(self._gif_size, Image.BILINEAR))
        return np.ascontiguousarray(cur)

    def _gif_tick(self):
        if not self._gif or self._gif_full:
            return
        try:
            cur, _ = self._grab_region()
        except Exception:
            return
        if cur is None or cur.size == 0:
            return
        orig_h, orig_w = cur.shape[:2]
        cur = self._prepare_gif_frame(cur)
        pos = QCursor.pos()
        mx, my = self._gif_local(pos.x(), pos.y(), orig_h, orig_w, phys=False)
        now = time.monotonic()
        for gx, gy, t in self._gif_click_events:
            cx, cy = self._gif_local(gx, gy, orig_h, orig_w, phys=True)
            if 0 <= cx < cur.shape[1] and 0 <= cy < cur.shape[0]:
                self._gif_clicks.append((cx, cy, t))
        self._gif_click_events.clear()
        if not self._gif_hook:                 # 钩子不可用才退回按键边沿轮询
            down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
            if down and not self._gif_lbtn and 0 <= mx < cur.shape[1] and 0 <= my < cur.shape[0]:
                self._gif_clicks.append((mx, my, now))
            self._gif_lbtn = down
        self._gif_clicks = [c for c in self._gif_clicks if now - c[2] < 0.5]
        h, w = cur.shape[:2]
        if 0 <= mx < w and 0 <= my < h:
            self._draw_gif_overlay(cur, mx, my, now)
        n = len(self._gif_frames)
        if n >= self._gif_max_frames or (n + 1) * h * w * 3 > self._gif_max_bytes:
            self._gif_full = True
            self._gif_timer.stop()
            if self._gif_bar:
                self._gif_bar.set_status(f"● 已到上限 · {n} 帧，点停止保存")
            return
        self._gif_frames.append(cur)
        if self._gif_bar:
            el = int(time.monotonic() - self._gif_t0)
            self._gif_bar.set_status(f"● 录制中 {el // 60:02d}:{el % 60:02d} · {n + 1} 帧")

    @staticmethod
    def _encode_gif(frames, path):
        """Pillow 快速编码：10fps、无限循环。最多均匀抽取 20 帧构建统一 256 色调色板，
        避免百帧级录屏量化卡顿；使用 FASTOCTREE + 轻量量化提速 5~10 倍且保真无色偏。"""
        from PIL import Image
        h, w = frames[0].shape[:2]
        n = len(frames)
        pick = np.linspace(0, n - 1, min(20, n), dtype=int)
        sy, sx = max(2, h // 48), max(2, w // 48)
        strip = np.concatenate([np.ascontiguousarray(frames[int(i)][::sy, ::sx]) for i in pick],
                               axis=0)
        base = Image.fromarray(strip).quantize(
            colors=256, method=Image.Quantize.FASTOCTREE)
        imgs = [Image.fromarray(f).quantize(
                    palette=base, dither=Image.Dither.FLOYDSTEINBERG)
                for f in frames]
        imgs[0].save(path, save_all=True, append_images=imgs[1:],
                     duration=100, loop=0, optimize=False)

    def _stop_gif(self, save=True):
        if not getattr(self, "_gif", False):
            return
        if self._gif_timer:
            self._gif_timer.stop()
        if self._gif_start_timer:
            self._gif_start_timer.stop()
        # 第一时间卸载低级鼠标钩子，避免全系统鼠标延迟
        self._gif_remove_hook()
        frames = list(self._gif_frames)
        self._gif_frames = []
        if not save or not frames:
            self._exit_gif()
            return
        temp_dir = os.path.join(tempfile.gettempdir(), "SnapPin")
        os.makedirs(temp_dir, exist_ok=True)
        path = os.path.join(temp_dir, "gif_" + time.strftime("%Y%m%d_%H%M%S") + ".gif")
        glob = self._sel.translated(self._origin)
        if (QApplication.platformName() or "").lower() == "offscreen":
            try:
                self._encode_gif(frames, path)
            except Exception as e:
                QMessageBox.warning(self, "GIF 生成失败", str(e))
                self._exit_gif()
                return
            self._finish_gif_encoded(path, glob, frames)
            return
        # 真机桌面：立即隐藏覆盖层恢复桌面，后台线程编码 + QueuedConnection 回主线程（杜绝 lambda 跨线程死锁！）
        self._gif = False
        self.clearMask()
        self.hide()
        if self._gif_bar:
            self._gif_bar.on_stop = None
            self._gif_bar.on_cancel = self._cancel_gif_encoding
            if hasattr(self._gif_bar, "btn_stop"):
                self._gif_bar.btn_stop.setEnabled(False)
            self._gif_bar.set_status(f"● 正在生成 GIF（{len(frames)} 帧）…")
        self._gif_pending_glob = glob
        self._gif_pending_frames = frames
        t = QThread(self)
        w = _GifEncodeWorker(frames, path)
        w.moveToThread(t)
        t.started.connect(w.run)
        # 必须显式 QueuedConnection 连接到真实槽方法（禁止 lambda），确保回到 GUI 主线程执行！
        w.done.connect(self._on_gif_encoded_ok, Qt.QueuedConnection)
        w.failed.connect(self._on_gif_encoded_err, Qt.QueuedConnection)
        t.finished.connect(w.deleteLater)
        t.finished.connect(t.deleteLater)
        self._gif_encode_thread = t
        self._gif_encode_worker = w
        t.start()

    def _cancel_gif_encoding(self):
        self._gif_pending_frames = None
        self._teardown_gif_encoder(wait=False)
        self._exit_gif()
        self.close()

    def _teardown_gif_encoder(self, wait: bool = False):
        w = getattr(self, "_gif_encode_worker", None)
        t = getattr(self, "_gif_encode_thread", None)
        self._gif_encode_worker = None
        self._gif_encode_thread = None
        if w is not None:
            try:
                w.done.disconnect(self._on_gif_encoded_ok)
                w.failed.disconnect(self._on_gif_encoded_err)
            except Exception:
                pass
        if t is not None:
            try:
                t.quit()
                if wait and QThread.currentThread() is not t:
                    t.wait(1500)
            except Exception:
                pass

    def _on_gif_encoded_ok(self, path: str):
        glob = self._gif_pending_glob or self._sel.translated(self._origin)
        frames = self._gif_pending_frames
        self._gif_pending_glob = None
        self._gif_pending_frames = None
        self._teardown_gif_encoder(wait=True)
        if not frames:
            self._exit_gif()
            self.close()
            return
        self._finish_gif_encoded(path, glob, frames)

    def _on_gif_encoded_err(self, msg: str):
        self._gif_pending_glob = None
        self._gif_pending_frames = None
        self._teardown_gif_encoder(wait=True)
        self._exit_gif()
        QMessageBox.warning(None, "GIF 生成失败", msg)
        self.close()

    def _finish_gif_encoded(self, path, glob, frames):
        self._exit_gif()
        self.close()
        try:
            self._gif_result = GifResult(path, glob.topLeft(), frames)
        except Exception as e:
            QMessageBox.warning(None, "GIF 预览失败", str(e))

    def _exit_gif(self):
        self._gif = False
        if self._gif_timer:
            self._gif_timer.stop()
        if self._gif_start_timer:
            self._gif_start_timer.stop()
        self.clearMask()
        if self._gif_bar:
            self._gif_bar.on_stop = None
            self._gif_bar.on_cancel = None
            self._gif_bar.close()
            self._gif_bar = None
        self._gif_remove_hook()
        self._gif_frames = []
        self._gif_full = False
        self._gif_size = None

    # ------------------------------------------------ 长截图（透明洞 + 定时抓屏拼接）
    def _enter_longshot(self):
        if self._sel.isNull():
            return
        if longshot_pixpin.cv2 is None:
            QMessageBox.warning(self, "无法启动长截图", "缺少 OpenCV (cv2) 依赖，无法进行滚动拼接。")
            return
        self._longshot = True
        self._tool = None
        self.toolbar.highlight_tool("longshot")
        # 选区在长截图期间**冻结**：进模式前遗留的拖拽/移动态必须先清掉，
        # 否则鼠标一动就按旧状态平移/缩放选区（用户实测「框选位置会变、
        # 一变拼接就乱」）。鼠标事件本身也在 longshot 下直接吞掉。
        self._selecting = False
        self._outside_press = None
        self._move_mode = None
        self._drag_moved = False
        self._drawing = None
        self.setCursor(Qt.ArrowCursor)
        self._ls_remote = _is_remote_display()
        self._ls_pv_excluded = False
        self._ls_reset_state()
        self._ls_install_wheel_hook()
        self._make_preview()
        # 长截图期间整个覆盖层镂空，只留选区边框和工具栏：
        # 选区外也恢复实时桌面（不再顶着进入长截图时的暗化快照），
        # 滚动页面时四周不会出现“背景被钉死”的割裂感；框选本身固定不动。
        # 注意：绝不对覆盖层（红框 + 工具栏）调用 WDA_EXCLUDEFROMCAPTURE！
        # 覆盖层已通过 mask 镂空在选区外，不进抓帧；加 WDA 会导致远程屏幕
        # （ToDesk/向日葵/GameViewer/RDP 等）直接隐身抹掉红框和工具栏！
        self._refresh_ls_mask()
        self.update()        # 立即整窗重绘：清除旧蓝框/手柄像素，四边同步切为长截图红框
        if getattr(self, "_ls_timer", None) is None:
            # PixPin 用 100ms 定时器抓帧（0x14003E7FB / QTimer::start(timer,100)）；
            # 更快只会重复抓到同一画面，白白耗 CPU
            self._ls_timer = QTimer(self,
                                    interval=longshot_pixpin.FRAME_INTERVAL_MS)
            self._ls_timer.timeout.connect(self._ls_step)
        self._ls_timer.start()
        # setMask 是异步窗口系统操作：立即抓首帧会抓到覆盖层自己的暗化画面，
        # 之后所有对齐都拿这张脏参考帧当基准 → 用户实测「完全拼不上」。
        # 延后到镂空真正上屏后的稳定帧再取首帧。用有 parent 的定时器，
        # 覆盖层被 WA_DeleteOnClose 销毁后不会回调到已删除对象。
        if getattr(self, "_ls_start_timer", None) is None:
            self._ls_start_timer = QTimer(self)
            self._ls_start_timer.setSingleShot(True)
            self._ls_start_timer.timeout.connect(self._ls_begin)
        self._ls_start_timer.start(100)
        self.activateWindow()
        self.setFocus()
        QToolTip.hideText()      # 进入前悬停留下的提示气泡会压在选区上被抓进长图

    def _ls_reset_state(self):
        self._ls_dir = "v"        # 拼接方向：v=上下滚动 / h=左右滚动
        self._ls_prev = None      # 最近一帧（管线态，预览窗画视口框用）
        self._ls_stitched = None  # 长图（管线态；横向为转置态）
        self._ls_esc_t = 0.0      # 双击 Esc 退出的第一下时间戳
        self._ls_len = 0
        self._ls_view = 0
        self._ls_full = False
        self._ls_preview_h = 0
        self._ls_preview_t = 0.0
        self._ls_rejected = 0     # 未匹配丢弃的帧数（预览窗显示「拒 N 帧」）
        self._ls_miss = 0         # 连续「无新内容」计数（自动滚动判定到底用）
        self._ls_auto_armed = False  # 自动滚动期间是否已把指针放到选区中心
        self._ls_begin_tries = 0
        self._ls_err_count = 0
        self._ls_wheel_dir = 0
        self._ls_wheel_t = 0.0
        # 冻结基准：进模式/切方向时以当前选区为准，之后任何路径都不得改框
        self._ls_frozen_sel = QRect(self._sel)
        self._ls_conf = 0.0       # 最近一帧的匹配置信度
        self._pp = None           # longshot_pixpin.PixPinLongShot 引擎

    def _toggle_auto_scroll(self, direction=1):
        """自动滚动（direction: +1 向下 / -1 向上）：程序按固定节奏朝该方向滚，
        每步等拼好再滚下一步，避免赌用户速度。再点同一方向=停止。"""
        if getattr(self, "_ls_auto", False):
            same = direction == getattr(self, "_ls_auto_dir", 1)
            self._stop_auto_scroll()
            if same:
                return
        if self._ls_stitched is None:
            self._ls_begin()
            if self._ls_stitched is None:
                if getattr(self, "_ls_bar", None) is not None:
                    self._ls_bar.flash("首帧初始化中，请稍候…", 1200)
                return
        self._ls_auto = True
        self._ls_auto_dir = 1 if direction >= 0 else -1
        self._ls_auto_last_len = self._ls_len
        self._ls_auto_last_grow_t = time.monotonic()
        self._ls_auto_stall = 0
        self._ls_auto_step_scale = 1.0
        self._ls_auto_armed = False   # 本次自动滚动是否已经动过指针（只动一次）
        self._ls_rejected = 0
        QToolTip.hideText()
        if getattr(self, "_ls_bar", None) is not None:
            self._ls_bar.set_auto(self._ls_auto_dir)
        if self._ls_auto_timer is None:
            # 高频流畅小步滚动（150ms/步 ≈ 6.5 步/秒），彻底消除旧版 400ms 死等卡顿
            self._ls_auto_timer = QTimer(self, interval=150)
            self._ls_auto_timer.timeout.connect(self._auto_tick)
        self._ls_auto_timer.start()
        self._auto_scroll_step()

    # 滚轮必须由**真实输入**驱动：Chromium 会直接丢弃 PostMessage/
    # PostThreadMessage 送来的合成 WM_MOUSEWHEEL（实测滚动量 0，把窗口抬到
    # 前台也一样），而真实输入的目标就是**指针下方的窗口**。所以指针必须
    # 落在选区里，做法是：开启自动滚动时移动**一次**，把指针放到选区中心
    # （用户要求的「截图中间」），之后全程不再移动、不再激活任何窗口，
    # 每步就在指针原地注入滚轮——页面滚，鼠标不动。
    def _ls_phys(self, pt: QPoint):
        """全局逻辑点 → 虚拟桌面真实物理像素（兼容混合 DPI 多屏）。"""
        local = pt - self._origin
        return self._local_to_phys(local)

    def _ls_cursor_inside(self) -> bool:
        """指针是否还在选区（Win32 物理像素 → 覆盖层局部逻辑像素后判断）。"""
        pt = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return False
        return self._sel.contains(self._phys_to_local(pt.x, pt.y))

    def _auto_scroll_step(self) -> bool:
        """朝 _ls_auto_dir 滚一步；返回是否真的注入了滚轮。

        指针被用户移出选区（去点停止/去做别的）时本步不注入，返回 False：
        绝不把指针拽回来。"""
        if not getattr(self, "_longshot", False):
            return False
        g = self._sel.translated(self._origin)
        # 步进按拼接轴视口减半（夹在 80~240）：固定 240 在小选区一步滚掉大半
        # 视口，重叠不足对齐必失败 → 自动滚动看着“滚了但一直拼不上”
        axis = g.width() if getattr(self, "_ls_dir", "v") == "h" else g.height()
        scale = float(getattr(self, "_ls_auto_step_scale", 1.0))
        # 平滑小步滚轮（默认接近单格 120，按选区自适应在 60..160 之间），帧间重叠率高且不掉帧
        base_step = max(60, min(140, axis // 3))
        step = max(48, min(160, int(round(base_step * scale))))
        d = getattr(self, "_ls_auto_dir", 1)          # +1 下/右，-1 上/左
        if getattr(self, "_ls_dir", "v") == "h":
            msg, delta = 0x1000, step * d             # 横向滚轮：右正左负
        else:
            msg, delta = 0x0800, -step * d
        if self._ls_cursor_inside():
            self._ls_wheel(msg, delta)                # 就在指针原地滚
            return True
        if getattr(self, "_ls_auto_armed", False):
            return False                             # 用户把鼠标移开了：不抢
        cx, cy = self._ls_phys(g.center())
        user32.SetCursorPos(cx, cy)                  # 全程唯一一次移动指针
        self._ls_auto_armed = True
        self._ls_wheel(msg, delta)
        return True

    def _ls_install_wheel_hook(self):
        """超轻量鼠标滚轮方向钩子（仅记录滚轮方向与时间戳，不拦截/不修改任何消息）。

        用于 PDF 遇到连续两张一模一样图片时，给匹配引擎提供物理滚动方向先验，
        打破周期内容平局；离屏模式跳过，退出长截图时第一时间卸载。"""
        if self._ls_wheel_hook or (QApplication.platformName() or "").lower() == "offscreen":
            return
        try:
            HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                                          wintypes.WPARAM, wintypes.LPARAM)
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC,
                                                 ctypes.c_void_p, wintypes.DWORD]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                              wintypes.WPARAM, wintypes.LPARAM]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]

            def _cb(code, wparam, lparam):
                if code >= 0 and wparam in (0x020A, 0x020E) and lparam:
                    try:
                        ms = ctypes.cast(lparam, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                        delta = ctypes.c_short((ms.mouseData >> 16) & 0xFFFF).value
                        if delta != 0:
                            is_h = (getattr(self, "_ls_dir", "v") == "h")
                            if wparam == 0x020A and not is_h:
                                # 纵向滚轮：delta < 0 向下滚（+1），delta > 0 向上滚（-1）
                                self._ls_wheel_dir = 1 if delta < 0 else -1
                                self._ls_wheel_t = time.monotonic()
                            elif wparam == 0x020E and is_h:
                                # 横向滚轮：delta > 0 向右滚（+1），delta < 0 向左滚（-1）
                                self._ls_wheel_dir = 1 if delta > 0 else -1
                                self._ls_wheel_t = time.monotonic()
                            elif wparam == 0x020A and is_h:
                                # 横向模式下常见 Shift+纵向滚轮：向下滚动向右滚
                                if user32.GetAsyncKeyState(0x10) & 0x8000:
                                    self._ls_wheel_dir = 1 if delta < 0 else -1
                                    self._ls_wheel_t = time.monotonic()
                    except Exception:
                        pass
                return user32.CallNextHookEx(None, code, wparam, lparam)

            self._ls_wheel_cb = HOOKPROC(_cb)
            self._ls_wheel_hook = user32.SetWindowsHookExW(14, self._ls_wheel_cb, None, 0) or None
        except Exception:
            self._ls_wheel_hook = None

    def _ls_remove_wheel_hook(self):
        if getattr(self, "_ls_wheel_hook", None):
            try:
                user32.UnhookWindowsHookEx(ctypes.c_void_p(self._ls_wheel_hook))
            except Exception:
                pass
            self._ls_wheel_hook = None
        self._ls_wheel_cb = None

    def _ls_scroll_hint(self) -> int:
        """最近 0.9s 内的物理滚轮/自动滚动方向先验（+1 下/右，-1 上/左，0 无先验）。"""
        if getattr(self, "_ls_auto", False):
            return 1 if getattr(self, "_ls_auto_dir", 1) >= 0 else -1
        if time.monotonic() - getattr(self, "_ls_wheel_t", 0.0) <= 0.9:
            return int(getattr(self, "_ls_wheel_dir", 0))
        return 0

    def _ls_wheel(self, msg: int, delta: int):
        try:
            self._ls_wheel_dir = 1 if getattr(self, "_ls_auto_dir", 1) >= 0 else -1
            self._ls_wheel_t = time.monotonic()
            user32.mouse_event(msg, 0, 0, delta & 0xFFFFFFFF, 0)
        except Exception:
            pass

    def _auto_tick(self):
        if not self._ls_auto:
            return
        if getattr(self, "_ls_auto_armed", False) and not self._ls_cursor_inside():
            self._ls_auto_last_grow_t = time.monotonic()
            return                          # 指针不在选区：暂停，不计「到底」
        now = time.monotonic()
        if self._ls_len > self._ls_auto_last_len:
            actual = self._ls_len - self._ls_auto_last_len
            g = self._sel.translated(self._origin)
            axis = max(1, (g.width() if getattr(self, "_ls_dir", "v") == "h" else g.height()) * self._dpr)
            target = max(40.0, axis * 0.28)
            sc = float(getattr(self, "_ls_auto_step_scale", 1.0))
            if actual > target * 1.45:
                sc = max(0.50, sc * 0.86)
            elif actual < target * 0.40:
                sc = min(1.45, sc * 1.12)
            self._ls_auto_step_scale = sc
            self._ls_auto_last_len = self._ls_len
            self._ls_auto_last_grow_t = now
            self._ls_auto_stall = 0
        else:
            # 连续滚了 2.2s 无增长 → 判定到达页尾自动停止
            if now - getattr(self, "_ls_auto_last_grow_t", now) >= 2.2:
                self._stop_auto_scroll()
                return
        # 若刚发生匹配拒帧（滚太快），短暂缓 1 拍并略降步幅让匹配引擎追上
        if self._pp is not None and getattr(self._pp, "reject_streak", 0) >= 1:
            self._ls_auto_step_scale = max(0.50, float(getattr(self, "_ls_auto_step_scale", 1.0)) * 0.85)
            return
        self._auto_scroll_step()

    def _stop_auto_scroll(self):
        if getattr(self, "_ls_auto", False):
            self._ls_auto = False
            if getattr(self, "_ls_auto_timer", None):
                self._ls_auto_timer.stop()
            if getattr(self, "_ls_bar", None) is not None:
                try:
                    self._ls_bar.set_auto(0)
                except RuntimeError:
                    pass

    def _set_ls_dir(self, d: str):
        """切换拼接方向（预览窗 竖向/横向）：清空已拼内容，以当前画面为新
        首帧重新起拼。两种方向共用同一套行式拼接管线（横向帧先转置进管线）。
        首帧延迟 100ms：切换瞬间预览窗/覆盖层可能正处重绘中，同步抓到半重绘
        画面后参考帧就废了——实测偶发「切向后全程拼不上」的根源之一。"""
        if d == getattr(self, "_ls_dir", "v") or not self._longshot:
            return
        self._stop_auto_scroll()
        self._ls_reset_state()
        self._ls_dir = d
        if self._preview:
            self._preview.clear()              # 先清空，set_dir 再给方向化提示
        if getattr(self, "_ls_bar", None) is not None:
            self._ls_bar.set_dir(d)
        if self._preview is not None:
            self._preview.unfreeze()
        if getattr(self, "_ls_start_timer", None) is None:   # 防御：未经 _enter_longshot
            self._ls_start_timer = QTimer(self)
            self._ls_start_timer.setSingleShot(True)
            self._ls_start_timer.timeout.connect(self._ls_begin)
        self._ls_start_timer.start(100)

    def _ls_begin(self):
        """首帧：登记参考并起引擎（PixPin `updateReference` 0x1400CE340）。

        由 `_enter_longshot` 延迟触发，确保镂空已真正上屏——同步抓首帧会抓到
        覆盖层自己的暗化画面，之后所有匹配都拿这张脏参考帧当基准。
        远程/切屏瞬态抓帧失败时自动重试（最多 5 次），避免永久卡在空画布。
        """
        if not self._longshot or self._ls_stitched is not None:
            return
        # 占位提示（「滚动页面 / 开始拼接」）必须在**抓首帧之前**清掉：
        # 预览窗压在选区上时，首帧会把这段文字当页面内容拼进长图头部，
        # 而且它进了参考帧就再也去不掉（用户看到的「小水印」）。
        if self._preview is not None:
            self._preview.placeholder_off()
        QToolTip.hideText()                   # 残留的按钮提示气泡同理
        try:
            frame = self._grab_frame_rgb()
        except Exception:
            frame = None
        if frame is None or frame.size == 0:
            self._ls_begin_tries = getattr(self, "_ls_begin_tries", 0) + 1
            if self._ls_begin_tries <= 5 and getattr(self, "_ls_start_timer", None) is not None:
                self._ls_start_timer.start(150)
                return
            if getattr(self, "_ls_bar", None) is not None:
                self._ls_bar.flash("抓屏失败，已退出长截图", 2000)
            self._exit_longshot()
            return
        try:
            self._pp = longshot_pixpin.PixPinLongShot(1 if self._ls_dir == "h" else 0)
            self._pp.feed(frame)
        except Exception:
            import traceback
            traceback.print_exc()
            self._exit_longshot()
            return
        self._ls_stitched = self._pp.canvas
        self._ls_len = int(self._pp.canvas.shape[0])
        self._ls_prev = (frame if self._ls_dir == "v"
                         else np.ascontiguousarray(np.rot90(frame, k=-1)))
        self._ls_view = 0
        self._ls_miss = 0
        self._ls_err_count = 0
        self._update_preview(force=True)

    def _grab_sel_rgb(self):
        """按真实虚拟桌面物理像素抓取选区 RGB888 数组（多屏/混合 DPI 精准无偏移）。

        优先 Win32 BitBlt；离屏自测或 BitBlt 失败时回退 QScreen.grabWindow(0)
        并按覆盖层局部坐标裁切（绝不把全局坐标直接塞给 grabWindow(0, x, y, w, h)）。"""
        r = self._sel & QRect(0, 0, self.width(), self.height())
        if r.width() <= 0 or r.height() <= 0:
            return None
        dpr = getattr(self, "_dpr", 1.0) or 1.0
        px, py = self._local_to_phys(r.topLeft())
        pw = max(1, int(round(r.width() * dpr)))
        ph = max(1, int(round(r.height() * dpr)))
        arr = _grab_phys_rgb(px, py, pw, ph)
        if arr is not None and arr.size > 0:
            return arr
        # 回退路径：抓当前屏幕整帧再按局部坐标裁切（兼容 offscreen 与特殊驱动）
        full = self._screen.grabWindow(0)
        if full.isNull():
            return None
        fdpr = full.devicePixelRatio() or dpr
        src = QRect(int(round(r.x() * fdpr)), int(round(r.y() * fdpr)),
                    max(1, int(round(r.width() * fdpr))),
                    max(1, int(round(r.height() * fdpr))))
        src = src & QRect(0, 0, full.width(), full.height())
        if src.width() <= 0 or src.height() <= 0:
            return None
        img = full.copy(src).toImage().convertToFormat(QImage.Format_RGB888)
        h, w = img.height(), img.width()
        if w <= 0 or h <= 0:
            return None
        buf = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(
            h, img.bytesPerLine())
        buf = buf[:, :w * 3].reshape(h, w, 3)
        return np.array(buf)                  # 必须真拷贝（底层内存随 img 释放）

    def _grab_region(self):
        """只抓选区洞（供 GIF 录制等场景使用），返回 (彩色RGB, 灰度)。"""
        color = self._grab_sel_rgb()
        if color is None:
            return np.empty((0, 0, 3), dtype=np.uint8), np.empty((0, 0), dtype=np.int16)
        gray = np.ascontiguousarray(color[:, :, 1].astype(np.int16))
        if getattr(self, "_ls_dir", "v") == "h" and getattr(self, "_longshot", False):
            color = np.ascontiguousarray(color.transpose(1, 0, 2))
            gray = np.ascontiguousarray(gray.T)
        return color, gray

    # ---- 匹配内核：全部委托给 longshot_pixpin（PixPin QLongScreenShot 复刻）----
    # 位移搜索、阈值、投票、置信度判据都在引擎里，capture 只负责抓帧与 UI。

    def _grab_frame_rgb(self):
        """抓选区为 RGB 数组（**不**做方向转置：转置由 PixPin 引擎内部完成）。"""
        return self._grab_sel_rgb()

    def _ls_step(self):
        """抓一帧交给 PixPin 引擎（`QTimer` 100ms 驱动，与 PixPin 一致）。

        对齐 `doMatch`(0x1400C7470)：抓帧 → `findOffset` → **status 0 才拼**。
        status 1（到底 / 无新内容）与 2（未匹配）都不改动长图——PixPin 没有
        任何「硬衔接」或兜底拼接，对不上就等下一帧。
        """
        if not self._longshot or self._ls_stitched is None or self._ls_full:
            return
        if getattr(self, "_ls_frozen_sel", None) is not None \
                and self._sel != self._ls_frozen_sel:
            # 兜底：抓帧区域一旦变了，位移匹配全部作废（用户实测「一变就异常」）。
            # 选区的所有鼠标路径都已冻结，这里只防将来新增路径。
            self._sel = QRect(self._ls_frozen_sel)
            self._refresh_ls_mask()
        try:
            cur = self._grab_frame_rgb()
            if cur is None or cur.size == 0:
                return
            st, off, conf = self._pp.feed(cur, scroll_dir=self._ls_scroll_hint())
        except Exception:
            import traceback
            traceback.print_exc()
            self._ls_err_count = getattr(self, "_ls_err_count", 0) + 1
            if self._ls_err_count >= 10:
                self._exit_longshot()
            return
        self._ls_err_count = 0
        self._ls_conf = conf
        if st == longshot_pixpin.ERR_OK:
            self._ls_stitched = self._pp.canvas
            self._ls_len = int(self._pp.canvas.shape[0])
            self._ls_view = off
            self._ls_prev = (cur if self._ls_dir == "v"
                             else np.ascontiguousarray(np.rot90(cur, k=-1)))
            self._ls_miss = 0
            if getattr(self, "_ls_bar", None) is not None and self._ls_rejected >= 2:
                self._ls_bar.clear_flash()
            self._ls_rejected = 0
            self._update_preview()
            # 长图内存保护：PixPin 每帧整图重拷、不设上限；这里到 150MB 停
            if int(self._pp.canvas.nbytes) > 150 * 1024 * 1024:
                self._ls_full = True
        elif st == longshot_pixpin.ERR_BOTTOM:
            # 无新内容（静止 / 滚回已捕获区）：长图不动，但用户视口回到
            # 了长图行 off——绿框必须跟着走（PixPin 同样用该锚点同步视口）
            self._ls_view = off
            self._ls_miss = getattr(self, "_ls_miss", 0) + 1
            self._update_preview()
        else:
            self._ls_rejected += 1
            self._ls_miss = 0
            streak = getattr(self._pp, "reject_streak", 0)
            if streak == 2 and getattr(self, "_ls_bar", None) is not None:
                self._ls_bar.flash("滚太快，稍回滚对齐", 1500)

    def _ls_manual_append(self):
        """按 Space 手动补拼一帧（应对纯白页/大幅跳转），不丢失拼接衔接。"""
        if not getattr(self, "_longshot", False) or self._pp is None:
            return
        try:
            cur = self._grab_frame_rgb()
        except Exception:
            cur = None
        if cur is None or cur.size == 0:
            return
        self._pp.append_manual(cur)
        self._ls_stitched = self._pp.canvas
        self._ls_len = int(self._pp.canvas.shape[0])
        self._ls_view = max(0, self._ls_len - cur.shape[0])
        self._ls_prev = (cur if self._ls_dir == "v"
                         else np.ascontiguousarray(np.rot90(cur, k=-1)))
        self._ls_rejected = 0
        self._update_preview(force=True)
        if getattr(self, "_ls_bar", None) is not None:
            self._ls_bar.flash("已手动补拼 1 帧", 1200)

    def _on_ls_trim_changed(self, _top: float, _bottom: float):
        if getattr(self, "_longshot", False):
            self._update_preview(force=True)

    def _make_preview(self):
        self._preview = LongshotPreview(target_screen=self._screen, cfg=self._cfg)
        self._preview.trim_changed.connect(self._on_ls_trim_changed)
        self._place_preview(getattr(self, "_ls_dir", "v") == "h")
        self._update_preview()
        self._preview.show()
        self._preview.raise_()
        # 不默认对预览窗设置 WDA_EXCLUDEFROMCAPTURE：
        # 远程屏幕下 WDA 会让预览窗彻底隐身；通过 _place_preview 避开选区外侧即可
        # 零水印 + 远程 100% 可见，仅本地非远程且极端全屏重叠时按需启用。
        if getattr(self, "_ls_bar", None) is None:
            self._ls_bar = LongshotToolbar(self, cfg=self._cfg)
            self._ls_bar.sig_dir.connect(self._toggle_ls_dir)
            self._ls_bar.sig_auto.connect(self._toggle_auto_scroll)
            self._ls_bar.sig_close.connect(self._cancel)
            self._ls_bar.sig_save.connect(self._save_longshot)
            self._ls_bar.sig_copy.connect(self._finish_longshot)
            self._ls_bar.sig_finish.connect(self._finish_longshot)
            self._ls_bar.sig_pin.connect(self._pin_longshot)
            self._ls_bar.sig_pin_translate.connect(self._pin_longshot_translate)
        if self._toolbar is not None:
            self._toolbar.hide()
        self._ls_bar.set_dir(getattr(self, "_ls_dir", "v"))
        self._place_ls_bar()
        self._ls_bar.show()
        self._ls_bar.raise_()

    def _refresh_ls_mask(self, force: bool = False):
        """重建镂空区域：选区只留边框、外加工具栏区域。

        带几何缓存：选区与工具栏坐标未变时绝不重复调 SetWindowRgn(setMask)，
        彻底消除滚动期间 DWM 反复重合成导致的桌面卡顿与闪烁。"""
        if not getattr(self, "_longshot", False):
            return
        bar = getattr(self, "_ls_bar", None)
        bar_geo = QRect(bar.geometry()) if (bar is not None and not bar.isHidden()) else QRect()
        key = (QRect(self._sel), bar_geo)
        if not force and getattr(self, "_ls_mask_key", None) == key:
            return
        self._ls_mask_key = key
        ring = QRegion(self._sel.adjusted(-4, -4, 4, 4)) - QRegion(self._sel)
        if not bar_geo.isNull():
            ring += QRegion(bar_geo)
        self.setMask(ring)

    def _place_ls_bar(self):
        """把长截图工具栏摆到选区下方（放不下就上方）——用屏幕坐标，
        因为它是独立顶层窗口，不跟覆盖层的局部坐标。"""
        bar = getattr(self, "_ls_bar", None)
        if bar is None:
            return
        bar.adjustSize()
        # 与普通截图工具栏一致：靠选区右边缘对齐（用户实测两处位置不同）
        bx = self._sel.right() - bar.width() + 1
        by = self._sel.bottom() + 8
        if by + bar.height() > self.height() - 4:
            by = self._sel.y() - bar.height() - 8
        bar.move(max(4, min(bx, self.width() - bar.width() - 4)), max(4, by))
        self._refresh_ls_mask()

    def _update_preview(self, force=False):
        """固定比例预览：按真实截图的固定缩放比生成缩略图（宽/高由选区尺寸
        决定且永不变化），内容增长只沿拼接方向延伸图像，面板内自动滚动跟随
        当前视口；绿色框标出视口所在的段。"""
        if self._preview is None or self._ls_stitched is None:
            return
        now = time.monotonic()
        # 节流：长度没长够 8 行且**视口没动**才跳过——视口变了绿框必须重画
        view_moved = self._ls_view != getattr(self, "_ls_preview_view", -1)
        if not force and self._ls_preview_h and \
                self._ls_len - self._ls_preview_h < 8 and not view_moved and \
                now - self._ls_preview_t < 0.12:
            return
        self._ls_preview_h = self._ls_len
        self._ls_preview_view = self._ls_view
        self._ls_preview_t = now
        c = self._ls_stitched
        hdir = getattr(self, "_ls_dir", "v") == "h"
        if hdir:
            # 必须 rot90(k=1) 而不是 transpose：引擎用 rot90(k=-1) 进管线，
            # 逆变换 = 转置 + 上下翻转。只转置会让整张长图上下颠倒（用户实测
            # 「文字正反不对」就是这个）
            c = np.ascontiguousarray(np.rot90(c, k=1))
        h, w = c.shape[:2]
        # 竖向边距略窄时，优先适度收窄预览窗以完全贴在选区外侧、不与选区重叠
        side_gap = max(self.width() - self._sel.right() - 20, self._sel.left() - 20)
        self._preview.freeze(hdir, self._sel.width(), self._sel.height(), max_v_w=side_gap)
        scale = self._preview._scale
        tw = max(8, int(w * scale))                  # 跨轴：铺满面板（恒定）
        th = max(8, int(h * scale))                  # 拼接轴：随内容延伸
        if longshot_pixpin.cv2 is not None:
            resized = np.ascontiguousarray(longshot_pixpin.cv2.resize(
                c, (tw, th), interpolation=longshot_pixpin.cv2.INTER_AREA))
            data = resized.tobytes()
            img = QImage(data, tw, th, tw * 3, QImage.Format_RGB888)
            pix = QPixmap.fromImage(img)
        else:
            sy = max(1, int(round(1.0 / max(scale, 1e-6))))
            small = np.ascontiguousarray(c[::sy, ::sy])
            sh, sw = small.shape[:2]
            data = small.tobytes()
            img = QImage(data, sw, sh, sw * 3, QImage.Format_RGB888)
            pix = QPixmap.fromImage(img).scaled(
                tw, th, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        # 视口指示框（绿）：视口在长图中的段 → 缩略图坐标
        # 视口在拼接轴上的长度 = 管线帧 axis0（横向已转置，axis0 就是原 x 宽）
        Hf = self._ls_prev.shape[0] if self._ls_prev is not None else 0
        # 拼接轴在显示坐标系里的长度：竖向=图像高(h)、横向=图像宽(w)
        extent = w if hdir else h
        a0 = max(0, min(extent, self._ls_view))
        a1 = max(0, min(extent, self._ls_view + Hf))
        vp = None
        if a1 > a0:
            p = QPainter(pix)
            p.setPen(QPen(QColor("#3AD05A"), 2))
            p.setBrush(Qt.NoBrush)
            if hdir:
                x0 = a0 * pix.width() // extent
                x1 = a1 * pix.width() // extent
                p.drawRect(int(x0) + 1, 1, max(3, int(x1 - x0) - 2), pix.height() - 3)
                vp = (int(x0), int(x1))
            else:
                y0 = a0 * pix.height() // extent
                y1 = a1 * pix.height() // extent
                p.drawRect(1, int(y0) + 1, pix.width() - 3, max(3, int(y1 - y0) - 2))
                vp = (int(y0), int(y1))
            p.end()
        # 状态行不再向用户显示任何调试信息（长宽、拒帧数都不给看）
        note = ""
        self._preview.set_pix(pix, note, vp)
        if getattr(self, "_ls_bar", None) is not None:
            t0, t1 = self._preview.trim_rows(w if hdir else h)
            dw = max(1, w - t0 - t1) if hdir else w
            dh = h if hdir else max(1, h - t0 - t1)
            self._ls_bar.set_size(dw, dh)
            self._place_ls_bar()      # 尺寸标签变宽后重新贴合 + 同步镂空区域
        self._place_preview(hdir)

    def _sync_preview_affinity(self):
        """仅当非远程屏幕且预览窗确实压在选区上时，才对预览窗启用防抓屏穿透。

        95%+ 常规选区预览窗在选区外侧零重叠，无需 WDA；远程屏幕一律禁用 WDA，
        防止远程控屏流把预览窗整块抹除。"""
        if self._preview is None:
            return
        sel_glob = self._sel.translated(self._origin)
        overlaps = self._preview.geometry().intersects(sel_glob)
        want = bool(overlaps and not getattr(self, "_ls_remote", False))
        if want != getattr(self, "_ls_pv_excluded", False):
            _exclude_from_capture(self._preview, want)
            self._ls_pv_excluded = want

    def _place_preview(self, hdir: bool):
        """预览窗定位：竖向=选区右侧垂直居中（放不下切左/下/上）；横向=工具栏下方。

        LongshotPreview 是独立顶层窗口，必须叠加 self._origin 转为全局屏幕坐标，
        否则副屏/扩展屏上的预览窗会飞到主屏去。"""
        if self._preview is None:
            return
        if hdir:
            x = self._sel.x() + max(0, (self._sel.width() - self._preview.width()) // 2)
            y = self._sel.bottom() + 8
            if getattr(self, "_ls_bar", None) is not None:
                y = self._ls_bar.y() + self._ls_bar.height() + 8
            if y + self._preview.height() > self.height() - 4:
                y = max(4, self._sel.y() - self._preview.height() - 8)
            x = max(4, min(x, self.width() - self._preview.width() - 4))
        else:
            # 竖向：右侧 → 左侧 → 选区下方 → 选区上方 → 贴边。
            w_pv, h_pv = self._preview.width(), self._preview.height()
            y_mid = self._sel.y() + max(0, (self._sel.height() - h_pv) // 2)
            if self._sel.right() + 16 + w_pv <= self.width() - 4:
                x = self._sel.right() + 16
                y = y_mid
            elif self._sel.left() - w_pv - 16 >= 4:
                x = self._sel.left() - w_pv - 16
                y = y_mid
            else:
                x = max(4, min(self._sel.x()
                               + max(0, (self._sel.width() - w_pv) // 2),
                               self.width() - w_pv - 4))
                if self._sel.bottom() + 8 + h_pv <= self.height() - 4:
                    y = self._sel.bottom() + 8
                else:
                    y = max(4, self._sel.y() - h_pv - 8)
            y = max(4, min(y, self.height() - h_pv - 4))
            x = max(4, x)
        self._preview.move(self._origin.x() + x, self._origin.y() + y)
        self._sync_preview_affinity()

    def _longshot_pixmap(self) -> QPixmap:
        hdir = getattr(self, "_ls_dir", "v") == "h"
        t0, t1 = (self._preview.trim_rows(int(self._ls_stitched.shape[0]))
                  if self._preview is not None and self._ls_stitched is not None else (0, 0))
        pp = getattr(self, "_pp", None)
        if pp is not None and pp.has_ref:
            c = pp.result(trim_top=t0, trim_bottom=t1)
        else:
            raw = self._ls_stitched
            total = int(raw.shape[0])
            s0 = max(0, min(total - 1, t0))
            s1 = max(s0 + 1, total - max(0, t1))
            c = raw[s0:s1]
            if hdir:
                c = np.ascontiguousarray(np.rot90(c, k=1))
        h, w = c.shape[:2]
        data = c.tobytes()        # 必须持有引用：QImage 不拥有内存
        img = QImage(data, w, h, w * 3, QImage.Format_RGB888)
        return QPixmap.fromImage(img)

    def _finish_longshot(self):
        if self._ls_stitched is None or self._ls_stitched.size == 0:
            self._exit_longshot()
            self.close()
            return
        # PixPin 没有「收尾补尾」：compose 每次都把整帧写进画布
        pix = self._longshot_pixmap()
        clipimg.copy_image(pix)          # 只写无损格式（无 jpeg/webp）
        self.sig_copied.emit()           # 主窗口显式落库剪贴板历史
        try:                                  # 诊断用：保留原始长图 PNG，便于核对
            path = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                                "SnapPin", "last_longshot.png")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            pix.save(path, "PNG")
            print(f"LONGSHOT {pix.width()}x{pix.height()} -> {path}", flush=True)
        except Exception as e:
            print(f"LONGSHOT save failed: {e}", flush=True)
        self._exit_longshot()
        self.close()

    def _pin_longshot(self, translate: bool = False):
        """把当前长图钉到桌面：PinWindow 会按屏幕大小自动缩放，滚轮可再缩放。

        translate=True 时钉出后立即开始翻译（工具栏「钉图并翻译」）。"""
        if self._ls_stitched is None or self._ls_stitched.size == 0:
            self._exit_longshot()
            self.close()
            return
        # PixPin 没有「收尾补尾」：compose 每次都把整帧写进画布
        pix = self._longshot_pixmap()
        glob = self._sel.translated(self._origin)
        self._exit_longshot()
        if translate:
            self.sig_pin_translate.emit(pix, glob)
        else:
            self.sig_pin.emit(pix, glob)
        self.close()

    def _save_longshot(self):
        """另存长截图：用户选位置后写文件，成功即退出并关闭截图。"""
        if self._ls_stitched is None or self._ls_stitched.size == 0:
            self._exit_longshot()
            self.close()
            return
        # PixPin 没有「收尾补尾」：compose 每次都把整帧写进画布
        pix = self._longshot_pixmap()
        d = os.path.join(os.path.expanduser("~"), "Pictures", "SnapPin")
        os.makedirs(d, exist_ok=True)
        default = os.path.join(d, "长截图_" + time.strftime("%Y-%m-%d_%H%M%S") + ".png")
        path, _ = QFileDialog.getSaveFileName(
            self, "保存长截图", default, "PNG 图片 (*.png);;JPEG 图片 (*.jpg)")
        if not path:
            return                            # 用户取消：留在长截图模式
        if not os.path.splitext(path)[1]:
            path += ".png"
        # JPEG 是唯一有损选项：显式给 100，别用 Qt 默认质量 75 把文字压糊
        fmt = "JPEG" if os.path.splitext(path)[1].lower() in (".jpg", ".jpeg") else "PNG"
        if not pix.save(path, fmt, 100 if fmt == "JPEG" else -1):
            QMessageBox.warning(self, "保存失败", f"无法写入：\n{path}")
            return
        self.sig_saved.emit(path)
        self._exit_longshot()
        self.close()

    def _exit_longshot(self):
        self._ls_remove_wheel_hook()
        if getattr(self, "_longshot", False):
            self._longshot = False
            self._stop_auto_scroll()
            if getattr(self, "_ls_timer", None):
                self._ls_timer.stop()
            if getattr(self, "_ls_start_timer", None):
                self._ls_start_timer.stop()
            # 退出后覆盖层要重新参与抓屏：普通截图/贴图都可能把屏幕本身当素材
            _exclude_from_capture(self, False)
            self._ls_mask_key = None
            self.clearMask()
            self.update()
            if getattr(self, "_ls_bar", None) is not None:
                self._ls_bar.hide()
                self._ls_bar.set_auto(0)
            if self._preview:
                if getattr(self, "_ls_pv_excluded", False):
                    _exclude_from_capture(self._preview, False)
                    self._ls_pv_excluded = False
                # 预览窗已无回调按钮（操作都在长截图工具栏），直接关窗回收
                self._preview.close()
                self._preview = None
            # 释放拼接缓冲：长图可达百 MB 级，别等覆盖层销毁才回收
            self._ls_reset_state()

    # ------------------------------------------------ 完成/导出
    def _compose(self) -> QPixmap:
        r = self._sel & QRect(0, 0, self.width(), self.height())
        img = QImage(int(r.width() * self._dpr), int(r.height() * self._dpr),
                     QImage.Format_ARGB32)
        img.setDevicePixelRatio(self._dpr)
        img.fill(Qt.transparent)
        p = QPainter(img)
        sp = self._base.copy(QRect(int(r.x() * self._dpr), int(r.y() * self._dpr),
                                   int(r.width() * self._dpr), int(r.height() * self._dpr)))
        p.drawPixmap(0, 0, sp)
        p.translate(-r.x(), -r.y())
        p.setClipRect(QRect(r.x(), r.y(), r.width(), r.height()))
        self._paint_annotations(p)
        p.end()
        radius = int(self._cfg.get("capture", {}).get("corner_radius", 0))
        if radius > 0 and r.width() > radius * 2 and r.height() > radius * 2:
            out = QImage(img.size(), QImage.Format_ARGB32)
            out.setDevicePixelRatio(self._dpr)
            out.fill(Qt.transparent)
            po = QPainter(out)
            po.setRenderHint(QPainter.Antialiasing)
            clip = QPainterPath()
            # out 已设 devicePixelRatio，QPainter 工作在逻辑坐标系，必须用逻辑宽高 r.width/height
            clip.addRoundedRect(0.0, 0.0, float(r.width()), float(r.height()),
                                float(radius), float(radius))
            po.setClipPath(clip)
            po.drawPixmap(0, 0, QPixmap.fromImage(img))
            po.end()
            img = out
        return QPixmap.fromImage(img)

    def _finish(self, action: str):
        try:
            self._finish_impl(action)
        except Exception:
            import traceback
            traceback.print_exc()

    def _finish_impl(self, action: str):
        self._commit_text()
        if self._sel.isNull() or self._sel.width() < 3 or self._sel.height() < 3:
            return
        pix = self._compose()
        glob = self._sel.translated(self._origin)
        # 显式点「保存」时弹出另存为对话框，避免与 autosave 重复保存两份
        if action != "save" and self._cfg.get("capture", {}).get("autosave"):
            d = os.path.join(os.path.expanduser("~"), "Pictures", "SnapPin")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, time.strftime("%Y-%m-%d_%H%M%S") + ".png")
            pix.save(path, "PNG")
            self.sig_saved.emit(path)
        if action == "copy":
            clipimg.copy_image(pix)          # 只写无损格式（无 jpeg/webp）
            self.sig_copied.emit()           # 主窗口显式落库剪贴板历史
            self.close()
        elif action == "pin":
            self.sig_pin.emit(pix, glob)
            self.close()
        elif action == "pin_translate":
            self.sig_pin_translate.emit(pix, glob)
            self.close()
        elif action == "save":
            d = os.path.join(os.path.expanduser("~"), "Pictures", "SnapPin")
            os.makedirs(d, exist_ok=True)
            default = os.path.join(d, time.strftime("%Y-%m-%d_%H%M%S") + ".png")
            path, _ = QFileDialog.getSaveFileName(
                self, "保存截图", default, "PNG 图片 (*.png);;JPEG 图片 (*.jpg)")
            if not path:
                return                       # 用户取消：留在当前截图界面
            if not os.path.splitext(path)[1]:
                path += ".png"
            fmt = "JPEG" if os.path.splitext(path)[1].lower() in (".jpg", ".jpeg") else "PNG"
            if not pix.save(path, fmt, 100 if fmt == "JPEG" else -1):
                QMessageBox.warning(self, "保存失败", f"无法写入：\n{path}")
                return
            self.sig_saved.emit(path)
            self.close()

    def closeEvent(self, ev):
        # 任何关闭路径都要收尾长截图与 GIF：停定时器、卸钩子、关预览窗——
        # 否则覆盖层(WA_DeleteOnClose)销毁后预览窗成孤儿，按钮回调全指向已删除对象
        self._teardown_gif_encoder()
        self._exit_gif()
        self._exit_longshot()
        # 工具栏有 parent（覆盖层），Qt 会随父对象一起销毁；这里只隐藏，
        # 再显式 deleteLater 会在父销毁时二次释放（自测退出码 0xC0000409）
        if getattr(self, "_ls_bar", None) is not None:
            self._ls_bar.hide()
        if self._toolbar is not None:
            self._toolbar.close()
        super().closeEvent(ev)

    # ------------------------------------------------ 取色 / 识字 / 扫码 / 实时翻译
    def _ensure_base_img(self) -> QImage:
        if self._base_img is None:
            self._base_img = self._base.toImage().convertToFormat(QImage.Format_RGB32)
        return self._base_img

    def _sample_color(self, pos: QPoint):
        img = self._ensure_base_img()
        px = max(0, min(img.width() - 1, int(round(pos.x() * self._dpr))))
        py = max(0, min(img.height() - 1, int(round(pos.y() * self._dpr))))
        c = img.pixelColor(px, py)
        return c, px, py

    def _copy_picked_color(self):
        pos = self._cursor_local or (QCursor.pos() - self._origin)
        c, _px, _py = self._sample_color(pos)
        txt = (f"rgb({c.red()}, {c.green()}, {c.blue()})"
               if self._color_fmt == "rgb"
               else f"#{c.red():02X}{c.green():02X}{c.blue():02X}")
        QApplication.clipboard().setText(txt)
        self._color_copied_t = time.monotonic()
        self._color_copied_txt = txt
        self.update()

    def _scan_qrcode(self):
        self._commit_text()
        if self._sel.isNull() or self._sel.width() < 4 or self._sel.height() < 4:
            return
        pix = self._compose()
        import ocr
        qrs = ocr.detect_qrcodes_pixmap(pix)
        if not qrs:
            self._tip.setText("未检测到二维码")
            self._tip.adjustSize()
            tx = max(8, min(self._sel.left(), self.width() - self._tip.width() - 8))
            ty = max(8, self._sel.top() - self._tip.height() - 8)
            self._tip.move(tx, ty)
            self._tip.show()
            self._tip.raise_()
            return
        txt = qrs[0]["text"]
        QApplication.clipboard().setText(txt)
        cfg = self._cfg
        # 先收起全屏置顶截图覆盖层与工具栏，避免遮挡结果卡片导致按钮无法点击
        if self._toolbar is not None:
            self._toolbar.hide()
        self._tip.hide()
        self.hide()
        self.close()
        _show_qr_result(txt, cfg)

    def _start_live_translate(self):
        self._commit_text()
        if self._sel.isNull() or self._sel.width() < 12 or self._sel.height() < 12:
            return
        px, py = self._local_to_phys(self._sel.topLeft())
        pw = max(1, int(round(self._sel.width() * self._dpr)))
        ph = max(1, int(round(self._sel.height() * self._dpr)))
        glob = self._sel.translated(self._origin)
        scr = self._screen
        # 先立刻隐藏覆盖层，确保实时翻译首帧抓到干净桌面而非暗化遮罩
        self.hide()
        ov = LiveTranslateOverlay(
            (px, py, pw, ph), glob, self._cfg,
            ocr_runner=self._ocr_runner, translator=None, target_screen=scr)
        ov.show()
        ov.raise_()
        self.close()

    def _paint_magnifier(self, p: QPainter):
        """11x11 像素级放大镜 + 实时 HEX/RGB 取色卡片（仅无选区且开启时绘制）。"""
        if not self._sel.isNull() or not self._cfg.get("capture", {}).get("show_magnifier", True):
            return
        pos = self._cursor_local
        if pos is None or not self.rect().contains(pos):
            return
        img = self._ensure_base_img()
        c, px, py = self._sample_color(pos)
        cells = 11
        cell_px = 10
        grid_w = cells * cell_px      # 110
        card_w = 148
        card_h = grid_w + 54
        mx = pos.x() + 20
        my = pos.y() + 20
        if mx + card_w > self.width() - 8:
            mx = pos.x() - card_w - 20
        if my + card_h > self.height() - 8:
            my = pos.y() - card_h - 20
        mx = max(6, mx)
        my = max(6, my)

        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        t = self._t
        bg = QColor(t["toolbar_bg"])
        bg.setAlpha(246)
        p.setPen(QPen(QColor(t["toolbar_border"]), 1))
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(mx, my, card_w, card_h), 10, 10)

        # 放大镜视口（居中于卡片顶部）
        gx = mx + (card_w - grid_w) // 2
        gy = my + 8
        half = cells // 2
        src_r = QRect(px - half, py - half, cells, cells)
        # 边界外填充暗灰，确保边缘像素也居中
        patch = QImage(cells, cells, QImage.Format_RGB32)
        patch.fill(QColor("#171A21"))
        pp = QPainter(patch)
        valid = src_r & img.rect()
        if not valid.isNull():
            pp.drawImage(valid.x() - src_r.x(), valid.y() - src_r.y(), img,
                         valid.x(), valid.y(), valid.width(), valid.height())
        pp.end()
        p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        p.drawImage(QRect(gx, gy, grid_w, grid_w), patch)

        # 细网格 + 中心高亮准星
        p.setPen(QPen(QColor(255, 255, 255, 45), 1))
        for i in range(1, cells):
            p.drawLine(gx + i * cell_px, gy, gx + i * cell_px, gy + grid_w)
            p.drawLine(gx, gy + i * cell_px, gx + grid_w, gy + i * cell_px)
        cx = gx + half * cell_px
        cy = gy + half * cell_px
        p.setPen(QPen(QColor(t["accent"]), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(cx, cy, cell_px, cell_px)
        p.setPen(QPen(QColor(t["border_strong"]), 1))
        p.drawRect(gx, gy, grid_w, grid_w)

        # 下半：色块 + 色值 + 坐标/提示
        y_info = gy + grid_w + 8
        p.setPen(QPen(QColor(t["border_strong"]), 1))
        p.setBrush(c)
        p.drawRoundedRect(QRectF(gx, y_info + 1, 13, 13), 3, 3)

        val_txt = (f"rgb({c.red()},{c.green()},{c.blue()})"
                   if self._color_fmt == "rgb"
                   else f"#{c.red():02X}{c.green():02X}{c.blue():02X}")
        f_mono = QFont("Cascadia Mono", 9)
        f_mono.setStyleHint(QFont.Monospace)
        p.setFont(f_mono)
        p.setPen(QColor(t["text"]))
        p.drawText(QRect(gx + 18, y_info - 1, grid_w - 18, 16),
                   Qt.AlignLeft | Qt.AlignVCenter, val_txt)

        f_sub = QFont("Microsoft YaHei UI", 8)
        p.setFont(f_sub)
        if time.monotonic() - self._color_copied_t < 1.2:
            p.setPen(QColor(t["accent"]))
            sub_txt = f"已复制 {self._color_copied_txt}"
        else:
            p.setPen(QColor(t["muted"]))
            sub_txt = f"({pos.x() + self._origin.x()},{pos.y() + self._origin.y()}) · C 复制"
        p.drawText(QRect(gx, y_info + 17, grid_w, 16),
                   Qt.AlignLeft | Qt.AlignVCenter, sub_txt)
        p.restore()

    # ------------------------------------------------ 绘制
    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(0, 0, self._dark)      # 预暗化底图：一次位块拷贝
        if getattr(self, "_longshot", False) or getattr(self, "_gif", False):
            # 边框画成紧贴洞口的实心色带（洞内被 mask 镂空，只有洞外可见）：
            # adjusted(-2)+宽4 → 恰好覆盖 [sel边缘, sel边缘+4]，滚动时始终可见
            # 长截图使用与钉图一致的蓝色 accent，GIF 录制保留红色作为录制提示
            color = self._t["accent"] if getattr(self, "_longshot", False) else "#EF4444"
            p.setPen(QPen(QColor(color), 4))
            p.setBrush(Qt.NoBrush)
            p.drawRect(self._sel.adjusted(-2, -2, 2, 2))
            return
        hole = self._sel if not self._sel.isNull() else (self._hover_win if self._tool is None else QRect())
        if not hole.isNull():
            # 洞内回贴未暗化原屏（源坐标取位图像素）
            src = QRect(int(hole.x() * self._dpr), int(hole.y() * self._dpr),
                        int(hole.width() * self._dpr), int(hole.height() * self._dpr))
            p.drawPixmap(hole, self._base, src)
        accent = self._t["accent"]
        if not self._sel.isNull():
            p.save()
            p.setClipRect(self._sel)
            self._paint_annotations(p)
            p.restore()
            bw = self._cfg.get("capture", {}).get("border_width", 3)
            p.setPen(QPen(QColor(accent), bw))
            p.setBrush(Qt.NoBrush)
            p.drawRect(self._sel)
            for pt in self._anchors().values():
                p.setPen(QPen(QColor(accent), 1.5))
                p.setBrush(QBrush(Qt.white))
                p.drawEllipse(QRect(pt.x() - 4, pt.y() - 4, 8, 8))   # 圆点手柄
        elif not self._hover_win.isNull():
            p.setPen(QPen(QColor(accent), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(self._hover_win)
        self._paint_magnifier(p)


if __name__ == "__main__":
    # 离屏自测：QT_QPA_PLATFORM=offscreen python capture.py
    # 覆盖懒加载链路：马赛克底图/工具栏按需创建、窗口枚举独立于 show()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import sys

    import config
    config.save = lambda _c: None                    # 自测严禁覆盖真实用户配置
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv)
    ov = CaptureOverlay(app.primaryScreen(), config.load())
    assert ov._toolbar is None and ov._mosaic_img is None, "重活应保持惰性"
    assert ov._win_cache == [], "枚举应延后到显示后"

    ov._after_show()                                  # 窗口枚举 + 悬停检测可独立执行
    assert isinstance(ov._win_cache, list)

    ov._sel = QRect(20, 20, 240, 120)
    ov.toolbar.action.emit("rect")                    # 惰性工具栏 + 工具切换
    assert ov._tool == "rect" and ov._toolbar is not None
    ov._place_toolbar()

    img = ov.mosaic_img                               # 惰性马赛克底图
    assert ov._mosaic_img is not None

    ov._anns = [{"tool": "mosaic", "pts": [QPoint(30, 30), QPoint(120, 80)],
                 "color": "#000000"}]
    out = QImage(ov.size(), QImage.Format_ARGB32)
    out.fill(Qt.black)
    ov.render(out)                                    # 触发 paintEvent（预暗化底图+洞内回贴）

    ov._cancel()
    print("capture 自测: 基础链路 OK，继续长截图守卫…")

    # ---- 长截图崩溃链：双击/工具栏动作不得关层；任何 close 都必须收尾预览窗
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent, QKeyEvent

    ov2 = CaptureOverlay(app.primaryScreen(), config.load())
    ov2._sel = QRect(40, 40, 300, 200)
    finished = []
    ov2._finish = lambda action: finished.append(action)
    ov2._longshot = True
    dbl = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(10, 10), QPointF(10, 10),
                      Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    ov2.mouseDoubleClickEvent(dbl)
    ov2._on_tool_action("copy")
    ov2._on_tool_action("rect")
    assert finished == [] and ov2._longshot is True, "长截图进行中双击/复制/切工具应被忽略"

    # ---- 双 Esc 才能退出长截图（防误触）：第一下提示，第二下退出
    ov2._ls_bar = LongshotToolbar(ov2)
    ov2._exit_longshot = lambda: exited.append(True)
    exited = []
    ov2.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert exited == [] and ov2._longshot is True, "第一下 Esc 只提示不退出"
    assert ov2._ls_bar.size_lab.text() == "再按一次 Esc 退出长截图", \
        f"第一下 Esc 应提示: {ov2._ls_bar.size_lab.text()}"
    ov2.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert exited == [True], "2 秒内第二下 Esc 应退出长截图"
    del ov2._exit_longshot                    # 摘掉 stub，还原真实收尾方法

    # ---- 交互：选区外单击扩展（支持拖拽微调、防手抖重框、选区外连点不误关）、
    #      选区内单击不扩展、激活标注工具锁定选区、右键清选区/退出
    ov11 = CaptureOverlay(app.primaryScreen(), config.load())
    ov11._sel = QRect(100, 100, 200, 150)            # x:100..299, y:100..249
    # 点正下方：只更新 bottom，其余三边不动
    ov11.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(180, 320),
                                     QPointF(180, 320), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    assert ov11._sel == QRect(QPoint(100, 100), QPoint(299, 320)), \
        f"点正下方应只把底边更新到 320: {ov11._sel}"
    # 手抖滑动 12px：应平滑继续微调下边，绝不销毁原选区重画
    ov11.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(186, 332),
                                    QPointF(186, 332), Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    ov11.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(186, 332),
                                       QPointF(186, 332), Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert ov11._sel.left() == 100 and ov11._sel.right() == 299 \
        and ov11._sel.top() == 100 and ov11._sel.bottom() == 332, \
        f"选区外按住微移应顺滑扩边不毁原选区: {ov11._sel}"
    # 选区外斜角（左下）点击扩展
    ov11._extend_to(QPoint(60, 360))
    assert ov11._sel.left() == 60 and ov11._sel.bottom() == 360 \
        and ov11._sel.top() == 100 and ov11._sel.right() == 299, \
        f"点击左下应只延伸左/下边框: {ov11._sel}"
    # 选区内单击：不处理（不扩展、不移动）
    before_in = QRect(ov11._sel)
    ov11.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(150, 180),
                                     QPointF(150, 180), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    ov11.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(150, 180),
                                       QPointF(150, 180), Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert ov11._sel == before_in and ov11._move_mode is None, \
        f"选区内单击不应改选区且松开须清 move_mode: {ov11._sel} {ov11._move_mode}"
    # 选区外双击：绝不误触发复制关闭，而是继续扩展
    fin11 = []
    ov11._finish = lambda action: fin11.append(action)
    dbl_out = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(400, 40),
                          QPointF(400, 40), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    ov11.mouseDoubleClickEvent(dbl_out)
    assert fin11 == [] and ov11._sel.top() == 40 and ov11._sel.right() == 400, \
        f"选区外双击不得关闭截图，应继续扩展右上: fin={fin11} sel={ov11._sel}"
    # 已激活标注工具时，点击选区外锁定选区不扩展
    ov11._tool = "rect"
    before_tool = QRect(ov11._sel)
    ov11.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(500, 500),
                                     QPointF(500, 500), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    ov11.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(500, 500),
                                       QPointF(500, 500), Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    assert ov11._sel == before_tool, f"选中标注工具时点选区外不应改选区: {ov11._sel}"
    # 选区内双击（即使选中了绘图工具）复制关闭
    dbl11 = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(150, 150),
                        QPointF(150, 150), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    ov11.mouseDoubleClickEvent(dbl11)
    assert fin11 == ["copy"], f"选区内双击应复制并关闭: {fin11}"
    # 右键：有选区清空重框，无选区退出
    can11 = []
    ov11._cancel = lambda: can11.append(1)
    ov11.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(150, 150),
                                     QPointF(150, 150), Qt.RightButton, Qt.RightButton, Qt.NoModifier))
    assert ov11._sel.isNull() and can11 == [], "有选区时右键应清空选区不退出"
    ov11.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(150, 150),
                                     QPointF(150, 150), Qt.RightButton, Qt.RightButton, Qt.NoModifier))
    assert can11 == [1], "无选区时右键应退出截图"
    ov11.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert can11 == [1, 1], "Esc 必须取消截图"
    # 高 DPI 圆角裁剪：右下角同样透明圆角
    ov11._dpr = 2.0
    base2 = QPixmap(400, 300)
    base2.fill(QColor("#224466"))
    base2.setDevicePixelRatio(2.0)
    ov11._base = base2
    ov11._sel = QRect(10, 10, 100, 80)
    ov11._cfg.setdefault("capture", {})["corner_radius"] = 12
    comp2 = ov11._compose().toImage()
    assert comp2.pixelColor(0, 0).alpha() == 0, "高 DPI 左上角应为圆角透明"
    assert comp2.pixelColor(comp2.width() - 1, comp2.height() - 1).alpha() == 0, \
        "高 DPI 右下角也必须为圆角透明（此前误用物理宽高导致右下圆角丢失）"
    ov11.close()

    ov2._enter_longshot()                             # 进入长截图（含预览窗+定时器）
    assert ov2._preview is not None
    # 长截图背景解锁：只留边框+工具栏，其余全部镂空（选区外实时桌面）
    assert not ov2.mask().contains(ov2._sel.center()), "选区内必须镂空（实时滚动）"
    assert not ov2.mask().contains(QPoint(2, 2)), "选区外背景必须镂空（背景解锁）"
    assert ov2.mask().contains(ov2._sel.topLeft() - QPoint(1, 1)), "选区边框必须保留"
    assert ov2.mask().contains(ov2._ls_bar.geometry().center()), \
        "长截图工具栏必须保留（普通工具栏在长截图模式下隐藏）"
    saved = []
    ov2._save_longshot = lambda: saved.append(1)
    ov2._on_tool_action("save")
    assert saved == [1], "长截图模式保存按钮必须触发另存为"
    pinned = []
    ov2.sig_pin.connect(lambda pix, r: pinned.append((pix.width(), r.width())))
    ov2._ls_stitched = np.zeros((10, 20, 3), np.uint8)
    ov2._on_tool_action("pin")
    assert pinned == [(20, ov2._sel.width())] and ov2._longshot is False, \
        "长截图模式贴图必须把长图钉出并退出长截图"
    ov2.close()                                       # 任意关闭路径 → 必须收尾
    assert ov2._longshot is False and ov2._preview is None, "close 必须关掉孤儿预览窗"
    assert not ov2._ls_timer.isActive(), "长截图定时器必须停止"

    # ---- 长截图必须是彩色：拼接数据 RGB888 进预览与导出（此前只留绿通道=黑白）
    ov3 = CaptureOverlay(app.primaryScreen(), config.load())
    ov3._sel = QRect(40, 40, 300, 200)
    col = np.zeros((20, 40, 3), np.uint8)
    col[:, :, 0] = 220                                # 红色内容
    col[:, :, 2] = 60
    ov3._ls_stitched = col
    ov3._ls_len = col.shape[0]
    ov3._make_preview()                               # 预览窗（不影响拼接数据）
    ov3._update_preview(force=True)
    pm3 = ov3._preview.lab.pixmap()
    assert pm3 is not None and not pm3.isNull(), "预览应有整图缩略"
    img = pm3.toImage()
    pc = img.pixelColor(max(1, img.width() // 2), max(1, img.height() // 2))
    assert pc.red() > 150 and pc.blue() < 120, \
        f"长截图应保留颜色，实际 RGB=({pc.red()},{pc.green()},{pc.blue()})"
    ov3._longshot = True                              # 生产路径下导出必处于长截图态
    ov3._finish_longshot()                            # 导出彩色 → 剪贴板（离屏为存根）
    assert ov3._preview is None and ov3._longshot is False

    # ---- 匹配引擎（PixPin QLongScreenShot 复刻）：位移还原/拒答/横向
    import longshot_pixpin as _ppl
    rng2 = np.random.default_rng(3)

    def _ls_page(h, w=300):
        p = np.full((h, w, 3), 250, np.uint8)
        y = 0
        while y < h:
            bh = int(rng2.integers(12, 26))
            if y + bh > h:
                break
            p[y:y + bh] = rng2.integers(20, 230, (bh, w, 1)).astype(np.uint8)
            y += bh + 10
        return p

    pg = _ls_page(3000)
    Hp = 200
    for off in (9, 60, 137):                  # 慢滚 → 大幅滚动
        e = _ppl.PixPinLongShot(0)
        e.update_reference(pg[500:500 + Hp])
        st, s, conf = e.find_offset(pg[500 + off:500 + off + Hp])
        assert st == _ppl.ERR_OK and abs(s - off) <= 1, \
            f"Δ={off} 应还原, 实际 status={st} offset={s}"
    blank = np.full((Hp, 300, 3), 240, np.uint8)
    e = _ppl.PixPinLongShot(0)
    e.update_reference(blank)
    st, s, _c = e.find_offset(blank)
    assert st in (_ppl.ERR_NO_MATCH, _ppl.ERR_BOTTOM) and s == 0, \
        f"均匀画面不得产生位移, 实际 status={st} offset={s}"
    # 横向：内部 rotate 90° 顺时针后复用纵向逻辑，位移沿 x
    wpage = np.ascontiguousarray(np.rot90(pg, k=1))
    e = _ppl.PixPinLongShot(1)
    e.update_reference(np.ascontiguousarray(wpage[:, 400:400 + Hp]))
    st, s, conf = e.find_offset(np.ascontiguousarray(wpage[:, 520:520 + Hp]))
    assert st == _ppl.ERR_OK and abs(s - 120) <= 1, \
        f"横向 Δ=120 应还原, 实际 status={st} offset={s} conf={conf:.3f}"

    # ---- 生产路径接入：_ls_begin/_ls_step 走 PixPin 引擎（打桩抓帧）
    ov4 = CaptureOverlay(app.primaryScreen(), config.load())
    ov4._sel = QRect(40, 40, 300, 200)
    H4 = 200
    doc4 = rng2.integers(0, 255, (H4 + 3000, 300), dtype=np.uint8)
    holder4 = {"pos": 0}

    def grab4():
        p = holder4["pos"]
        return np.ascontiguousarray(
            np.repeat(doc4[p:p + H4][:, :, None], 3, axis=2))

    ov4._grab_frame_rgb = grab4
    ov4._enter_longshot()
    ov4._ls_begin()
    assert ov4._pp is not None and ov4._ls_len == H4, "首帧应登记参考并起引擎"
    n0 = ov4._ls_len

    holder4["pos"] = 60                      # 下滚 60
    ov4._ls_step()
    assert ov4._ls_len == n0 + 60, f"下滚 60 应追加 60 行, 实际 +{ov4._ls_len - n0}"
    got = ov4._ls_stitched.astype(np.int16)[:, :, 1]
    assert (np.abs(got - doc4[:ov4._ls_len].astype(np.int16)).mean(axis=1) <= 2).all(), \
        "拼接区必须逐行等于源文档"

    holder4["pos"] = 140                     # 再下滚 80
    ov4._ls_step()
    assert ov4._ls_len == n0 + 140, f"再滚 80 应累计 +140, 实际 +{ov4._ls_len - n0}"

    ov4._ls_step()                           # 静止：不得继续追加
    assert ov4._ls_len == n0 + 140, "静止帧不得追加内容"

    holder4["pos"] = 90                      # 上滚回已捕获区：不重复
    ov4._ls_step()
    assert ov4._ls_len == n0 + 140, "上滚回已捕获区不得改变长图"
    assert ov4._ls_view == 90, f"视口应回到长图行 90, 实际 {ov4._ls_view}"
    got = ov4._ls_stitched.astype(np.int16)[:, :, 1]
    assert (np.abs(got - doc4[:ov4._ls_len].astype(np.int16)).mean(axis=1) <= 2).all(), \
        "来回滚动后长图仍须逐行等于源文档"

    # 预览节流防抖动：无新增行不重渲染
    ov4._update_preview(force=True)
    called = []
    ov4._preview.set_pix = lambda pix, note="", vp=None: called.append(1)
    ov4._update_preview()
    assert len(called) == 0, "无新增行不应重渲染预览"
    assert ov4._ls_bar.sig_auto is not None, "长截图工具栏应挂接自动滚动"
    ov4._auto_scroll_step = lambda: None
    ov4._toggle_auto_scroll(1)
    assert ov4._ls_auto and ov4._ls_auto_timer.isActive(), "自动滚动应启动"
    assert ov4._ls_auto_dir == 1 and ov4._ls_bar.btn_down.property("running"), \
        "向下自动滚运行中按钮应进入运行态"
    ov4._toggle_auto_scroll(-1)                    # 反向：换向继续
    assert ov4._ls_auto and ov4._ls_auto_dir == -1 and \
        ov4._ls_bar.btn_up.property("running")
    ov4._toggle_auto_scroll(-1)                    # 再点同方向：停止
    assert not ov4._ls_auto and not ov4._ls_auto_timer.isActive(), \
        "自动滚动应停止"

    # ---- 自动滚动：指针只在开启时移动一次（到选区中心），之后全程不动
    calls = []

    class _FakeU32:
        pos = (10, 10)

        def GetCursorPos(self, ref):
            ref._obj.x, ref._obj.y = self.pos
            return 1

        def SetCursorPos(self, x, y):
            calls.append(("set", x, y))
            self.pos = (x, y)
            return 1

        def mouse_event(self, msg, dx, dy, data, extra):
            calls.append(("wheel", msg, data))

    fake = _FakeU32()
    real_u32 = user32
    del ov4._auto_scroll_step            # 解除上面为验证计时器打的桩
    globals()["user32"] = fake
    try:
        ov4._dpr = 1.0
        ov4._ls_dir = "v"
        ov4._ls_auto_dir = 1
        ov4._ls_auto_armed = False
        fake.pos = (10, 10)                        # 指针在选区外
        assert ov4._auto_scroll_step() is True
        assert calls == [("set", 189, 139),
                         ("wheel", 0x0800, (-66) & 0xFFFFFFFF)], \
            f"首次应把指针放进选区中心再注入滚轮: {calls}"
        assert ov4._ls_auto_armed and fake.pos == (189, 139), \
            f"指针应停在选区中心，实际 {fake.pos}"
        calls.clear()
        assert ov4._auto_scroll_step() is True     # 指针已在中心：就地滚
        assert calls == [("wheel", 0x0800, (-66) & 0xFFFFFFFF)], \
            f"之后每一步都不许再动指针: {calls}"
        calls.clear()
        fake.pos = (10, 10)                        # 用户自己把指针移走
        assert ov4._auto_scroll_step() is False
        assert calls == [] and fake.pos == (10, 10), \
            f"指针被用户移走后不得拽回来: {calls} cursor={fake.pos}"
        calls.clear()
        fake.pos = (189, 139)
        ov4._ls_dir = "h"                          # 横向：WM_MOUSEHWHEEL，右正左负
        assert ov4._auto_scroll_step() is True
        assert calls == [("wheel", 0x1000, 100)], f"向右应发正步长横向滚轮: {calls}"
        ov4._ls_dir = "v"
        ov4._ls_auto_armed = False
    finally:
        globals()["user32"] = real_u32

    # ---- 长截图期间选区冻结：鼠标拖动/松开都不得改变框选（变了拼接就乱）
    frozen = QRect(ov4._sel)
    ov4._move_mode = "move"                        # 进模式前遗留的拖拽态
    ov4.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(260, 200),
                                   QPointF(260, 200), Qt.NoButton, Qt.LeftButton,
                                   Qt.NoModifier))
    ov4.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(260, 200),
                                      QPointF(260, 200), Qt.LeftButton,
                                      Qt.LeftButton, Qt.NoModifier))
    assert ov4._sel == frozen, f"长截图期间选区必须冻结: {ov4._sel}"
    ov4._move_mode = None
    ov4._sel = frozen.adjusted(0, 0, 30, 0)        # 假设有别的路径改了框
    ov4._ls_step()
    assert ov4._sel == frozen, f"抓帧前必须把选区还原成冻结值: {ov4._sel}"

    assert ov4._ls_bar.eventFilter(ov4._ls_bar, QEvent(QEvent.ToolTip))
    # ---- 工具栏：全图标（无文字）+ 钉图按钮；预览窗加宽 + 穿透接口
    assert not ov4._ls_bar.btn_ok.text(), "完成按钮不应用文字"
    assert not ov4._ls_bar.btn_save.text(), "保存按钮不应用文字"
    assert not ov4._ls_bar.btn_copy.text(), "复制按钮不应用文字"
    assert ov4._ls_bar.btn_pin.toolTip() == "钉到桌面", "应有钉图按钮"
    pv4 = ov4._preview
    assert pv4 is not None and pv4.V_W >= 190, \
        f"竖向预览窗应加宽（>=190），实际 {getattr(pv4, 'V_W', 0)}"
    pv4._set_click_through(True)                   # offscreen 无真实 HWND：只验不抛
    pv4._set_click_through(False)
    ov4._exit_longshot()
    assert ov4._ls_stitched is None and not ov4._ls_timer.isActive(), \
        "退出应释放长图并停止定时器"

    # ---- 旧「预分配缓冲 / 上限截断 / 多拍链式对齐 / 上滚前插」测试随实现移除：
    #      拼接与容量语义已由 longshot_pixpin 承担（见上方引擎测试）。

    # ---- GIF 录制：选区固定 / 背景解锁 / 帧采集 / 取消 / 编码
    ov8 = CaptureOverlay(app.primaryScreen(), config.load())
    ov8._sel = QRect(40, 40, 120, 90)
    ov8._enter_gif()
    assert ov8._gif and ov8._gif_bar is not None, "进入 GIF 录制应创建状态条"
    assert not ov8.mask().contains(ov8._sel.center()), "GIF 录制选区必须镂空"
    assert not ov8.mask().contains(QPoint(2, 2)), "GIF 录制背景必须解锁"
    assert ov8._gif_cursor is not None, "录制应缓存鼠标指针"
    assert ov8._gif_cursor.width() == 21, "鼠标指针应缩小到 21px 宽"
    cframe = np.zeros((60, 80, 3), np.uint8)
    ov8._gif_clicks = [(30, 30, time.monotonic())]
    ov8._draw_gif_overlay(cframe, 10, 10, time.monotonic())
    assert cframe.any(), "鼠标指针/点击水波纹应绘制到帧上"
    ov8._gif_clicks = []
    ov8._grab_region = lambda: (np.full((90, 120, 3), 180, np.uint8),
                                np.zeros((90, 120), np.int16))
    ov8._gif_begin()
    assert len(ov8._gif_frames) == 1, "开始录制应立即抓首帧"
    ov8._gif_tick()
    assert len(ov8._gif_frames) == 2, "定时抓帧应追加"
    ov8._stop_gif(save=False)
    assert not ov8._gif and ov8._gif_bar is None and not ov8._gif_frames, \
        "取消录制应释放状态条与帧"
    # 停止并保存：先生成临时 GIF，再钉出预览窗（点击播放 / 保存 / 复制）
    ov8._gif = True
    ov8._gif_frames = [np.full((90, 120, 3), 100, np.uint8),
                       np.full((90, 120, 3), 200, np.uint8)]
    ov8._stop_gif(save=True)
    assert not ov8._gif and ov8._gif_result is not None, "停止保存应生成预览窗"
    res = ov8._gif_result
    assert res in _GIF_RESULTS, "预览窗必须被持有，否则会被 GC 关闭"
    assert res.overlay.isVisible(), "默认应显示播放遮罩"
    res._play()
    assert not res.overlay.isVisible(), "点击播放后遮罩应消失"
    if res._frames:
        res._timer.stop()
    else:
        res.movie.setPaused(True)
    res.overlay.show()
    res.close()
    assert res not in _GIF_RESULTS
    import tempfile
    gif_path = os.path.join(tempfile.gettempdir(), "snappin_gif_selftest.gif")
    ov8._encode_gif([np.full((30, 40, 3), i * 60, np.uint8) for i in range(3)], gif_path)
    from PIL import Image
    with Image.open(gif_path) as im:
        assert im.n_frames == 3, "GIF 应包含 3 帧"
        assert im.size == (40, 30)
    os.remove(gif_path)

    # ---- 横向长截图：rotate 90° 顺时针复用纵向（PixPin 同款），出口转回
    ov9 = CaptureOverlay(app.primaryScreen(), config.load())
    ov9._sel = QRect(40, 40, 200, 300)
    doc9 = np.full((300, 2000), 245, np.uint8)
    # 真实页面每行内容不同 → 行投影才有区分度。整列同纹（=每列所有行相同）
    # 会让管线行大量并列，argmin 抖动——这不是 PixPin 算法的问题，是数据假。
    for _ in range(700):
        x0 = int(rng2.integers(5, 1970))
        y0 = int(rng2.integers(0, 292))
        w = int(rng2.integers(10, 46))
        h = int(rng2.integers(4, 14))
        doc9[y0:y0 + h, x0:x0 + w] = rng2.integers(
            30, 220, (min(h, 300 - y0), min(w, 2000 - x0)))
    holder9 = {"p": 0}

    def grab9():
        p = holder9["p"]
        return np.ascontiguousarray(
            np.repeat(doc9[:, p:p + 200][:, :, None], 3, axis=2))

    ov9._grab_frame_rgb = grab9
    ov9._enter_longshot()
    ov9._set_ls_dir("h")
    ov9._ls_begin()
    assert ov9._ls_dir == "h" and ov9._ls_len == 200, \
        f"切横向应以当前画面重新起拼: dir={ov9._ls_dir} len={ov9._ls_len}"
    assert ov9._ls_prev.shape == (200, 300, 3), \
        f"横向管线帧应为 (选区宽, 选区高, 3)，实际 {ov9._ls_prev.shape}"

    holder9["p"] = 40                                 # 右滚 40
    ov9._ls_step()
    assert ov9._ls_len == 240, f"右滚 40 后长图应 240, 实际 {ov9._ls_len}"
    holder9["p"] = 120                                # 再滚 80
    ov9._ls_step()
    assert ov9._ls_len == 320, f"右滚 120 后长图应 320, 实际 {ov9._ls_len}"
    pix9 = ov9._longshot_pixmap()
    assert (pix9.width(), pix9.height()) == (320, 300), \
        f"导出应为 宽320x高300, 实际 {pix9.width()}x{pix9.height()}"
    got9 = ov9._ls_stitched[:, :, 1].astype(np.int16)      # (320, 300) 管线态
    # rot90(k=-1) 顺时针：管线[i][j] = 原图[h-1-j][i]
    want9 = doc9[::-1, :320].astype(np.int16)              # (300, 320)
    assert (np.abs(got9.T - want9) <= 3).mean() > 0.98, \
        "横向拼接内容应逐列等于源文档"
    # 预览窗不再显示长宽（用户要求），状态行只可能在有拒帧时出现文字
    assert "×" not in ov9._preview.status.text(), \
        f"预览状态行不应再显示长宽: {ov9._preview.status.text()}"
    ov9._exit_longshot()

    # ---- 大位移跳滚：搜索窗口内找不到就丢帧、绝不硬拼；滚回窗口内自动恢复
    ov9b = CaptureOverlay(app.primaryScreen(), config.load())
    ov9b._sel = QRect(40, 40, 200, 300)
    ov9b._grab_frame_rgb = grab9
    ov9b._enter_longshot()
    ov9b._set_ls_dir("h")                             # 与 grab9 的横向帧对齐
    ov9b._ls_begin()                                  # holder9["p"] 仍是 120
    holder9["p"] = 160                                # 续滚 40
    ov9b._ls_step()
    base = ov9b._ls_len
    assert base == 240, f"续滚 40 应 240, 实际 {base}"
    holder9["p"] = 1700                               # 一步跳出搜索窗口
    ov9b._ls_step()
    assert ov9b._ls_len == base, \
        f"跳滚帧不得硬拼（长图长度应不变）: {ov9b._ls_len}"
    holder9["p"] = 200                                # 滚回窗口内
    ov9b._ls_step()
    # 跳滚后的第一拍：PixPin 的窗口搜索只保证「不乱拼」，并不保证跳滚后
    # 立刻精确恢复（窗口外内容它根本看不到）。这里只要求长图不回退、
    # 不产生空洞——精确恢复由后续连续小步滚动逐帧追上（ov9 已覆盖）。
    assert ov9b._ls_len >= base, \
        f"长图不得回退: {ov9b._ls_len} < {base}"
    st9b = ov9b._ls_stitched[:, :, 1].astype(np.int16)
    # ov9b 首帧取的是 doc9 第 120 列起（复用 holder9），已捕获区对应 [120, 120+base)
    assert (np.abs(st9b[:base] - doc9[::-1, 120:120 + base].T) <= 3).mean() > 0.98, \
        "跳滚不得破坏已捕获区内容"
    ov9b._exit_longshot()

    # ---- 预览窗贴合：竖向预览随内容延伸、宽度与缩放比冻结
    ov10 = CaptureOverlay(app.primaryScreen(), config.load())
    ov10._sel = QRect(40, 40, 300, 200)
    H10 = 200
    doc10 = np.full((H10 + 900, 300), 245, np.uint8)
    doc10[60:, :] = rng2.integers(0, 255, (H10 + 840, 300), dtype=np.uint8)
    holder10 = {"p": 0}

    def grab10():
        p = holder10["p"]
        return np.ascontiguousarray(
            np.repeat(doc10[p:p + H10][:, :, None], 3, axis=2))

    ov10._grab_frame_rgb = grab10
    ov10._enter_longshot()
    ov10._ls_begin()
    holder10["p"] = 40
    ov10._ls_step()
    assert ov10._ls_len == H10 + 40, f"滚 40 应 {H10 + 40}, 实际 {ov10._ls_len}"
    pv10 = ov10._preview
    assert not pv10.lab.pixmap().isNull(), "预览应有整图缩略"
    centered = pv10.y() <= ov10._sel.center().y() <= pv10.y() + pv10.height()
    right_side = pv10.x() >= ov10._sel.right() or \
        pv10.x() + pv10.width() <= ov10._sel.left()
    assert centered and right_side, \
        f"竖向预览应在选区右侧垂直居中: y={pv10.y()} x={pv10.x()} sel={ov10._sel}"
    size0 = (pv10.width(), pv10.height())
    scale0 = pv10._scale
    holder10["p"] = 200
    ov10._ls_step()
    ov10._update_preview(force=True)
    assert pv10.width() == size0[0], "竖向预览宽度固定（只延伸高度）"
    assert pv10._scale == scale0, "预览缩放比不得随内容变化"
    # 副屏全局坐标回归：_origin=(1920,0) 时预览窗必须位于副屏范围内，绝不飞去主屏
    ov10._origin = QPoint(1920, 0)
    ov10._place_preview(False)
    assert pv10.x() >= 1920, f"副屏预览窗应加 _origin 偏移，实际 x={pv10.x()}"
    # 远程屏幕下即使全屏选区重叠，也绝不对预览窗开启 WDA_EXCLUDEFROMCAPTURE
    ov10._origin = QPoint(0, 0)
    ov10._ls_remote = True
    ov10._sel = QRect(0, 0, ov10.width(), ov10.height())
    ov10._place_preview(False)
    assert ov10._ls_pv_excluded is False, "远程屏幕不得启用 WDA_EXCLUDEFROMCAPTURE"
    # ---- 新特性回归：首尾裁切 + Space 手动补帧 + 11x11 放大镜 + 高斯模糊 + 深色工具栏
    ov10._sel = QRect(40, 40, 300, 200)
    h_pre = ov10._ls_len
    ov10._ls_manual_append()
    assert ov10._ls_len > h_pre, f"手动补帧应增加画布高度: {ov10._ls_len} <= {h_pre}"
    ov10._preview.set_trim_ratios(0.1, 0.1)
    pm_trim = ov10._longshot_pixmap()
    assert pm_trim.height() < ov10._ls_len, "首尾裁切后导出高度必须缩短"
    ov10._preview.reset_trim()
    ov10._exit_longshot()

    cfg_dark = config.load()
    cfg_dark.setdefault("system", {})["theme"] = "dark"
    ov12 = CaptureOverlay(app.primaryScreen(), cfg_dark)
    ov12._cursor_local = QPoint(80, 80)
    out12 = QImage(ov12.size(), QImage.Format_ARGB32)
    out12.fill(Qt.black)
    ov12.render(out12)                             # 无选区：放大镜 + 取色卡片绘制
    ov12._sel = QRect(30, 30, 220, 140)
    ov12.toolbar.action.emit("mosaic")
    ov12.toolbar.action.emit("mosaic_mode:blur")
    assert ov12._mosaic_mode == "blur" and ov12.blur_img is not None
    ov12._anns = [{"tool": "mosaic", "mode": "blur",
                   "pts": [QPoint(40, 40), QPoint(140, 90)], "color": "#000000"}]
    ov12.render(out12)
    ov12.close()

    # ---- 屏幕区域实时翻译端到端回归（含语言切换不影响全局配置、OCR忙态不锁死、移除一键OCR按钮）
    assert "ocr" not in ov12.toolbar._tool_buttons, "一键提取文字按钮应已移除"

    class _StubOcr(QObject):
        done = Signal(list)
        failed = Signal(str)

        def __init__(self):
            super().__init__()
            self.calls = 0
            self.is_busy = False

        def busy(self):
            return self.is_busy

        def run(self, pixmap):
            self.calls += 1
            self.done.emit([{"box": [[10, 10], [160, 10], [160, 32], [10, 32]],
                             "text": "Hello SnapPin"}])

    class _StubTr(QObject):
        done = Signal(list, int)
        failed = Signal(str, int)

        def __init__(self):
            super().__init__()
            self.calls = []

        def busy(self):
            return False

        def translate(self, texts, target="zh-CN", source="auto", tag=0):
            self.calls.append((list(texts), target, tag))
            self.done.emit([f"[{target}] 你好 SnapPin"], tag)

    stub_ocr = _StubOcr()
    stub_tr = _StubTr()
    cfg_live = config.load()
    orig_global_tgt = cfg_live["translate"]["target"]
    live_ov = LiveTranslateOverlay((0, 0, 160, 60), QRect(10, 10, 160, 60),
                                   cfg_live, ocr_runner=stub_ocr, translator=stub_tr)
    # 模拟首帧 OCR 忙态：不得锁死 _need_ocr
    stub_ocr.is_busy = True
    live_ov._run_ocr_frame(np.full((60, 160, 3), 255, dtype=np.uint8))
    assert live_ov._need_ocr is True and stub_ocr.calls == 0
    stub_ocr.is_busy = False
    live_ov._run_ocr_frame(np.full((60, 160, 3), 255, dtype=np.uint8))
    assert stub_ocr.calls == 1 and len(stub_tr.calls) == 1
    assert "你好 SnapPin" in live_ov._out.toPlainText()
    # 切换实时翻译临时语种 → 不影响全局配置
    live_ov._lang_cb.setCurrentIndex(3)   # ja
    assert live_ov._target_lang == "ja" and cfg_live["translate"]["target"] == orig_global_tgt
    assert len(stub_tr.calls) == 2 and stub_tr.calls[-1][1] == "ja"
    live_ov.close()

    for _w in (ov, ov2, ov3, ov4, ov8, ov9, ov9b, ov10, ov11, ov12):
        _w.close()
    print("capture 自测通过: 惰性马赛克/高斯模糊/放大镜取色/工具栏双主题/选区扩展/高DPI圆角/"
          "远程屏与副屏长截图/PixPin引擎/流畅自动滚动与缓存mask/GIF异步无卡死/区域实时翻译 全部 OK")
    # 退出前按先控件后剪贴板/GC 顺序释放，防止 Python globals 析构顺序触发 0xC0000409
    app.processEvents()
    del ov, ov2, ov3, ov4, ov8, ov9, ov9b, ov10, ov11, ov12, pv4, pv10, res
    del live_ov, stub_ocr, stub_tr
    del base2, comp2, out, out12, img, pm3, pix9, pm_trim
    app.processEvents()
    import gc
    gc.collect()
    QApplication.clipboard().clear()
    app.processEvents()
    del app
