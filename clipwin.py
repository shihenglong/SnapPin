"""现代浮层剪贴板历史与密码快贴面板 — Light/Dark 双主题重构版。

布局：
- 顶部：一体化搜索框 + 锁定 / 设置 / 关闭三个极简线性图标按钮（双击顶栏空白亦可锁定）；
- 二级筛选条：分段胶囊 [全部 | 图片 | 常用 | 密码] + 右侧静音条数；
- 列表项：移除文本条目的大号绿色 T 图标，改用「序号/图钉 + 清晰 2 行排版」，
  图片条目带圆角 40×40 缩略图与悬停 160px 大预览，密码条目提供双点击胶囊 [账号] [密码]；
- 底栏：极简快捷键提示（1-9 快贴 · Enter 粘贴 · Del 删除 · Esc 关闭）+ ··· 菜单。
"""
import ctypes
import os
import time
import traceback
from ctypes import wintypes

from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QMimeData, QPoint,
                            QRectF, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QCursor, QFontMetrics, QImage, QImageReader,
                           QPainter, QPainterPath, QPen, QPixmap, QTextLayout,
                           QTextOption)
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QPushButton, QToolButton,
                               QVBoxLayout, QWidget)

import clipimg
import config
import theme
from clip import ClipItem, ClipStore
from icons import icon as svg_icon

_ELIDE_W = 236
_PREVIEW_DELAY_MS = 500          # 悬停图片/文本条目延迟 0.5s 弹出预览浮窗

# ------------------------------------------------ SendInput 模拟 Ctrl+V
_VK_CTRL, _VK_V, _KEYEVENTF_KEYUP = 0x11, 0x56, 0x0002


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = (("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)))


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = (("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)))


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = (("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT))
    _anonymous_ = ("u",)
    _fields_ = (("type", wintypes.DWORD), ("u", _U))


def _send_ctrl_v():
    """SendInput 模拟 Ctrl+V（按下/抬起严格配对）。"""
    try:
        seq = ((_VK_CTRL, 0), (_VK_V, 0), (_VK_V, _KEYEVENTF_KEYUP), (_VK_CTRL, _KEYEVENTF_KEYUP))
        arr = (_INPUT * len(seq))()
        for i, (vk, fl) in enumerate(seq):
            arr[i].type = 1
            arr[i].ki = _KEYBDINPUT(vk, 0, fl, 0, None)
        ctypes.windll.user32.SendInput(len(seq), arr, ctypes.sizeof(_INPUT))
    except Exception:
        pass


def _focus_target(hwnd: int) -> bool:
    """把目标窗口切到前台，并核实前台真的变成了它。"""
    if not hwnd:
        return False
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        if not u32.IsWindow(hwnd) or u32.IsIconic(hwnd):
            return False
        if u32.GetForegroundWindow() == hwnd:
            return True
        this_tid = k32.GetCurrentThreadId()
        tids = []
        for w in (u32.GetForegroundWindow(), hwnd):
            tid = u32.GetWindowThreadProcessId(w, None)
            if tid and tid != this_tid and tid not in tids:
                tids.append(tid)
        attached = [tid for tid in tids if u32.AttachThreadInput(this_tid, tid, True)]
        try:
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
        finally:
            for tid in attached:
                u32.AttachThreadInput(this_tid, tid, False)
        return u32.GetForegroundWindow() == hwnd
    except Exception:
        return False


def _clear_clip_if_match(text: str, suppress=None):
    """模块级自动清空密码回调：不绑定窗口实例，换库/关窗后 30 秒触发也不会崩。"""
    try:
        cb = QApplication.clipboard()
        if cb and cb.text() == text:
            if suppress is not None:
                try:
                    suppress(1)
                except Exception:
                    pass
            cb.setText("")
    except Exception:
        pass


def _sanitize(s: str) -> str:
    s = (s or "").replace("\x00", "")
    out = []
    for ch in s:
        if ch in "\r\n\t":
            out.append(" ")
        elif ch.isprintable():
            out.append(ch)
    return "".join(out).strip()


def _trunc(s: str, n: int) -> str:
    s = _sanitize(s)
    return s[:n] + ("…" if len(s) > n else "")


def _dw_trunc(s: str, width: int = 38) -> str:
    s = _sanitize(s)
    acc = 0
    for i, ch in enumerate(s):
        acc += 2 if ord(ch) > 0x2E80 else 1
        if acc > width:
            return s[:i] + "…"
    return s


def _preview_text_format(raw: str, max_lines: int = 16, max_chars: int = 600) -> str:
    """清洗并初裁用于悬停预览卡片的多行文本：保留换行、剔除控制符，超长末尾补 …。"""
    s = (raw or "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = []
    for ch in s:
        if ch == "\n":
            cleaned.append("\n")
        elif ch == "\t":
            cleaned.append("  ")
        elif ch.isprintable():
            cleaned.append(ch)
    text = "".join(cleaned).strip()
    if not text:
        return ""
    truncated = False
    lines = text.split("\n")
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    out = "\n".join(lines)
    if len(out) > max_chars:
        out = out[:max_chars].rstrip()
        truncated = True
    return (out.rstrip() + "…") if truncated else out


def _wrap_preview_text(text: str, font, max_w: int = 204, max_lines: int = 9) -> str:
    """按真实字体像素宽度将文本折行到至多 max_lines 个可视行，超出部分在末行精准以 … 收口。"""
    fm = QFontMetrics(font)
    opt = QTextOption()
    opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)

    vis_lines: list[str] = []
    paras = text.split("\n")
    overflow = False

    for p_idx, para in enumerate(paras):
        if not para:
            if vis_lines and vis_lines[-1] != "":
                if len(vis_lines) >= max_lines:
                    overflow = True
                    break
                vis_lines.append("")
            continue
        layout = QTextLayout(para, font)
        layout.setTextOption(opt)
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max_w)
            start = line.textStart()
            length = line.textLength()
            seg = para[start:start + length].rstrip(" ")
            has_more_in_para = (start + length) < len(para)
            has_more_paras = any(p.strip() for p in paras[p_idx + 1:])
            if len(vis_lines) == max_lines - 1 and (has_more_in_para or has_more_paras):
                rest = para[start:].strip()
                # 确保无论剩余多长都在 max_w 内带 … 收口
                if not rest.endswith("…"):
                    rest = rest + "…"
                elided = fm.elidedText(rest, Qt.ElideRight, max_w)
                if not elided.endswith("…"):
                    elided = fm.elidedText(rest + "……", Qt.ElideRight, max_w)
                vis_lines.append(elided)
                overflow = True
                break
            vis_lines.append(seg)
            if len(vis_lines) >= max_lines:
                if has_more_in_para or has_more_paras:
                    overflow = True
                break
        layout.endLayout()
        if overflow or len(vis_lines) >= max_lines:
            break

    if not vis_lines:
        return ""
    # 若上游初裁已产生省略号但未触发折行溢出，确保末行不超宽
    if len(vis_lines) == max_lines and overflow and not vis_lines[-1].endswith("…"):
        vis_lines[-1] = fm.elidedText(vis_lines[-1] + "……", Qt.ElideRight, max_w)
    return "\n".join(vis_lines)


def _html_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _rounded_thumb(img: QImage, size: int = 36, radius: int = 6) -> QPixmap:
    """生成居中裁剪的圆角缩略图（避免非方形图片留大白边）。"""
    pm = QPixmap.fromImage(img).scaled(
        size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = max(0, (pm.width() - size) // 2)
    y = max(0, (pm.height() - size) // 2)
    cropped = pm.copy(x, y, min(size, pm.width()), min(size, pm.height()))
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size, size), radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    p.end()
    return out


def _build_qss(t: dict) -> str:
    return (
        f"#ClipShell{{background:transparent;font-family:{theme.FONT_UI};}}"
        f"#ClipCard{{background:{t['card']};border:1px solid {t['border_strong']};border-radius:12px;}}"
        f"#ClipHeader{{background:transparent;border-bottom:1px solid {t['divider']};}}"
        f"#ClipFilterBar{{background:transparent;border-bottom:1px solid {t['divider']};}}"
        f"#ClipSearch{{border:1px solid {t['border']};border-radius:8px;"
        f"background:{t['raised']};color:{t['text']};padding:5px 8px 5px 4px;font-size:12.5px;}}"
        f"#ClipSearch:focus{{border-color:{t['accent']};background:{t['card']};}}"
        f"QToolButton#TopIconBtn{{border:none;border-radius:7px;background:transparent;padding:3px;}}"
        f"QToolButton#TopIconBtn::menu-indicator{{image:none;width:0px;}}"
        f"QToolButton#TopIconBtn:hover{{background:{t['hover']};}}"
        f"QToolButton#TopIconBtn[active=\"true\"]{{background:{t['active_bg']};}}"
        f"QPushButton[pill=\"true\"]{{border:none;border-radius:6px;background:transparent;"
        f"color:{t['text2']};padding:3px 9px;font-size:12px;font-weight:500;}}"
        f"QPushButton[pill=\"true\"]:hover{{background:{t['hover']};color:{t['text']};}}"
        f"QPushButton[pill=\"true\"][active=\"true\"]{{background:{t['active_bg']};"
        f"color:{t['accent']};font-weight:600;}}"
        f"#ClipMeta{{color:{t['muted']};font-size:11px;font-family:{theme.FONT_MONO};background:transparent;}}"
        f"#ClipList{{background:transparent;border:none;outline:0;font-size:13px;}}"
        f"#ClipList::item{{border-radius:8px;margin:1px 6px;}}"
        f"#ClipList::item:hover{{background:{t['hover']};}}"
        f"#ClipList::item:selected{{background:{t['active_bg']};}}"
        f"QScrollBar:vertical{{background:transparent;width:12px;margin:4px 2px;}}"
        f"QScrollBar::handle:vertical{{background:{t['border_strong']};border-radius:4px;"
        f"min-height:32px;margin:0 1px;}}"
        f"QScrollBar::handle:vertical:hover{{background:{t['muted']};}}"
        f"QScrollBar::handle:vertical:pressed{{background:{t['accent']};}}"
        f"QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0px;}}"
        f"QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{{background:transparent;}}"
        f"#ClipFooter{{background:transparent;border-top:1px solid {t['divider']};}}"
        f"#FooterHint{{color:{t['muted']};font-size:11px;background:transparent;}}"
        f"QLabel[l1]{{font-size:13px;color:{t['text']};background:transparent;}}"
        f"QLabel[l2]{{font-size:11px;color:{t['muted']};background:transparent;}}"
        f"QLabel[num]{{font-size:11px;color:{t['muted']};font-family:{theme.FONT_MONO};background:transparent;}}"
        f"QLabel[pwtitle]{{font-size:12.5px;font-weight:600;color:{t['text']};background:transparent;}}"
        f"QLabel[pwline]{{font-size:12px;color:{t['text']};background:{t['raised']};"
        f"border:1px solid {t['border']};border-radius:6px;padding:2px 8px;}}"
        f"QLabel[pwline]:hover{{background:{t['active_bg']};border-color:{t['accent']};color:{t['accent']};}}"
        f"QLabel[pwdim]{{font-size:12px;color:{t['muted']};background:transparent;"
        f"border-radius:6px;padding:2px 8px;}}"
    )


class _HintList(QListWidget):
    """空列表居中提示 + 完整键盘导航：Enter 粘贴 / Del 删除 / 1-9 快贴 / Esc 关闭。"""
    paste_row = Signal(int)
    delete_row = Signal(int)
    esc_pressed = Signal()
    focus_search = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hint = "暂无剪贴板记录"
        self._hint_color = QColor("#86909C")

    def set_hint_color(self, color: str):
        self._hint_color = QColor(color)
        self.viewport().update()

    def keyPressEvent(self, e):
        k = e.key()
        row = self.currentRow()
        if k in (Qt.Key_Return, Qt.Key_Enter):
            if self.count():
                self.paste_row.emit(max(0, row))
            return
        if k == Qt.Key_Delete and row >= 0:
            self.delete_row.emit(row)
            return
        if Qt.Key_1 <= k <= Qt.Key_9 and (k - Qt.Key_1) < self.count():
            n = k - Qt.Key_1
            self.setCurrentRow(n)
            self.paste_row.emit(n)
            return
        if k == Qt.Key_Escape:
            self.esc_pressed.emit()
            return
        if k == Qt.Key_Up and row <= 0:
            self.focus_search.emit()
            return
        super().keyPressEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.count() == 0:
            p = QPainter(self.viewport())
            p.setPen(self._hint_color)
            p.drawText(self.viewport().rect(), Qt.AlignCenter, self.hint)


class _PreviewTip(QLabel):
    """图片 / 文本条目悬停预览浮窗（鼠标穿透且贴在窗口外侧，不遮挡列表）。"""

    def __init__(self, t: dict = None):
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._t = t or theme.LIGHT
        self._mode = "img"
        self.apply_theme(self._t)
        self.hide()

    def apply_theme(self, t: dict):
        self._t = t
        self._sync_style()

    def _sync_style(self):
        t = self._t
        if self._mode == "text":
            self.setStyleSheet(
                f"QLabel{{background:{t['card']};color:{t['text']};"
                f"border:1px solid {t['border_strong']};border-radius:10px;"
                f"padding:9px 11px;font-size:12px;font-family:{theme.FONT_UI};}}")
        else:
            self.setStyleSheet(
                f"QLabel{{background:{t['card']};border:1px solid {t['border_strong']};"
                f"border-radius:8px;padding:4px;}}")

    def show_image(self, pm: QPixmap):
        self._mode = "img"
        self._sync_style()
        self.setWordWrap(False)
        self.setText("")
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        self.setAlignment(Qt.AlignCenter)
        self.setPixmap(pm)
        self.adjustSize()

    def show_text(self, text: str):
        self._mode = "text"
        self._sync_style()
        self.setPixmap(QPixmap())
        # 先解除上一次 setFixedSize 锁定的尺寸上下限，避免不同长短文本来回切换时卡住旧尺寸
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        self.setWordWrap(False)
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.setTextFormat(Qt.PlainText)
        self.ensurePolished()
        # 与图片预览（180×180）体量接近：内容区最大 206px 宽 × 9 可视行，超出在末行以 … 收口
        wrapped = _wrap_preview_text(text, self.font(), max_w=206, max_lines=9)
        self.setText(wrapped)
        self.adjustSize()
        fm = QFontMetrics(self.font())
        lines = wrapped.split("\n") if wrapped else [""]
        content_w = max((fm.horizontalAdvance(ln) for ln in lines), default=0)
        hint = self.sizeHint()
        w = min(236, max(120, max(content_w + 28, hint.width() + 2)))
        h = min(216, max(38, max(len(lines) * fm.lineSpacing() + 22, hint.height() + 2)))
        self.setFixedSize(w, h)


class _ClickLabel(QLabel):
    """可点击胶囊标签（不向父级 itemClicked 冒泡）。"""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit()
            e.accept()
        else:
            super().mousePressEvent(e)


class _HeaderBar(QWidget):
    """顶栏容器：双击空白处快捷切换锁定态。"""
    double_clicked = Signal()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.double_clicked.emit()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)


def _pw_chip(prefix: str, value: str, muted_hex: str, clickable: bool = True) -> QLabel:
    lab = _ClickLabel() if clickable else QLabel()
    lab.setProperty("pwline" if clickable else "pwdim", True)
    lab.setTextFormat(Qt.RichText)
    lab.setText(
        f'<span style="color:{muted_hex};font-size:11px;">{prefix}</span>'
        f'&nbsp;&nbsp;{_html_escape(_dw_trunc(value, 30))}')
    lab.setMinimumHeight(24)
    return lab


class ClipWindow(QWidget):
    """现代剪贴板历史与密码快贴面板：顶部搜索 + 分段筛选 + 极简 2 行列表。"""

    def __init__(self, store: ClipStore, cfg: dict, monitor=None, on_settings=None,
                 pw_provider=None, on_pwman=None):
        super().__init__(None)
        self._store = store
        self._cfg = cfg
        self._t = theme.tokens(cfg)
        self._monitor = monitor
        self._on_settings = on_settings
        self._pw_provider = pw_provider
        self._on_pwman = on_pwman
        self._pw_revealed: set = set()
        self._mode = "all"                # all / images / pins / pw
        self._search = ""
        self._items: list[ClipItem] = []
        self._pw_items: list[dict] = []
        self._dims: dict = {}
        self._drag_off: QPoint | None = None
        self._last_paste = 0.0
        self._target_hwnd = 0
        self._tip_item = None
        self._tip_pending_item = None
        self._tip_timer = QTimer(self, singleShot=True)
        self._tip_timer.setInterval(_PREVIEW_DELAY_MS)
        self._tip_timer.timeout.connect(self._on_tip_timeout)

        cc = cfg.setdefault("clip", {})
        cc.setdefault("popup_pos", "cursor")
        cc.setdefault("pin_stay", False)
        cc.setdefault("retention_days", 30)
        cc.setdefault("max_entries", 500)
        store.retention_days = int(cc["retention_days"] or 0)
        store.max_entries = int(cc["max_entries"] or 0)
        self._locked = bool(cc["pin_stay"])

        self.setObjectName("ClipShell")
        self.setWindowFlags(Qt.Tool | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(342, 475)
        self.setWindowTitle("剪贴板历史")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._card = QFrame(self)
        self._card.setObjectName("ClipCard")
        outer.addWidget(self._card)

        col = QVBoxLayout(self._card)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # ---- 顶栏：集成搜索框 + 锁定 / 设置 / 关闭
        self._header = _HeaderBar(self._card)
        self._header.setObjectName("ClipHeader")
        self._header.double_clicked.connect(self._toggle_lock)
        hh = QHBoxLayout(self._header)
        hh.setContentsMargins(8, 8, 6, 8)
        hh.setSpacing(4)

        self.search = QLineEdit(self._header)
        self.search.setObjectName("ClipSearch")
        self.search.setPlaceholderText("搜索剪贴板与密码…")
        self.search.setClearButtonEnabled(True)
        self._search_act = self.search.addAction(
            svg_icon("search", self._t["muted"], 14, 1.5), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self._on_search)
        self.search.installEventFilter(self)
        hh.addWidget(self.search, 1)

        def _top_btn(ic_name: str, tip: str):
            b = QToolButton(self._header)
            b.setObjectName("TopIconBtn")
            b.setIcon(svg_icon(ic_name, self._t["text2"], 15, 1.5))
            b.setIconSize(QSize(15, 15))
            b.setFixedSize(26, 26)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(tip)
            return b

        self.btn_lock = _top_btn("unlock", "锁定 / 解锁：锁定后连续粘贴不自动关闭")
        self.btn_lock.clicked.connect(self._toggle_lock)
        self.btn_settings = _top_btn("settings", "设置")
        self.btn_settings.setVisible(self._on_settings is not None)
        if self._on_settings is not None:
            self.btn_settings.clicked.connect(self._open_settings)
        self.btn_close = _top_btn("close", "关闭 (Esc)")
        self.btn_close.clicked.connect(self.hide)
        hh.addWidget(self.btn_lock)
        hh.addWidget(self.btn_settings)
        hh.addWidget(self.btn_close)
        col.addWidget(self._header)

        # ---- 筛选胶囊条：[全部 | 图片 | 常用 | 密码]  ...  计数
        fbar = QWidget(self._card)
        fbar.setObjectName("ClipFilterBar")
        fh = QHBoxLayout(fbar)
        fh.setContentsMargins(10, 6, 12, 6)
        fh.setSpacing(4)
        self._mode_btns = {}
        for key, label in (("all", "全部"), ("images", "图片"),
                           ("pins", "常用"), ("pw", "密码")):
            b = QPushButton(label, fbar)
            b.setProperty("pill", "true")
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setFixedHeight(24)
            b.clicked.connect(lambda _=False, k=key: self._set_mode(k))
            if key == "pw" and self._pw_provider is None:
                b.hide()
            fh.addWidget(b)
            self._mode_btns[key] = b
        fh.addStretch(1)
        self.title = QLabel("0 条", fbar)
        self.title.setObjectName("ClipMeta")
        fh.addWidget(self.title)
        col.addWidget(fbar)

        # ---- 列表区
        self.list = _HintList(self._card)
        self.list.setObjectName("ClipList")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setMouseTracking(True)
        self.list.itemClicked.connect(lambda it: self._paste(it.data(Qt.UserRole)))
        self.list.itemDoubleClicked.connect(lambda it: self._paste(it.data(Qt.UserRole)))
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.paste_row.connect(self._kb_paste)
        self.list.delete_row.connect(self._kb_delete)
        self.list.esc_pressed.connect(self.hide)
        self.list.focus_search.connect(self.search.setFocus)
        self.list.itemEntered.connect(self._on_item_entered)
        self.list.viewport().installEventFilter(self)
        col.addWidget(self.list, 1)

        # ---- 底部极简提示栏 + ··· 菜单
        ftr = QWidget(self._card)
        ftr.setObjectName("ClipFooter")
        fth = QHBoxLayout(ftr)
        fth.setContentsMargins(10, 5, 6, 5)
        fth.setSpacing(4)
        hint = QLabel("1-9 快贴 · Enter 粘贴 · Del 删 · Esc 关", ftr)
        hint.setObjectName("FooterHint")
        fth.addWidget(hint, 1)

        self._dots = QToolButton(ftr)
        self._dots.setObjectName("TopIconBtn")
        self._dots.setIconSize(QSize(16, 16))
        self._dots.setFixedSize(26, 24)
        self._dots.setCursor(Qt.PointingHandCursor)
        self._dots.setFocusPolicy(Qt.NoFocus)
        self._dots.setToolTip("更多操作")
        self._dots.setPopupMode(QToolButton.InstantPopup)
        fth.addWidget(self._dots)
        col.addWidget(ftr)

        self._tip = _PreviewTip(self._t)
        self.apply_theme(self._t)
        self._sync_mode()
        self.refresh()

    def _open_settings(self):
        self.hide()
        if self._on_settings is not None:
            self._on_settings()

    def apply_theme(self, t: dict):
        self._t = t
        self.setStyleSheet(_build_qss(t))
        self.list.set_hint_color(t["muted"])
        self._tip.apply_theme(t)
        self._search_act.setIcon(svg_icon("search", t["muted"], 14, 1.5))
        self.btn_settings.setIcon(svg_icon("settings", t["text2"], 16, 1.5))
        self.btn_close.setIcon(svg_icon("close", t["text2"], 16, 1.5))
        self._dots.setIcon(svg_icon("dots", t["text2"], 16, 1.5))
        self._dots.setMenu(self._build_menu())
        self._sync_lock_btn()
        self._sync_mode()
        if self._items or self._pw_items:
            self.refresh()

    # ------------------------------------------------ 弹出
    def popup(self):
        """热键 toggle：已显示则隐藏；否则按 popup_pos 定位并刷新列表。"""
        if self.isVisible():
            self.hide()
            return
        self.refresh()
        self.search.clear()
        mode = self._cfg["clip"].get("popup_pos", "cursor")
        if mode == "center":
            g = QApplication.primaryScreen().availableGeometry()
            self.move(g.center().x() - self.width() // 2, g.center().y() - self.height() // 2)
        elif mode == "remember" and self._cfg["clip"].get("last_pos"):
            p = QPoint(int(self._cfg["clip"]["last_pos"][0]), int(self._cfg["clip"]["last_pos"][1]))
            g = (QApplication.screenAt(p) or QApplication.primaryScreen()).availableGeometry()
            p.setX(min(max(p.x(), g.left()), max(g.left(), g.right() - self.width() + 1)))
            p.setY(min(max(p.y(), g.top()), max(g.top(), g.bottom() - self.height() + 1)))
            self.move(p)
        else:
            p = QCursor.pos()
            g = (QApplication.screenAt(p) or QApplication.primaryScreen()).availableGeometry()
            self.move(min(max(g.left(), p.x()), g.right() - self.width() + 1),
                      min(max(g.top(), p.y()), g.bottom() - self.height() + 1))
        try:
            self._target_hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        except Exception:
            self._target_hwnd = 0
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()

    # ------------------------------------------------ 列表
    def refresh(self):
        self._cancel_tip()
        self.list.clear()
        self._pw_items = []
        self._items = []
        if self._mode == "pw":
            self._pw_items = self._query_pw(self._search, allow_all=True)
            for rec in self._pw_items:
                it, w = self._make_pw_item(rec)
                self.list.addItem(it)
                self.list.setItemWidget(it, w)
            self.title.setText(f"密码 · {len(self._pw_items)} 条")
            self.list.hint = "密码库为空" if not self._search else "无匹配的密码条目"
        else:
            self._items = self._store.query(self._search, limit=200)
            if self._mode == "pins":
                self._items = [ci for ci in self._items if ci.pinned]
            elif self._mode == "images":
                self._items = [ci for ci in self._items if ci.has_image]
            if self._mode == "all":
                self._pw_items = self._query_pw(self._search)
            for rec in self._pw_items:
                it, w = self._make_pw_item(rec)
                self.list.addItem(it)
                self.list.setItemWidget(it, w)
            for i, ci in enumerate(self._items):
                it, w = self._make_item(ci, i + 1)
                self.list.addItem(it)
                self.list.setItemWidget(it, w)
            if self._mode == "pins":
                self.title.setText(f"常用 · {len(self._items)} 条")
            elif self._mode == "images":
                self.title.setText(f"图片 · {len(self._items)} 条")
            else:
                cnt = f"{len(self._items)} 条"
                if self._pw_items:
                    cnt += f" +{len(self._pw_items)} 密码"
                self.title.setText(cnt)
            if self._search:
                self.list.hint = "无匹配结果"
            elif self._mode == "pins":
                self.list.hint = "暂无常用项（右键条目可设为常用）"
            elif self._mode == "images":
                self.list.hint = "暂无图片记录"
            else:
                self.list.hint = "暂无剪贴板记录"
        self.list.scrollToTop()

    def _query_pw(self, search: str, allow_all: bool = False) -> list[dict]:
        kw = (search or "").strip()
        if self._pw_provider is None:
            return []
        if not kw and not allow_all:
            return []
        try:
            store = self._pw_provider()
        except Exception:
            return []
        if store is None:
            return []
        try:
            if kw:
                return store.quick_search(kw, limit=10)
            return store.query("")[:50]
        except Exception:
            return []

    def _on_search(self, text: str):
        self._search = text
        self.refresh()

    def _make_item(self, ci: ClipItem, num: int):
        """极简两行条目：彻底移除文本大绿 T 图标，图片配圆角 40×40 缩略图。"""
        t = self._t
        fm = self.list.fontMetrics()
        it = QListWidgetItem()
        it.setData(Qt.UserRole, ci)

        w = QWidget()
        # 鼠标事件穿透到 QListWidget.viewport()：防止子控件吞掉 MouseMove 导致图片悬停预览失灵
        w.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        h = QHBoxLayout(w)
        h.setContentsMargins(6, 6, 6, 6)
        h.setSpacing(7)

        # 左列：1-9 静音序号 或 常用图钉
        num_lab = QLabel(w)
        num_lab.setProperty("num", True)
        num_lab.setFixedWidth(16)
        num_lab.setAlignment(Qt.AlignCenter)
        if ci.pinned:
            num_lab.setPixmap(svg_icon("pin", t["accent"], 12, 1.6).pixmap(12, 12))
        else:
            num_lab.setText(str(num) if num <= 9 else "·")
        h.addWidget(num_lab)

        elide_w = _ELIDE_W
        if ci.has_image:
            dims = self._image_dims(ci)
            line1 = f"图片  {dims[0]} × {dims[1]}" if dims else "图片"
            if ci.thumb_png:
                img = QImage.fromData(QByteArray(ci.thumb_png))
                if not img.isNull():
                    th = QLabel(w)
                    th.setPixmap(_rounded_thumb(img, 36, 6))
                    th.setFixedSize(36, 36)
                    th.setStyleSheet(
                        f"border:1px solid {t['border']};border-radius:6px;background:transparent;")
                    h.addWidget(th)
                    elide_w -= 43
                    it.setData(Qt.UserRole + 1, ("img", bytes(ci.thumb_png)))
        elif ci.files:
            line1 = _trunc(", ".join(os.path.basename(f) for f in ci.files), 64)
            ic = QLabel(w)
            ic.setPixmap(svg_icon("file", t["accent"], 18, 1.5).pixmap(18, 18))
            ic.setFixedSize(22, 22)
            ic.setAlignment(Qt.AlignCenter)
            h.addWidget(ic)
            elide_w -= 28
            fp_preview = _preview_text_format("\n".join(ci.files), max_lines=16, max_chars=600)
            if fp_preview:
                it.setData(Qt.UserRole + 1, ("text", fp_preview))
        elif _sanitize(ci.text):
            first_line = ci.text.strip().splitlines()[0] if ci.text.strip() else ""
            line1 = _trunc(first_line, 72)
            txt_preview = _preview_text_format(ci.text, max_lines=16, max_chars=600)
            if txt_preview:
                it.setData(Qt.UserRole + 1, ("text", txt_preview))
        else:
            line1 = _trunc("、".join(ci.fmt_names[:3]), 64)
            ic = QLabel(w)
            ic.setPixmap(svg_icon("box", t["muted"], 18, 1.5).pixmap(18, 18))
            ic.setFixedSize(22, 22)
            ic.setAlignment(Qt.AlignCenter)
            h.addWidget(ic)
            elide_w -= 28

        line2 = time.strftime("%m-%d %H:%M", time.localtime(ci.ts))
        if ci.source_app:
            line2 += f" · {ci.source_app}"

        v = QVBoxLayout()
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        la = QLabel(fm.elidedText(line1, Qt.ElideRight, elide_w), w)
        la.setProperty("l1", True)
        lb = QLabel(fm.elidedText(line2, Qt.ElideRight, elide_w), w)
        lb.setProperty("l2", True)
        v.addWidget(la)
        v.addWidget(lb)
        h.addLayout(v, 1)
        it.setSizeHint(w.sizeHint())
        return it, w

    def _make_pw_item(self, rec: dict):
        """密码条目：标题 + 可独立点击的 [账号] / [密码] 胶囊行。"""
        t = self._t
        it = QListWidgetItem()
        it.setData(Qt.UserRole, ("pw", rec))
        it.setToolTip(f"{rec['title'] or rec['username']}\n点击账号行粘贴账号，点击密码行粘贴密码")

        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(8, 8, 10, 8)
        h.setSpacing(8)

        key = QLabel(w)
        key.setPixmap(svg_icon("nav_pw", t["accent"], 15, 1.6).pixmap(15, 15))
        key.setFixedSize(18, 56)
        key.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        key.setContentsMargins(0, 4, 0, 0)
        h.addWidget(key)

        v = QVBoxLayout()
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        name = _sanitize(rec["title"])
        acct = _sanitize(rec["username"])
        line1_val = f"{name} · {acct}" if (name and acct) else (acct or name)
        if acct:
            la = _pw_chip("账号", line1_val, t["muted"], clickable=True)
            la.clicked.connect(lambda r=rec: self._paste_pw(r, "username"))
        else:
            la = _pw_chip("账号", name or "—", t["muted"], clickable=False)
        v.addWidget(la)

        shown = _sanitize(rec["password"]) if rec["id"] in self._pw_revealed else "•" * 8
        lb = _pw_chip("密码", shown or "—", t["muted"], clickable=bool(rec["password"]))
        if rec["password"]:
            lb.clicked.connect(lambda r=rec: self._paste_pw(r, "password"))
        v.addWidget(lb)
        h.addLayout(v, 1)
        it.setSizeHint(w.sizeHint())
        return it, w

    def _image_dims(self, ci: ClipItem):
        if ci.id in self._dims:
            return self._dims[ci.id]
        dims = None
        imgs = sorted(((k, v) for k, v in self._store.get_payload(ci.id)["formats"].items()
                       if k.startswith("image/") or k == "application/x-qt-image"),
                      key=lambda kv: (0 if kv[0] == "image/png" else 1, -len(kv[1])))
        for _, data in imgs:
            buf = QBuffer()
            buf.setData(QByteArray(data))
            buf.open(QBuffer.ReadOnly)
            sz = QImageReader(buf).size()
            if sz.isValid() and sz.width() > 0 and sz.height() > 0:
                dims = (sz.width(), sz.height())
                break
            img = QImage.fromData(QByteArray(data))
            if not img.isNull():
                dims = (img.width(), img.height())
                break
        self._dims[ci.id] = dims
        return dims

    # ------------------------------------------------ 回放 / 粘贴
    def _replay(self, ci: ClipItem):
        if self._monitor is not None and hasattr(self._monitor, "suppress_next"):
            self._monitor.suppress_next(2)
        payload = self._store.get_payload(ci.id)
        fmts = payload["formats"]
        is_pure_img = (not payload["text"] and not payload["files"]
                       and bool(fmts)
                       and all(k.startswith("image/") or k == "application/x-qt-image"
                               for k in fmts))
        used_lossless = False
        if is_pure_img and (QApplication.platformName() or "").lower() != "offscreen":
            raw = fmts.get("image/png") or next(iter(fmts.values()), b"")
            img = QImage.fromData(QByteArray(bytes(raw))) if raw else QImage()
            if not img.isNull() and clipimg.copy_image(img):
                used_lossless = True
        if not used_lossless:
            md = QMimeData()
            for fmt, data in fmts.items():
                if data:
                    md.setData(fmt, QByteArray(bytes(data)))
            png = fmts.get("image/png")
            if png:
                img = QImage.fromData(QByteArray(png))
                if not img.isNull():
                    md.setImageData(img)
            QApplication.clipboard().setMimeData(md)
        try:
            self._store.touch(ci.id)
        except Exception:
            traceback.print_exc()
        if self.isVisible():
            self.refresh()

    def _paste(self, ci: ClipItem):
        if not isinstance(ci, ClipItem):
            return
        now = time.time()
        if now - self._last_paste < 0.3:
            return
        self._last_paste = now
        self._replay(ci)
        self._send_paste()

    # ------------------------------------------------ 键盘操作
    def _kb_paste(self, row: int):
        it = self.list.item(row)
        if it is None:
            return
        data = it.data(Qt.UserRole)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "pw":
            self._paste_pw(data[1], "password")
        else:
            self._paste(data)

    def _kb_delete(self, row: int):
        it = self.list.item(row)
        if it is None:
            return
        data = it.data(Qt.UserRole)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "pw":
            return
        self._delete(data)

    def _cancel_tip(self):
        """立即取消待弹出计时并收起当前预览浮窗。"""
        if getattr(self, "_tip_timer", None) is not None:
            self._tip_timer.stop()
        self._tip_pending_item = None
        self._tip.hide()
        self._tip_item = None

    def _schedule_tip(self, item):
        """悬停图片条目后延迟 0.5s 展示预览；在同条目内微移不打断计时，跨条目重置计时。"""
        if item is None or item.data(Qt.UserRole + 1) is None:
            self._cancel_tip()
            return
        # 正在展示的就是这一条：保持稳定展示不闪烁
        if self._tip.isVisible() and item is self._tip_item:
            self._tip_pending_item = item
            return
        # 已经在给这一条倒计时 0.5s：不重置计时（避免光标在行内轻微滑动一直出不来）
        if item is self._tip_pending_item and self._tip_timer.isActive():
            return
        # 切到了另一条图片：先隐藏旧预览，再为新条目重新倒计时 0.5s
        self._tip.hide()
        self._tip_item = None
        self._tip_pending_item = item
        self._tip_timer.start(_PREVIEW_DELAY_MS)

    def _on_tip_timeout(self):
        """0.5s 到点后核验窗口可见且光标仍落在目标图片条目上（离屏测试跳过真实光标校验）。"""
        item = self._tip_pending_item
        if item is None or not self.isVisible():
            self._cancel_tip()
            return
        if (QApplication.platformName() or "").lower() != "offscreen":
            vp = self.list.viewport()
            local = vp.mapFromGlobal(QCursor.pos())
            if not vp.rect().contains(local):
                self._cancel_tip()
                return
            cur = self.list.itemAt(local)
            if cur is not item:
                self._schedule_tip(cur)
                return
        self._show_tip(item)

    def _on_item_entered(self, item):
        self._schedule_tip(item)

    def _show_tip(self, item):
        payload = item.data(Qt.UserRole + 1)
        if not payload:
            self._cancel_tip()
            return
        if isinstance(payload, tuple) and len(payload) == 2:
            kind, val = payload
        else:
            kind, val = "img", payload
        if kind == "img":
            img = QImage.fromData(QByteArray(val))
            if img.isNull():
                self._cancel_tip()
                return
            pm = QPixmap.fromImage(img).scaled(180, 180, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self._tip.show_image(pm)
        elif kind == "text" and val:
            self._tip.show_text(str(val))
        else:
            self._cancel_tip()
            return
        # 贴在剪贴板窗口外侧（优先右侧，放不下切左侧），彻底杜绝滑进预览卡造成闪烁或失灵
        g = (QApplication.screenAt(self.frameGeometry().center())
             or QApplication.primaryScreen()).availableGeometry()
        win_g = self.frameGeometry()
        x = win_g.right() + 8
        if x + self._tip.width() > g.right() - 4:
            x = win_g.left() - self._tip.width() - 8
        rc = self.list.visualItemRect(item)
        if rc.isValid():
            row_mid_y = self.list.viewport().mapToGlobal(rc.center()).y()
        else:
            row_mid_y = QCursor.pos().y()
        y = row_mid_y - self._tip.height() // 2
        x = max(g.left() + 4, min(x, max(g.left() + 4, g.right() - self._tip.width() - 4)))
        y = max(g.top() + 4, min(y, max(g.top() + 4, g.bottom() - self._tip.height() - 4)))
        self._tip.move(x, y)
        self._tip.show()
        self._tip_item = item

    def _hover_update(self, pos):
        it = self.list.itemAt(pos)
        self._schedule_tip(it)

    def hide(self):
        self._cancel_tip()
        super().hide()

    def eventFilter(self, obj, e):
        if obj is self.list.viewport():
            t = e.type()
            if t == QEvent.Leave:
                self._cancel_tip()
            elif t == QEvent.MouseMove:
                self._hover_update(e.position().toPoint())
            elif t == QEvent.Wheel:
                QTimer.singleShot(0, self._recheck_hover_after_wheel)
            return False
        if obj is self.search and e.type() == QEvent.KeyPress:
            k = e.key()
            if k == Qt.Key_Down and self.list.count():
                row = max(0, self.list.currentRow())
                self.list.setCurrentRow(row)
                self.list.setFocus()
                return True
            if k in (Qt.Key_Return, Qt.Key_Enter) and self.list.count():
                self._kb_paste(max(0, self.list.currentRow()))
                return True
        return super().eventFilter(obj, e)

    def _recheck_hover_after_wheel(self):
        if not self.isVisible():
            return
        vp = self.list.viewport()
        pos = vp.mapFromGlobal(QCursor.pos())
        if vp.rect().contains(pos):
            self._hover_update(pos)
        else:
            self._cancel_tip()

    def _copy_only(self, ci: ClipItem):
        self._replay(ci)

    # ------------------------------------------------ 密码条目：粘贴 / 复制
    def _paste_pw(self, rec: dict, field: str):
        val = rec.get(field) or ""
        if not val:
            return
        now = time.time()
        if now - self._last_paste < 0.3:
            return
        self._last_paste = now
        self._copy_pw(rec, field)
        self._send_paste()

    def _send_paste(self):
        if not self._locked:
            self.hide()
            QTimer.singleShot(120, _send_ctrl_v)
            return
        hwnd = int(getattr(self, "_target_hwnd", 0) or 0)
        if _focus_target(hwnd):
            QTimer.singleShot(120, _send_ctrl_v)
        else:
            self.hide()
            QTimer.singleShot(120, _send_ctrl_v)
            QTimer.singleShot(350, self._reshow)

    def _reshow(self):
        if self._locked and not self.isVisible():
            self.show()
            self.raise_()
            self.activateWindow()
            self.search.setFocus()

    def _copy_pw(self, rec: dict, field: str):
        val = rec.get(field) or ""
        if not val:
            return
        if field == "password":
            sup = self._monitor.suppress_next if (
                self._monitor is not None and hasattr(self._monitor, "suppress_next")
            ) else None
            if sup is not None:
                sup(2)
            QTimer.singleShot(30_000, lambda v=val, s=sup: _clear_clip_if_match(v, s))
        QApplication.clipboard().setText(val)

    def _auto_clear_clip(self, text: str):
        _clear_clip_if_match(text)

    # ------------------------------------------------ 右键菜单 / ··· 菜单
    def _menu(self, pos):
        it = self.list.itemAt(pos)
        if it is None:
            return
        data = it.data(Qt.UserRole)
        gpos = self.list.viewport().mapToGlobal(pos)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "pw":
            self._pw_menu(data[1], gpos)
            return
        ci: ClipItem = data
        m = QMenu(self)
        m.setStyleSheet(theme.menu_qss(self._t))
        a_pin = m.addAction("取消常用" if ci.pinned else "设为常用")
        a_copy = m.addAction("仅复制到剪贴板")
        m.addSeparator()
        a_del = m.addAction("删除")
        act = m.exec(gpos)
        if act is a_pin:
            self._set_pinned(ci, not ci.pinned)
        elif act is a_copy:
            self._copy_only(ci)
        elif act is a_del:
            self._delete(ci)

    def _pw_menu(self, rec: dict, gpos):
        m = QMenu(self)
        m.setStyleSheet(theme.menu_qss(self._t))
        a_acct = m.addAction("粘贴账号")
        a_pwd = m.addAction("粘贴密码")
        m.addSeparator()
        a_ca = m.addAction("仅复制账号")
        a_cp = m.addAction("仅复制密码")
        rid = rec["id"]
        a_eye = m.addAction("隐藏密码" if rid in self._pw_revealed else "显示密码")
        a_open = None
        if self._on_pwman is not None:
            m.addSeparator()
            a_open = m.addAction("打开密码管理…")
        act = m.exec(gpos)
        if act is a_acct:
            self._paste_pw(rec, "username")
        elif act is a_pwd:
            self._paste_pw(rec, "password")
        elif act is a_ca:
            self._copy_pw(rec, "username")
        elif act is a_cp:
            self._copy_pw(rec, "password")
        elif act is a_eye:
            if rid in self._pw_revealed:
                self._pw_revealed.discard(rid)
            else:
                self._pw_revealed.add(rid)
            self.refresh()
        elif act is a_open and act is not None:
            self._on_pwman()

    def _build_menu(self) -> QMenu:
        m = QMenu(self)
        m.setStyleSheet(theme.menu_qss(self._t))
        m.addAction("刷新", self.refresh)
        m.addAction("清空历史（保留常用）", self._clear_history)
        if self._on_pwman is not None:
            m.addAction("密码管理…", self._on_pwman)
        if self._on_settings is not None:
            m.addAction("设置…", self._open_settings)
        return m

    def _clear_history(self):
        ret = QMessageBox.question(
            self, "SnapPin", "确定清空剪贴板历史吗？（常用项会保留）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret == QMessageBox.Yes:
            self._dims.clear()
            self._store.clear(keep_pinned=True)
            self.refresh()

    def _set_pinned(self, ci: ClipItem, pinned: bool):
        self._store.set_pinned(ci.id, pinned)
        self.refresh()

    def _delete(self, ci: ClipItem):
        self._store.delete(ci.id)
        self._dims.pop(ci.id, None)
        self.refresh()

    # ------------------------------------------------ 锁定与筛选模式
    def _toggle_lock(self):
        self._locked = not self._locked
        self._cfg["clip"]["pin_stay"] = self._locked
        config.save(self._cfg)
        self._sync_lock_btn()

    def _sync_lock_btn(self):
        t = self._t
        self.btn_lock.setProperty("active", "true" if self._locked else "false")
        self.btn_lock.style().unpolish(self.btn_lock)
        self.btn_lock.style().polish(self.btn_lock)
        self.btn_lock.setIcon(svg_icon(
            "lock" if self._locked else "unlock",
            t["accent"] if self._locked else t["text2"], 16, 1.5))

    def _set_mode(self, mode: str):
        if mode != "all" and self._mode == mode:
            self._mode = "all"
        else:
            self._mode = mode
        self._sync_mode()
        self.refresh()

    def _sync_mode(self):
        for k, b in self._mode_btns.items():
            on = (self._mode == k)
            b.setProperty("active", "true" if on else "false")
            b.style().unpolish(b)
            b.style().polish(b)

    # ------------------------------------------------ 关闭 / 拖动
    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)

    def event(self, e: QEvent) -> bool:
        if e.type() == QEvent.WindowDeactivate and not self._locked:
            if (QApplication.activePopupWidget() is None
                    and QApplication.activeModalWidget() is None):
                self.hide()
        return super().event(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_off = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_off is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_off)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._drag_off is not None:
            self._drag_off = None
            self._cfg["clip"]["last_pos"] = [self.x(), self.y()]
            config.save(self._cfg)
        super().mouseReleaseEvent(e)


if __name__ == "__main__":
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    import sys
    import tempfile

    config.save = lambda c: None

    app = QApplication([])
    db = os.path.join(tempfile.gettempdir(), "snappin_clipwin_selftest.db")
    if os.path.exists(db):
        os.remove(db)
    store = ClipStore(db)
    store.add({"formats": {"text/plain": "第一条 测试文本".encode("utf-8")},
               "text": "第一条 测试文本", "hash": "h1"})
    store.add({"formats": {"text/plain": b"second entry"}, "text": "second entry", "hash": "h2"})
    store.add({"formats": {"text/plain": "乱码\r\n控制\x00字符\x1b测试".encode("utf-8")},
               "text": "乱码\r\n控制\x00字符\x1b测试", "hash": "h3"})

    cfg = {"clip": {"popup_pos": "center", "pin_stay": False, "retention_days": 30, "max_entries": 100}}

    from pwman import PasswordStore as _PWS
    pwdb = os.path.join(tempfile.gettempdir(), "snappin_clipwin_pw_selftest.db")
    if os.path.exists(pwdb):
        os.remove(pwdb)
    pws = _PWS(pwdb)
    pws.add("GitHub", "alice@example.com", "s3cret-pw")

    win = ClipWindow(store, cfg, pw_provider=lambda: pws)
    assert not win._locked

    win.popup()
    assert win.isVisible() and win.list.count() == 3
    assert all(win.list.item(i).text() == "" for i in range(win.list.count()))
    labels = win.list.itemWidget(win.list.item(0)).findChildren(QLabel)
    assert not any("\x00" in lb.text() or "\x1b" in lb.text() for lb in labels)

    win.search.setText("second")
    assert win.list.count() == 1
    win.search.setText("不存在的词")
    assert win.list.count() == 0 and win.list.hint == "无匹配结果"
    win.search.setText("")
    assert win.list.count() == 3

    sent = []
    sys.modules[__name__]._send_ctrl_v = lambda: sent.append(True)
    win._paste(win.list.item(0).data(Qt.UserRole))
    t0 = time.time()
    while time.time() - t0 < 0.4:
        app.processEvents()
        time.sleep(0.01)
    assert sent == [True] and not win.isVisible()

    # 锁定 + 顶栏按钮
    win.popup()
    win.btn_lock.click()
    assert win._locked
    win._paste(win.list.item(0).data(Qt.UserRole))
    t0 = time.time()
    while time.time() - t0 < 0.4:
        app.processEvents()
        time.sleep(0.01)
    assert sent == [True, True] and win.isVisible()
    win.btn_lock.click()
    assert not win._locked
    win.btn_close.click()
    assert not win.isVisible()

    # 密码搜索与双胶囊粘贴
    win.popup()
    win.search.setText("github")
    assert win.list.count() == 1
    pwt = win.list.item(0).data(Qt.UserRole)
    assert isinstance(pwt, tuple) and pwt[0] == "pw"
    pwrec = pwt[1]
    lab_txt = " ".join(lb.text() for lb in win.list.itemWidget(win.list.item(0)).findChildren(QLabel))
    assert "alice@example.com" in lab_txt and "•••" in lab_txt and "s3cret-pw" not in lab_txt
    win._pw_revealed.add(pwrec["id"])
    win.refresh()
    lab_txt = " ".join(lb.text() for lb in win.list.itemWidget(win.list.item(0)).findChildren(QLabel))
    assert "s3cret-pw" in lab_txt
    win._pw_revealed.discard(pwrec["id"])
    win._paste_pw(pwrec, "password")
    t0 = time.time()
    while time.time() - t0 < 0.4:
        app.processEvents()
        time.sleep(0.01)
    assert QApplication.clipboard().text() == "s3cret-pw" and not win.isVisible()
    win._auto_clear_clip("s3cret-pw")
    assert QApplication.clipboard().text() == ""

    # 筛选胶囊：常用 / 图片 / 密码 / 深色主题切换
    win.popup()
    win.search.clear()
    win._set_pinned(win.list.item(0).data(Qt.UserRole), True)
    win._set_mode("pins")
    assert win._mode == "pins" and win.list.count() == 1
    win._set_mode("pw")
    assert win._mode == "pw" and win.list.count() == 1
    win._set_mode("all")
    assert win._mode == "all"

    png_img = QImage(400, 300, QImage.Format_RGB32)
    png_img.fill(0xFF2563EB)
    buf = QBuffer()
    buf.open(QBuffer.WriteOnly)
    assert png_img.save(buf, "PNG")
    store.add({"formats": {"image/png": bytes(buf.data())}, "text": "", "hash": "himg_new"})
    png_img2 = QImage(300, 200, QImage.Format_RGB32)
    png_img2.fill(0xFF16A34A)
    buf2 = QBuffer()
    buf2.open(QBuffer.WriteOnly)
    assert png_img2.save(buf2, "PNG")
    store.add({"formats": {"image/png": bytes(buf2.data())}, "text": "", "hash": "himg_new2"})
    win.refresh()
    assert (win.width(), win.height()) == (342, 475), f"窗口应缩小 10% 为 342x475，实际 {(win.width(), win.height())}"
    win._set_mode("images")
    assert win._mode == "images" and win.list.count() == 2
    img_it0, img_it1 = win.list.item(0), win.list.item(1)
    # 0.5s 延迟展示：刚移入时不立刻弹出，计时器启动
    win._on_item_entered(img_it0)
    assert not win._tip.isVisible() and win._tip_timer.isActive() and win._tip_timer.interval() == 500
    # 同一条目内来回微移不打断计时，到点后正常弹出
    win._on_item_entered(img_it0)
    assert win._tip_timer.isActive()
    win._on_tip_timeout()
    assert win._tip.isVisible() and win._tip_item is img_it0
    # 切到第二张图片：立即收起旧图并重新计时 0.5s，到点后切到第二张（来回滑动不失效）
    win._on_item_entered(img_it1)
    assert not win._tip.isVisible() and win._tip_pending_item is img_it1 and win._tip_timer.isActive()
    win._on_tip_timeout()
    assert win._tip.isVisible() and win._tip_item is img_it1
    # 滑回第一张图片再次恢复正常
    win._on_item_entered(img_it0)
    win._on_tip_timeout()
    assert win._tip.isVisible() and win._tip_item is img_it0
    # 离开列表立即取消计时并隐藏
    win.eventFilter(win.list.viewport(), QEvent(QEvent.Leave))
    assert not win._tip.isVisible() and not win._tip_timer.isActive()

    # 文本条目同样支持 0.5s 悬停预览 + 超长省略 …；短/长/图片来回切换自适应尺寸；密码条目绝不弹预览
    long_txt = "\n".join(f"第 {k} 行较长文本内容用于验证多行悬停预览以及超长末尾省略号展示效果" for k in range(1, 20))
    store.add({"formats": {"text/plain": long_txt.encode("utf-8")}, "text": long_txt, "hash": "hlongtxt"})
    short_txt = "短文本预览测试"
    store.add({"formats": {"text/plain": short_txt.encode("utf-8")}, "text": short_txt, "hash": "hshorttxt"})
    win._set_mode("all")
    short_it = win.list.item(0)
    long_it = win.list.item(1)
    win._on_item_entered(short_it)
    assert not win._tip.isVisible() and win._tip_timer.isActive()
    win._on_tip_timeout()
    assert win._tip.isVisible() and win._tip._mode == "text"
    short_h = win._tip.height()
    # 从短文本切到超长文本：浮窗必须突破旧固定高度，自动增高且末行带 …
    win._on_item_entered(long_it)
    assert not win._tip.isVisible() and win._tip_timer.isActive()
    win._on_tip_timeout()
    assert win._tip.isVisible() and win._tip._mode == "text" and win._tip.text().endswith("…"), \
        f"超长文本预览应带省略号: {win._tip.text()!r}"
    long_h = win._tip.height()
    assert long_h > short_h + 60, f"长文本高度({long_h})应明显大于短文本({short_h})"
    assert win._tip.width() <= 236 and win._tip.height() <= 216
    assert len(win._tip.text().split("\n")) <= 9
    # 再切回短文本：高度必须收回，不残留长文本空白
    win._on_item_entered(short_it)
    win._on_tip_timeout()
    assert win._tip.height() <= short_h + 4, f"切回短文本高度应回落: {win._tip.height()} vs {short_h}"
    win._set_mode("pw")
    pw_it = win.list.item(0)
    win._on_item_entered(pw_it)
    assert not win._tip.isVisible() and not win._tip_timer.isActive(), "密码条目严禁触发悬停预览"
    win._set_mode("all")

    # 深色主题实时切换
    win.apply_theme(theme.DARK)
    assert win._t["name"] == "dark"
    win.apply_theme(theme.LIGHT)

    # _focus_target 非法句柄守卫
    assert _focus_target(0) is False and _focus_target(0xDEADBEEF) is False

    pws.close()
    print("clipwin 自测通过: 顶部搜索/分段筛选(全部-图片-常用-密码)/极简2行列表/密码双胶囊/双主题/锁定/悬停预览 全部 OK")
    win.hide()
    QApplication.clipboard().clear()
    del win, store, app
