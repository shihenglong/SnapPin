"""贴图窗口 v4 — 贴图即取字 + 段落级翻译 + 智能背景修复 + 译文可选 + 划词翻译 + Ctrl+F 搜索。"""
import time

import numpy as np

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (QBrush, QColor, QDesktopServices, QFont, QFontDatabase,
                           QFontMetrics, QIcon, QImage, QMouseEvent, QPainter,
                           QPen, QPixmap, QTextLayout, QTextOption)
from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsDropShadowEffect,
                               QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel,
                               QLineEdit, QMenu, QPushButton, QTextEdit, QToolButton,
                               QVBoxLayout, QWidget)

import clipimg
import ocr_layout
import theme
from icons import icon, APP_ICON_SVG
from ocrtext_layer import OcrTextItemLayer

try:
    import cv2
except Exception:
    cv2 = None

MARGIN = 14
ACCENT_PIN = "#2563EB"
_INLINE_LANGS = (
    ("zh-CN", "简体中文"),
    ("zh-TW", "繁體中文"),
    ("en", "English"),
    ("ja", "日本語"),
    ("ko", "한국어"),
)


class _PopupCard(QFrame):
    """贴图内浮层容器：自带箭头指针并拦截鼠标/滚轮事件，避免操作浮层时误拖贴图或关闭浮层。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.ArrowCursor)

    def mousePressEvent(self, e):
        e.accept()

    def mouseMoveEvent(self, e):
        e.accept()

    def mouseReleaseEvent(self, e):
        e.accept()

    def wheelEvent(self, e):
        e.accept()


def _app_icon() -> QIcon:
    from PySide6.QtSvg import QSvgRenderer
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    QSvgRenderer(APP_ICON_SVG.encode()).render(p)
    p.end()
    return QIcon(pm)


def _join_text(a: str, b: str) -> str:
    """相邻文字块拼接：中日韩之间不加空格，西文之间加空格。"""
    if not a:
        return b
    if not b:
        return a

    def cjk(ch):
        return '\u2e80' <= ch <= '\u9fff' or '\u3000' <= ch <= '\u303f' \
            or '\uff00' <= ch <= '\uffef'
    sep = "" if (cjk(a[-1]) or cjk(b[0])) else " "
    return a + sep + b


# 译文渲染字体候选：显式选第一个本机真实安装的家族。
# 硬编码 "Microsoft YaHei" 在没装雅黑/字体解析被替换的机器上，Qt 按各自规则
# 换字体，度量与实际字形容易对不齐，译文行间挤成重叠——这是换机才复现的根因。
_TR_FAMILIES = ("Microsoft YaHei", "Microsoft YaHei UI", "DengXian", "SimHei",
                "SimSun", "NSimSun", "Noto Sans CJK SC", "Source Han Sans SC",
                "Source Han Sans CN", "WenQuanYi Micro Hei", "Malgun Gothic",
                "Meiryo", "Yu Gothic UI", "MS Gothic")
_TR_FAMILY = None                     # 进程内缓存（字体表启动后不变）


def _tr_family() -> str:
    global _TR_FAMILY
    if _TR_FAMILY is None:
        installed = set(QFontDatabase.families())
        _TR_FAMILY = next((fam for fam in _TR_FAMILIES if fam in installed),
                          QFont().defaultFamily())
    return _TR_FAMILY


class BoxLayer(QWidget):
    """覆盖在图片上的绘制层：贴图边框 + OCR 文字块高亮。鼠标事件全部穿透。"""

    def __init__(self, win):
        super().__init__(win)
        self._win = win
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _):
        self._win.paint_boxes(self)


class _TextLayerView(QGraphicsView):
    """PixPin 文字图层的显示与交互宿主。

    透明无边框叠在图片上：命中文字 → 交给图层做「字符区间」选字；
    未命中 → 把事件翻译回窗口坐标再转发给 PinWindow，保持「空白拖拽移动
    贴图」的原手感（QGraphicsView 默认会吞掉所有鼠标事件）。
    """

    def __init__(self, win, scene):
        super().__init__(scene, win)
        self._win = win
        self.setStyleSheet("background:transparent;border:none;")
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.viewport().setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.IBeamCursor)

    def _scene_pos(self, e) -> QPointF:
        return self.mapToScene(e.position().toPoint())

    def _forward(self, e, handler):
        gp = e.globalPosition().toPoint()
        ev = QMouseEvent(e.type(), QPointF(self._win.mapFromGlobal(gp)),
                         e.globalPosition(), e.button(), e.buttons(),
                         e.modifiers())
        handler(ev)

    def mousePressEvent(self, e):
        layer = self._win._text_layer
        pos = self._scene_pos(e)
        if e.button() == Qt.LeftButton and layer.hit_test(pos) is not None:
            layer.begin_selection(pos)
            self._win._selecting = True
            e.accept()
            return
        e.ignore()
        self._forward(e, self._win.mousePressEvent)

    def mouseMoveEvent(self, e):
        layer = self._win._text_layer
        if self._win._selecting:
            layer.drag_selection(self._scene_pos(e))
            e.accept()
            return
        pos = self._scene_pos(e)
        hit = layer.hit_test(pos) is not None
        self.setCursor(Qt.IBeamCursor if hit else Qt.SizeAllCursor)
        if not (e.buttons() & Qt.LeftButton):
            # 悬停：只管光标，不转发——转给 PinWindow 会把它设成"移动"箭头，
            # 用户就以为文字不可选（表现为「拖不了选字」）
            e.accept()
            return
        e.ignore()
        self._forward(e, self._win.mouseMoveEvent)

    def mouseReleaseEvent(self, e):
        if self._win._selecting:
            self._win._text_layer.end_selection()
            self._win._selecting = False
            self._win._after_select()
            e.accept()
            return
        e.ignore()
        self._forward(e, self._win.mouseReleaseEvent)

    def mouseDoubleClickEvent(self, e):
        e.ignore()
        self._forward(e, self._win.mouseDoubleClickEvent)

    def wheelEvent(self, e):
        # 必须把原 QWheelEvent 直接交回 PinWindow，不能走 _forward（会误构 QMouseEvent
        # 导致访问 angleDelta 抛 AttributeError，贴图滚轮缩放与透明度调节完全失效）
        self._win.wheelEvent(e)


class PinWindow(QWidget):
    """一张贴图：自动 OCR；文字上拖拽=选中（高亮）；Ctrl+C/右键复制；空白拖拽=移动。"""
    instances = []
    _id_seq = 0

    def __init__(self, pixmap: QPixmap, global_pos, cfg, ocr_runner, translator, parent=None):
        super().__init__(parent)
        PinWindow._id_seq += 1
        self.pin_id = PinWindow._id_seq
        self._cfg = cfg
        self._t = theme.tokens(cfg)
        self._ocr = ocr_runner
        self._translator = translator
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setWindowIcon(_app_icon())

        self._pix = pixmap
        self._scale = 1.0
        self._ocr_boxes = []          # [{'box': QRect(原始像素), 'text': str, 'vertical': bool}]
        self._src_layer_boxes = []
        self._tr_layer_boxes = []
        self._qrs = None              # 惰性二维码结果缓存
        self._selecting = False       # 正在拖拽选字（PixPin 文字图层接管）
        self._band_start = None
        self._band = QRect()
        self._press_mode = None       # 'move'（选字已交给文字图层）
        self._press_global = QPoint()
        self._moved = False
        self._translated_pix = None
        self._sbs_pix = None
        self._show_translated = False
        self._side_by_side = False
        self._peeking_orig = False
        self._tr_blocks = []
        self._tr_results = []
        self._tr_wait = 0               # OCR 未完成时的自动重试轮次（防无限循环）
        self._ocr_done = False          # 首次自动取字是否已出结果（成功/失败都算）
        self._ocr_hooked = False
        self._region_hooked = False
        self._tr_hooked = False
        self._inline_tr_hooked = False
        self._closed = False
        self._esc_t0 = 0.0              # 上一次 Esc 时刻（双击 Esc 关闭用）
        self._search_matches = []
        self._search_idx = -1
        self._inline_src = ""
        self._inline_target = cfg.get("translate", {}).get("target", "zh-CN")
        self._hover_hint_shown = 0
        self._toast_timer = QTimer(self, singleShot=True)
        self._toast_timer.timeout.connect(self._hide_toast)
        self._hover_hint_timer = QTimer(self, singleShot=True)
        self._hover_hint_timer.timeout.connect(self._hide_hover_hint)
        self._auto_ocr_timer = QTimer(self, singleShot=True)
        self._auto_ocr_retry = 0
        self._auto_ocr_timer.timeout.connect(self._auto_ocr_tick)
        self._tr_retry_timer = QTimer(self, singleShot=True)
        self._tr_retry_timer.timeout.connect(self.translate_replace)

        self._label = QLabel(self)
        self._label.setScaledContents(True)
        self._label.setMouseTracking(True)
        if cfg.get("pin", {}).get("shadow", True):
            eff = QGraphicsDropShadowEffect(self)
            eff.setBlurRadius(24)
            eff.setOffset(0, 4)
            eff.setColor(QColor(0, 0, 0, 70))
            self._label.setGraphicsEffect(eff)

        self._box_layer = BoxLayer(self)
        self._box_layer.raise_()

        # PixPin 文字图层（OcrTextItemLayer / OcrGraphicsTextItem 复刻）：
        # 每个识别块是一个 QGraphicsItem，选中态是字符区间
        self._scene = QGraphicsScene(self)
        self._text_layer = OcrTextItemLayer()
        self._scene.addItem(self._text_layer)
        self._view = _TextLayerView(self, self._scene)
        self._view.raise_()

        self._toast = QLabel(self)
        self._toast.hide()

        # 鼠标移入贴图时的划词提示胶囊（鼠标穿透，不阻挡点击与划选）
        self._hover_hint = QLabel("拖动文字可直接划选复制 · 双击复制贴图", self)
        self._hover_hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._hover_hint.hide()

        # 划词悬浮胶囊：[复制] [翻译]
        self._sel_capsule = _PopupCard(self)
        cap_lay = QHBoxLayout(self._sel_capsule)
        cap_lay.setContentsMargins(5, 4, 5, 4)
        cap_lay.setSpacing(4)
        self._cap_copy = QPushButton("复制", self._sel_capsule)
        self._cap_tr = QPushButton("翻译", self._sel_capsule)
        for b in (self._cap_copy, self._cap_tr):
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setFixedHeight(24)
            cap_lay.addWidget(b)
        self._cap_copy.clicked.connect(self._capsule_copy)
        self._cap_tr.clicked.connect(self._capsule_translate)
        self._sel_capsule.hide()

        # 行内划词译文气泡卡片（带独立目标语言下拉框，不影响全局设置；译文区明确为划词 IBeam 指针）
        self._inline_pop = _PopupCard(self)
        ip_lay = QVBoxLayout(self._inline_pop)
        ip_lay.setContentsMargins(10, 8, 10, 8)
        ip_lay.setSpacing(6)

        ip_hdr = QHBoxLayout()
        ip_hdr.setContentsMargins(0, 0, 0, 0)
        ip_hdr.setSpacing(6)
        self._inline_title = QLabel("划词翻译", self._inline_pop)
        ip_hdr.addWidget(self._inline_title)
        ip_hdr.addStretch(1)
        self._inline_lang_cb = theme.ModernComboBox(self._t, self._inline_pop)
        self._inline_lang_cb.setFixedHeight(24)
        self._inline_lang_cb.setMinimumWidth(86)
        for code, label in _INLINE_LANGS:
            self._inline_lang_cb.addItem(label, code)
        self._inline_lang_cb.currentIndexChanged.connect(self._on_inline_lang_changed)
        ip_hdr.addWidget(self._inline_lang_cb)
        ip_lay.addLayout(ip_hdr)

        self._inline_text = QTextEdit(self._inline_pop)
        self._inline_text.setReadOnly(True)
        self._inline_text.setFrameShape(QFrame.NoFrame)
        self._inline_text.setCursor(Qt.IBeamCursor)
        self._inline_text.viewport().setCursor(Qt.IBeamCursor)
        self._inline_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._inline_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._inline_text.setMinimumHeight(32)
        self._inline_text.setMaximumHeight(160)
        ip_lay.addWidget(self._inline_text)

        ip_row = QHBoxLayout()
        ip_row.setContentsMargins(0, 0, 0, 0)
        ip_row.setSpacing(6)
        ip_row.addStretch(1)
        self._inline_copy = QPushButton("复制译文", self._inline_pop)
        self._inline_close = QPushButton("关闭", self._inline_pop)
        for b in (self._inline_copy, self._inline_close):
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setFixedHeight(24)
            ip_row.addWidget(b)
        self._inline_copy.clicked.connect(self._copy_inline_tr)
        self._inline_close.clicked.connect(self._hide_inline_pop)
        ip_lay.addLayout(ip_row)
        self._inline_pop.hide()

        # Ctrl+F 贴图内搜索条
        self._search_bar = _PopupCard(self)
        sb_lay = QHBoxLayout(self._search_bar)
        sb_lay.setContentsMargins(8, 4, 6, 4)
        sb_lay.setSpacing(4)
        self._search_edit = QLineEdit(self._search_bar)
        self._search_edit.setCursor(Qt.IBeamCursor)
        self._search_edit.setPlaceholderText("查找文字…")
        self._search_edit.setFixedWidth(150)
        self._search_edit.textChanged.connect(self._on_search_changed)
        self._search_edit.returnPressed.connect(self._search_next)
        self._search_count = QLabel("0/0", self._search_bar)
        self._search_prev_btn = QToolButton(self._search_bar)
        self._search_next_btn = QToolButton(self._search_bar)
        self._search_close_btn = QToolButton(self._search_bar)
        self._search_prev_btn.setText("↑")
        self._search_next_btn.setText("↓")
        self._search_close_btn.setText("✕")
        for b in (self._search_prev_btn, self._search_next_btn, self._search_close_btn):
            b.setFixedSize(22, 22)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
        self._search_prev_btn.clicked.connect(self._search_prev)
        self._search_next_btn.clicked.connect(self._search_next)
        self._search_close_btn.clicked.connect(self._close_search)
        sb_lay.addWidget(self._search_edit)
        sb_lay.addWidget(self._search_count)
        sb_lay.addWidget(self._search_prev_btn)
        sb_lay.addWidget(self._search_next_btn)
        sb_lay.addWidget(self._search_close_btn)
        self._search_bar.hide()

        self.apply_theme(self._t)

        geo = self._compute_geo(pixmap, global_pos)
        self.setGeometry(geo)
        self._apply_pix()
        self.setCursor(Qt.SizeAllCursor)
        PinWindow.instances.append(self)
        self._auto_ocr_retry = 0
        self._auto_ocr_timer.start(60)

    def _hide_toast(self):
        self._toast.hide()

    def _hide_hover_hint(self):
        self._hover_hint.hide()

    def _maybe_show_hover_hint(self):
        """鼠标移入贴图且已识别到可选文字时，轻柔提示可直接划选文字（每张贴图最多提示 2 次）。"""
        if self._closed or not self._ocr_boxes or self._hover_hint_shown >= 2:
            return
        if self._selecting or self._text_layer.has_selection() \
                or not self._inline_pop.isHidden() or not self._search_bar.isHidden():
            return
        self._hover_hint_shown += 1
        self._hover_hint.adjustSize()
        x = max(MARGIN + 4, (self.width() - self._hover_hint.width()) // 2)
        y = MARGIN + 8
        self._hover_hint.move(x, y)
        self._hover_hint.show()
        self._hover_hint.raise_()
        self._hover_hint_timer.start(2400)

    def enterEvent(self, e):
        super().enterEvent(e)
        self._maybe_show_hover_hint()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self._hover_hint_timer.stop()
        self._hover_hint.hide()

    def _auto_ocr_tick(self):
        self._auto_ocr(self._auto_ocr_retry)

    def apply_theme(self, t: dict):
        self._t = t
        self._inline_lang_cb.set_theme(t)
        self._toast.setStyleSheet(
            "background:rgba(23,26,33,225);color:#F3F4F6;border-radius:6px;"
            f"padding:4px 12px;font-size:12px;font-family:{theme.FONT_UI};")
        self._hover_hint.setStyleSheet(
            "background:rgba(23,26,33,205);color:#F8FAFC;border-radius:12px;"
            f"padding:4px 12px;font-size:11.5px;font-family:{theme.FONT_UI};")
        self._sel_capsule.setStyleSheet(
            f"QFrame{{background:{t['toolbar_bg']};border:1px solid {t['toolbar_border']};"
            f"border-radius:8px;}}"
            f"QPushButton{{background:transparent;color:{t['text']};border:none;"
            f"border-radius:6px;padding:0 9px;font-size:12px;font-family:{theme.FONT_UI};}}"
            f"QPushButton:hover{{background:{t['active_bg']};color:{t['accent']};}}")
        self._inline_pop.setStyleSheet(
            f"QFrame{{background:{t['card']};border:1px solid {t['border_strong']};"
            f"border-radius:10px;}}"
            f"QLabel{{color:{t['muted']};font-size:11px;font-weight:600;"
            f"background:transparent;border:none;font-family:{theme.FONT_UI};}}"
            f"QTextEdit{{background:{t['raised']};color:{t['text']};border:1px solid {t['divider']};"
            f"border-radius:6px;padding:5px 7px;font-size:12.5px;font-family:{theme.FONT_UI};}}"
            f"QComboBox{{background:{t['raised']};color:{t['text']};border:1px solid {t['border']};"
            f"border-radius:6px;padding:1px 22px 1px 8px;font-size:11px;font-family:{theme.FONT_UI};}}"
            f"QComboBox::drop-down{{border:none;width:18px;background:transparent;}}"
            f"QComboBox::down-arrow{{image:none;border:none;}}"
            f"QComboBox QAbstractItemView{{background:{t['card']};color:{t['text']};"
            f"border:1px solid {t['border_strong']};border-radius:8px;outline:0;padding:3px;}}"
            f"QComboBox QAbstractItemView::item{{background:{t['card']};color:{t['text']};"
            f"min-height:24px;padding:2px 8px;border-radius:5px;border:none;}}"
            f"QComboBox QAbstractItemView::item:hover{{background:{t['hover']};}}"
            f"QComboBox QAbstractItemView::item:selected{{background:{t['accent']};color:{t['accent_fg']};}}"
            f"QPushButton{{background:{t['raised']};color:{t['text2']};border:none;"
            f"border-radius:5px;padding:0 9px;font-size:11px;font-family:{theme.FONT_UI};}}"
            f"QPushButton:hover{{background:{t['active_bg']};color:{t['accent']};}}")
        self._search_bar.setStyleSheet(
            f"QFrame{{background:{t['toolbar_bg']};border:1px solid {t['toolbar_border']};"
            f"border-radius:8px;}}"
            f"QLineEdit{{background:{t['raised']};color:{t['text']};border:1px solid {t['border']};"
            f"border-radius:5px;padding:2px 6px;font-size:12px;font-family:{theme.FONT_UI};}}"
            f"QLabel{{color:{t['muted']};font-size:11px;font-family:{theme.FONT_MONO};"
            f"border:none;background:transparent;}}"
            f"QToolButton{{border:none;border-radius:5px;color:{t['text2']};"
            f"background:transparent;font-size:11px;}}"
            f"QToolButton:hover{{background:{t['toolbar_btn_hover']};}}")
        self.update()

    # ------------------------------------------------ 几何
    def _current_pix(self) -> QPixmap:
        if self._peeking_orig:
            return self._pix
        if self._side_by_side and self._sbs_pix is not None:
            return self._sbs_pix
        return self._translated_pix if (self._show_translated and self._translated_pix) \
            else self._pix

    def _content_size(self):
        pm = self._current_pix()
        w = int(pm.width() / (pm.devicePixelRatio() or 1.0) * self._scale)
        h = int(pm.height() / (pm.devicePixelRatio() or 1.0) * self._scale)
        return QSize(w, h)

    def _compute_geo(self, pix, global_pos):
        scr = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        avail = scr.availableGeometry()
        size = QSize(int(pix.width() / (pix.devicePixelRatio() or 1.0)),
                     int(pix.height() / (pix.devicePixelRatio() or 1.0)))
        max_w, max_h = int(avail.width() * 0.9), int(avail.height() * 0.9)
        self._scale = min(1.0, max_w / max(1, size.width()), max_h / max(1, size.height()))
        disp_w = max(1, int(size.width() * self._scale)) + 2 * MARGIN
        disp_h = max(1, int(size.height() * self._scale)) + 2 * MARGIN
        pos = QPoint(global_pos.x() - MARGIN, global_pos.y() - MARGIN)
        pos = QPoint(max(avail.left(), min(pos.x(), max(avail.left(), avail.right() - disp_w + 1))),
                     max(avail.top(), min(pos.y(), max(avail.top(), avail.bottom() - disp_h + 1))))
        return QRect(pos, QSize(disp_w, disp_h))

    def _apply_pix(self):
        size = self._content_size()
        self._label.setGeometry(MARGIN, MARGIN, size.width(), size.height())
        self._label.setPixmap(self._current_pix())
        self._box_layer.setGeometry(MARGIN, MARGIN, size.width(), size.height())
        self._box_layer.raise_()
        # 文字图层：scene 用图像原始像素坐标，缩放交给 view 的 transform，
        # 这样 item 内部（字符插值、二分命中）完全不用管 zoom
        pm = self._current_pix()
        iw = max(1, pm.width())
        ih = max(1, pm.height())
        self._scene.setSceneRect(0, 0, iw, ih)
        self._view.resetTransform()
        self._view.scale(size.width() / iw, size.height() / ih)
        self._view.setGeometry(MARGIN, MARGIN, size.width(), size.height())
        self._view.raise_()
        self.resize(size.width() + 2 * MARGIN, size.height() + 2 * MARGIN)
        if not self._search_bar.isHidden():
            self._place_search_bar()
        self.update()

    # ------------------------------------------------ 缩放/透明度
    def wheelEvent(self, e):
        dy = e.angleDelta().y()
        if dy == 0:
            return
        if e.modifiers() & Qt.ControlModifier:
            op = self.windowOpacity() + (0.05 if dy > 0 else -0.05)
            self.setWindowOpacity(max(0.15, min(1.0, op)))
            self._toast_text(f"透明度 {int(self.windowOpacity() * 100)}%")
            e.accept()
            return
        factor = 1.1 if dy > 0 else 1 / 1.1
        old_scale = self._scale
        new_scale = max(0.1, min(8.0, old_scale * factor))
        if abs(new_scale - old_scale) < 1e-4:
            e.accept()
            return
        ratio = new_scale / old_scale
        rel = self._ev_pos(e) - QPoint(MARGIN, MARGIN)
        self._scale = new_scale
        self._apply_pix()
        self.move(self.x() + int(rel.x() * (1 - ratio)),
                  self.y() + int(rel.y() * (1 - ratio)))
        e.accept()

    def _toast_text(self, text, ms=1600):
        """ms=0 表示常驻提示（如「翻译中...」），由调用方负责隐藏。"""
        self._toast.setText(text)
        self._toast.adjustSize()
        self._toast.move((self.width() - self._toast.width()) // 2,
                         max(0, self.height() - 40))
        self._toast.show()
        self._toast.raise_()
        if ms > 0:
            self._toast_timer.start(ms)
        else:
            self._toast_timer.stop()

    # ------------------------------------------------ 鼠标：文字上拖拽=选字，空白拖拽=移动
    def _ev_pos(self, e):
        """事件可能由 QLabel 冒泡而来（坐标是子控件局部的），统一映射回窗口坐标。"""
        return self.mapFromGlobal(e.globalPosition().toPoint())

    def mousePressEvent(self, e):
        self.setFocus()
        self._sel_capsule.hide()
        self._inline_pop.hide()
        if e.button() != Qt.LeftButton:
            return
        pos = self._ev_pos(e)
        self._press_global = e.globalPosition().toPoint()
        self._moved = False
        if e.modifiers() & Qt.ShiftModifier:
            self._band_start = pos
            self._band = QRect()
            self._press_mode = None
            return
        # 选字已交给 PixPin 文字图层：_TextLayerView 命中文字时自行处理，
        # 只有未命中才把事件转发到这里 → 这里只剩「移动贴图」
        self._press_mode = "move"
        self.setCursor(Qt.SizeAllCursor)
        self._drag_at = self._press_global - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        pos = self._ev_pos(e)
        if e.buttons() & Qt.LeftButton:
            if self._band_start is not None:
                self._band = QRect(self._band_start, pos).normalized()
                self.update()
                return
            if self._press_mode == "move":
                gp = e.globalPosition().toPoint()
                if (gp - self._press_global).manhattanLength() > 5:
                    self._moved = True
                self.move(gp - self._drag_at)
                return
        self.setCursor(Qt.SizeAllCursor)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if self._band_start is not None:
            band = self._band
            self._band_start = None
            self._band = QRect()
            if band.width() > 6 and band.height() > 6:
                self._ocr_region(band)
            self.update()
            return
        self._press_mode = None

    def _after_select(self):
        """选字结束：隐藏移入提示，并在选区旁弹出极简 [复制] [翻译] 悬浮胶囊。"""
        self._hover_hint.hide()
        if not self._text_layer.has_selection():
            self._sel_capsule.hide()
            return
        self._inline_pop.hide()
        self._cap_tr.setVisible(self._translator is not None)
        self._sel_capsule.adjustSize()
        sr = self._text_layer.selection_scene_rect()
        if not sr.isNull():
            pt = self._view.mapFromScene(sr.bottomRight())
            x = MARGIN + pt.x() - self._sel_capsule.width()
            y = MARGIN + pt.y() + 6
            if y + self._sel_capsule.height() > self.height() - MARGIN:
                pt_top = self._view.mapFromScene(sr.topRight())
                y = MARGIN + pt_top.y() - self._sel_capsule.height() - 6
        else:
            x = (self.width() - self._sel_capsule.width()) // 2
            y = max(MARGIN, self.height() - self._sel_capsule.height() - MARGIN)
        x = max(MARGIN, min(x, max(MARGIN, self.width() - self._sel_capsule.width() - MARGIN)))
        y = max(MARGIN, min(y, max(MARGIN, self.height() - self._sel_capsule.height() - MARGIN)))
        self._sel_capsule.move(x, y)
        self._sel_capsule.show()
        self._sel_capsule.raise_()

    def _capsule_copy(self):
        self._copy_selection()
        self._sel_capsule.hide()

    def _capsule_translate(self):
        self._sel_capsule.hide()
        if self._translator is None:
            return
        text = self._text_layer.selection_text(_join_text).strip()
        if not text:
            return
        self._inline_src = text
        # 每次重新划词翻译默认初始为全局目标语言，但后续弹窗内切换绝不改动全局配置
        default_tgt = self._cfg.get("translate", {}).get("target", "zh-CN")
        self._inline_target = default_tgt
        idx = next((i for i, (c, _) in enumerate(_INLINE_LANGS) if c == default_tgt), 0)
        self._inline_lang_cb.blockSignals(True)
        self._inline_lang_cb.setCurrentIndex(idx)
        self._inline_lang_cb.blockSignals(False)
        self._run_inline_translate(text, self._inline_target)

    def _on_inline_lang_changed(self):
        lang = self._inline_lang_cb.currentData()
        if not lang:
            return
        # 仅影响当前划词翻译弹窗，绝不修改 self._cfg["translate"]["target"]
        self._inline_target = str(lang)
        if self._inline_src and self._translator is not None:
            self._run_inline_translate(self._inline_src, self._inline_target)

    def _run_inline_translate(self, text: str, target: str):
        self._show_inline_pop("翻译中…")
        self._translator.done.connect(self._inline_tr_done, Qt.UniqueConnection)
        self._translator.failed.connect(self._inline_tr_failed, Qt.UniqueConnection)
        self._inline_tr_hooked = True
        self._translator.translate([text], target, tag=1)

    def _inline_tr_unhook(self):
        if self._translator is None or not getattr(self, "_inline_tr_hooked", False):
            return
        self._inline_tr_hooked = False
        try:
            self._translator.done.disconnect(self._inline_tr_done)
        except Exception:
            pass
        try:
            self._translator.failed.disconnect(self._inline_tr_failed)
        except Exception:
            pass

    def _inline_tr_done(self, texts, tag):
        if tag != 1:
            return
        self._inline_tr_unhook()
        if getattr(self, "_closed", False):
            return
        res = texts[0] if isinstance(texts, list) and texts else str(texts or "")
        self._show_inline_pop(res.strip() or "（无译文）")

    def _inline_tr_failed(self, msg, tag):
        if tag != 1:
            return
        self._inline_tr_unhook()
        if getattr(self, "_closed", False):
            return
        self._show_inline_pop(f"翻译失败：{msg}")

    def _show_inline_pop(self, text: str):
        self._inline_text.setPlainText(text)
        self._inline_text.setCursor(Qt.IBeamCursor)
        self._inline_text.viewport().setCursor(Qt.IBeamCursor)
        pop_w = max(240, min(360, self.width() - 2 * MARGIN))
        self._inline_pop.setFixedWidth(pop_w)
        doc = self._inline_text.document()
        doc.setTextWidth(pop_w - 38)
        doc_h = int(doc.documentLayout().documentSize().height()) + 16
        self._inline_text.setFixedHeight(max(36, min(156, doc_h)))
        self._inline_pop.adjustSize()
        sr = self._text_layer.selection_scene_rect()
        if not sr.isNull():
            pt = self._view.mapFromScene(sr.bottomLeft())
            x = MARGIN + pt.x()
            y = MARGIN + pt.y() + 6
            if y + self._inline_pop.height() > self.height() - MARGIN:
                pt_top = self._view.mapFromScene(sr.topLeft())
                y = MARGIN + pt_top.y() - self._inline_pop.height() - 6
        else:
            x, y = MARGIN + 8, MARGIN + 8
        x = max(MARGIN, min(x, max(MARGIN, self.width() - self._inline_pop.width() - MARGIN)))
        y = max(MARGIN, min(y, max(MARGIN, self.height() - self._inline_pop.height() - MARGIN)))
        self._inline_pop.move(x, y)
        self._inline_pop.show()
        self._inline_pop.raise_()

    def _copy_inline_tr(self):
        # 优先复制用户在弹窗里划选的部分译文，没划选则复制全部译文
        sel = self._inline_text.textCursor().selectedText().strip()
        t = sel or self._inline_text.toPlainText().strip()
        if t:
            QApplication.clipboard().setText(t)
        self._inline_pop.hide()

    def _hide_inline_pop(self):
        self._inline_pop.hide()

    # ------------------------------------------------ Ctrl+F 贴图内搜索
    def _open_search(self):
        self._search_bar.adjustSize()
        self._place_search_bar()
        self._search_bar.show()
        self._search_bar.raise_()
        self._search_edit.setFocus()
        self._search_edit.selectAll()

    def _place_search_bar(self):
        self._search_bar.adjustSize()
        x = max(MARGIN + 4, self.width() - self._search_bar.width() - MARGIN - 4)
        y = MARGIN + 6
        self._search_bar.move(x, y)
        self._search_bar.raise_()

    def _on_search_changed(self, text: str):
        q = (text or "").strip()
        if not q:
            self._search_matches = []
            self._search_idx = -1
            self._text_layer.clear_search_highlights()
            self._search_count.setText("0/0")
            return
        self._search_matches = self._text_layer.search_matches(q)
        if self._search_matches:
            self._search_idx = 0
            self._text_layer.set_search_highlights(self._search_matches, 0)
            self._search_count.setText(f"1/{len(self._search_matches)}")
        else:
            self._search_idx = -1
            self._text_layer.clear_search_highlights()
            self._search_count.setText("0/0")

    def _search_next(self):
        if not self._search_matches:
            return
        self._search_idx = (self._search_idx + 1) % len(self._search_matches)
        self._text_layer.set_search_highlights(self._search_matches, self._search_idx)
        self._search_count.setText(f"{self._search_idx + 1}/{len(self._search_matches)}")

    def _search_prev(self):
        if not self._search_matches:
            return
        self._search_idx = (self._search_idx - 1) % len(self._search_matches)
        self._text_layer.set_search_highlights(self._search_matches, self._search_idx)
        self._search_count.setText(f"{self._search_idx + 1}/{len(self._search_matches)}")

    def _close_search(self):
        self._search_bar.hide()
        self._search_matches = []
        self._search_idx = -1
        self._text_layer.clear_search_highlights()
        self.setFocus()

    def mouseDoubleClickEvent(self, e):
        # 双击 = 复制贴图 → 自动进入剪贴板历史；不关闭（防误触）。
        # 关闭只走双击 Esc / 右键菜单 / Alt+2
        clipimg.copy_image(self._current_pix())
        e.accept()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_F and (e.modifiers() & Qt.ControlModifier):
            self._open_search()
            e.accept()
            return
        if e.key() == Qt.Key_Space and not e.isAutoRepeat() \
                and not self._search_edit.hasFocus() \
                and self._show_translated and not self._side_by_side:
            self._peeking_orig = True
            self._apply_pix()
            e.accept()
            return
        if e.key() == Qt.Key_Escape:
            if not self._search_bar.isHidden():
                self._close_search()
                return
            if not self._inline_pop.isHidden():
                self._inline_pop.hide()
                return
            if self._text_layer.has_selection():
                self._text_layer.clear_selection()
                self._sel_capsule.hide()
                self._esc_t0 = 0.0        # 清选字不算第一次 Esc
                return
            # 双击 Esc 才关闭：单击只提示，防误关
            now = time.time()
            if now - self._esc_t0 <= 0.6:
                self.close_me()
                return
            self._esc_t0 = now
            self._toast_text("再按一次 Esc 关闭贴图", 1500)
            return
        if e.key() == Qt.Key_C and e.modifiers() & Qt.ControlModifier:
            if self._text_layer.has_selection():
                self._copy_selection()
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat() and self._peeking_orig:
            self._peeking_orig = False
            self._apply_pix()
            e.accept()
            return
        super().keyReleaseEvent(e)

    # ------------------------------------------------ 选字/复制（文字图层接管）
    def _to_orig_rect(self, widget_rect: QRect) -> QRect:
        """控件逻辑矩形 → 原始位图像素矩形（含 DPR 缩放，避免高 DPI 局部 OCR 偏移）。"""
        dpr = self._pix.devicePixelRatio() or 1.0
        k = dpr / max(1e-6, self._scale)
        inner = widget_rect.adjusted(-MARGIN, -MARGIN, -MARGIN, -MARGIN)
        r = QRect(int(round(inner.x() * k)), int(round(inner.y() * k)),
                  int(round(inner.width() * k)), int(round(inner.height() * k)))
        return r & QRect(0, 0, self._pix.width(), self._pix.height())

    def _to_widget_rect(self, orig: QRect) -> QRect:
        dpr = self._pix.devicePixelRatio() or 1.0
        k = self._scale / dpr
        return QRect(MARGIN + int(round(orig.x() * k)), MARGIN + int(round(orig.y() * k)),
                     int(round(orig.width() * k)), int(round(orig.height() * k)))

    def _copy_selection(self, _checked=False):
        """复制选中文字：文本由文字图层按「字符区间」回收，块间用 `_join_text`
        衔接（中日韩不加空格、西文加空格）。"""
        text = self._text_layer.selection_text(_join_text)
        if text.strip():
            n = self._text_layer.selection_count()
            QApplication.clipboard().setText(text)

    # ------------------------------------------------ OCR
    def _auto_ocr(self, retry=0):
        if getattr(self, "_closed", False):
            return
        if self._ocr is None:
            self._ocr_done = True          # 没有 OCR：别让翻译白等
            return
        if self._ocr.busy():
            if retry < 6:
                self._auto_ocr_retry = retry + 1
                self._auto_ocr_timer.start(600)
            else:
                self._ocr_done = True      # 等了 3.6s 仍在忙：放弃，翻译立即报无文字
            return
        self._ocr.done.connect(self._auto_ocr_done, Qt.UniqueConnection)
        self._ocr.failed.connect(self._auto_ocr_failed, Qt.UniqueConnection)
        self._ocr_hooked = True
        self._ocr.run(self._pix)

    def _unhook(self, done_slot, failed_slot):
        if self._ocr is None:
            return
        if done_slot == self._auto_ocr_done:
            if not getattr(self, "_ocr_hooked", False):
                return
            self._ocr_hooked = False
        elif done_slot == self._region_ocr_done:
            if not getattr(self, "_region_hooked", False):
                return
            self._region_hooked = False
        try:
            self._ocr.done.disconnect(done_slot)
        except Exception:
            pass
        try:
            self._ocr.failed.disconnect(failed_slot)
        except Exception:
            pass

    def _auto_ocr_done(self, items):
        self._unhook(self._auto_ocr_done, self._auto_ocr_failed)
        if getattr(self, "_closed", False):
            return
        self._ocr_done = True
        self._set_boxes([QRect(d["box"][0][0], d["box"][0][1],
                               d["box"][1][0] - d["box"][0][0],
                               d["box"][3][1] - d["box"][0][1]) for d in items],
                        [d["text"] for d in items],
                        [d["box"] for d in items],
                        [bool(d.get("vertical", False)) for d in items])

    def _auto_ocr_failed(self, msg):
        self._unhook(self._auto_ocr_done, self._auto_ocr_failed)
        self._unhook(self._region_ocr_done, self._auto_ocr_failed)
        if getattr(self, "_closed", False):
            return
        self._ocr_done = True
        if "正在进行" not in msg:
            self._toast_text(f"取字失败：{msg}")

    def _ocr_region(self, band: QRect):
        if self._ocr is None or self._ocr.busy():
            self._toast_text("OCR 进行中…")
            return
        orig = self._to_orig_rect(band)
        if orig.width() < 4 or orig.height() < 4:
            return
        self._pending_offset = (orig.x(), orig.y())
        self._ocr.done.connect(self._region_ocr_done, Qt.UniqueConnection)
        self._ocr.failed.connect(self._auto_ocr_failed, Qt.UniqueConnection)
        self._region_hooked = True
        self._ocr.run(self._pix.copy(orig))

    def _region_ocr_done(self, items):
        self._unhook(self._region_ocr_done, self._auto_ocr_failed)
        if getattr(self, "_closed", False):
            return
        ox, oy = getattr(self, "_pending_offset", (0, 0))
        self._set_boxes([QRect(ox + d["box"][0][0], oy + d["box"][0][1],
                               d["box"][1][0] - d["box"][0][0],
                               d["box"][3][1] - d["box"][0][1]) for d in items],
                        [d["text"] for d in items],
                        [[[p[0] + ox, p[1] + oy] for p in d["box"]]
                         for d in items],
                        [bool(d.get("vertical", False)) for d in items])

    def _set_boxes(self, rects, texts, quads=None, verticals=None):
        """把识别结果同时喂给两处：

        - `_ocr_boxes`：给排版与翻译链用
        - PixPin 文字图层：四角 + 文本 + 竖排标记，负责选字与高亮"""
        items = []
        for i, (r, t) in enumerate(zip(rects, texts)):
            if not t:
                continue
            items.append({
                "box": r,
                "text": t,
                "quad": quads[i] if quads and i < len(quads) else None,
                "vertical": bool(verticals[i]) if verticals and i < len(verticals) else False,
            })
        items.sort(key=lambda it: (it["box"].y() // 12, it["box"].x()))
        self._ocr_boxes = items
        self._src_layer_boxes = [
            {"quad": it["quad"] if it["quad"] else
                [[it["box"].x(), it["box"].y()],
                 [it["box"].right() + 1, it["box"].y()],
                 [it["box"].right() + 1, it["box"].bottom() + 1],
                 [it["box"].x(), it["box"].bottom() + 1]],
             "text": it["text"],
             "score": it.get("score", 0.0),
             "vertical": it.get("vertical", False)}
            for it in items
        ]
        self._text_layer.set_boxes(self._src_layer_boxes)
        self.update()
        # 如果 OCR 刚识别出文字且鼠标正好停留在贴图上，立即显示划词提示
        if items and self.underMouse():
            self._maybe_show_hover_hint()

    def _sync_text_layer(self):
        """根据当前显示视图切换文字图层（原文模式选原文，译文模式可直接划选复制译文）。"""
        if self._peeking_orig:
            self._text_layer.set_boxes(self._src_layer_boxes)
        elif self._side_by_side and self._tr_layer_boxes:
            # 左右对照：左半原文框 + 右半按原图宽度平移的译文框
            off_x = self._pix.width() + 2
            shifted = []
            for b in self._tr_layer_boxes:
                shifted.append({
                    "quad": [[p[0] + off_x, p[1]] for p in b["quad"]],
                    "text": b["text"],
                    "score": b.get("score", 0.0),
                    "vertical": False,
                })
            self._text_layer.set_boxes(self._src_layer_boxes + shifted)
        elif self._show_translated and self._tr_layer_boxes:
            self._text_layer.set_boxes(self._tr_layer_boxes)
        else:
            self._text_layer.set_boxes(self._src_layer_boxes)
        if not self._search_bar.isHidden() and self._search_edit.text().strip():
            self._on_search_changed(self._search_edit.text())

    # ------------------------------------------------ 视觉行合并成块
    def _blocks(self, split_cols: bool = False):
        """视觉行合并成块。split_cols=True 时同一行内按水平间隙切段：
        多栏/九宫格布局里左右格子同处一行，整行并成一块会让译文矩形横跨
        整行、盖住相邻格子；按间隙切开后方块各自换行、互不遮挡。"""
        boxes = sorted(self._ocr_boxes, key=lambda it: (it["box"].y(), it["box"].x()))
        lines = []
        for it in boxes:
            b = it["box"]
            cy = b.center().y()
            placed = False
            for ln in lines:
                if abs(cy - ln["cy"]) <= max(12, 0.45 * min(b.height(), ln["h"])):
                    ln["items"].append(it)
                    ln["cy"] = sum(i["box"].center().y() for i in ln["items"]) / len(ln["items"])
                    ln["h"] = max(ln["h"], b.height())
                    placed = True
                    break
            if not placed:
                lines.append({"items": [it], "cy": cy, "h": b.height()})
        blocks = []
        for ln in lines:
            items = sorted(ln["items"], key=lambda i: i["box"].x())
            segs = [[items[0]]]
            for it in items[1:]:
                gap = it["box"].left() - segs[-1][-1]["box"].right()
                # 词间距通常 < 行高的一半；栏间距远大于行高。取 20px 与 1.2 倍行高的较大者
                if split_cols and gap > max(20, int(ln["h"] * 1.2)):
                    segs.append([it])
                else:
                    segs[-1].append(it)
            for seg in segs:
                rect = seg[0]["box"]
                text = ""
                for it in seg:
                    text = _join_text(text, it["text"])
                for it in seg[1:]:
                    rect = rect.united(it["box"])
                blocks.append({"rect": rect, "text": text, "h": ln["h"]})
        return blocks

    # ------------------------------------------------ 翻译：段落级上下文整批请求
    def translate_replace(self, force_retranslate: bool = False):
        if self._translator is None:
            return
        if self._show_translated and not force_retranslate:
            self.show_original()
            return
        if self._translator.busy():
            self._toast_text("上一批翻译还在进行中，请稍候…", 2000)
            return
        blocks = ocr_layout.merge_paragraphs(self._ocr_boxes)
        if not blocks:
            if self._ocr is not None and not self._ocr_done and self._tr_wait < 20:
                self._tr_wait += 1
                self._toast_text("翻译中...", 0)
                self._tr_retry_timer.start(600)
                return
            self._tr_wait = 0
            self._toast_text("未识别到文字", 2500)
            return
        self._tr_wait = 0
        target = self._cfg.get("translate", {}).get("target", "zh-CN")
        tgt_base = {"zh-CN": "zh", "zh-TW": "zh", "en": "en",
                    "ja": "ja", "ko": "ko"}.get(target, "zh")
        translatable = [b for b in blocks if self._block_lang(b["text"]) != tgt_base]
        if not translatable:
            self._toast_text("原文与目标语言相同，无需翻译")
            return
        self._tr_blocks = translatable
        self._tr_results = [None] * len(translatable)
        self._toast_text("翻译中...", 0)
        self._translator.done.connect(self._tr_done, Qt.UniqueConnection)
        self._translator.failed.connect(self._tr_failed, Qt.UniqueConnection)
        self._tr_hooked = True
        self._translator.translate([b["text"] for b in translatable], target, tag=0)

    def _tr_unhook(self):
        if self._translator is None or not getattr(self, "_tr_hooked", False):
            return
        self._tr_hooked = False
        try:
            self._translator.done.disconnect(self._tr_done)
        except Exception:
            pass
        try:
            self._translator.failed.disconnect(self._tr_failed)
        except Exception:
            pass

    def _tr_done(self, texts, tag):
        if tag != 0:
            return
        self._tr_unhook()
        if getattr(self, "_closed", False):
            return
        if not isinstance(texts, list):              # 兼容旧的单串信号
            texts = [texts]
        self._tr_results = [t or "" for t in texts[:len(self._tr_blocks)]]
        while len(self._tr_results) < len(self._tr_blocks):
            self._tr_results.append("")
        self._translated_pix = self._build_replaced(self._tr_blocks, self._tr_results)
        self._sbs_pix = None
        self._side_by_side = False
        self._show_translated = True
        self._sync_text_layer()
        self._apply_pix()
        self._toast_timer.stop()
        self._toast.hide()

    @staticmethod
    def _block_lang(t: str) -> str | None:
        """块语言粗判：纯文字块才判语言（ko/ja/zh），含拉丁字母的混合块返回 None。

        旧版按 CJK 占比 >30% 跳过，会把「Network 错误」这类混合块整体漏翻；
        现在与目标语言比对：混合块需要翻译，只有整块已是目标语言才跳过。
        """
        has_kana = any('ぁ' <= ch <= 'ヿ' for ch in t)    # 平假名 U+3040–309F + 片假名 U+30A0–30FF
        has_hangul = any('가' <= ch <= '힣' for ch in t)
        has_cjk = any('⺀' <= ch <= '鿿' for ch in t)
        has_latin = any(ch.isascii() and ch.isalpha() for ch in t)
        if has_hangul and not (has_latin or has_kana or has_cjk):
            return "ko"
        if has_kana and not has_latin:                     # 假名+汉字 = 纯日文
            return "ja"
        if has_cjk and not has_latin:
            return "zh"
        return None

    def _tr_failed(self, msg, tag):
        if tag != 0:
            return
        self._tr_unhook()
        if getattr(self, "_closed", False):
            return
        self._toast_text(f"翻译失败：{msg}", 3000)

    @staticmethod
    def _border_stats(img: QImage, box: QRect):
        """采样文本框外围背景均值色与颜色标准差（判定纯色底 vs 渐变/复杂图片底）。"""
        xs = [max(0, box.left() - 3), min(img.width() - 1, box.right() + 3)]
        ys = [max(0, box.top() - 3), min(img.height() - 1, box.bottom() + 3)]
        pts = []
        for x in xs:
            for y in range(max(0, box.top()), min(img.height(), box.bottom() + 1), 4):
                c = img.pixelColor(x, y)
                pts.append((c.red(), c.green(), c.blue()))
        for y in ys:
            for x in range(max(0, box.left()), min(img.width(), box.right() + 1), 4):
                c = img.pixelColor(x, y)
                pts.append((c.red(), c.green(), c.blue()))
        if not pts:
            return QColor(Qt.white), 0.0
        arr = np.asarray(pts, dtype=np.float32)
        mean = arr.mean(axis=0)
        std = float(arr.std(axis=0).mean())
        return QColor(int(round(mean[0])), int(round(mean[1])), int(round(mean[2]))), std

    @staticmethod
    def _inpaint_complex_jobs(img: QImage, complex_jobs: list) -> QImage:
        """对渐变/图片背景的文字块运行 cv2.inpaint(INPAINT_TELEA) 抹除原文笔划并还原背景。"""
        if cv2 is None or not complex_jobs:
            return img
        rgb_img = img.convertToFormat(QImage.Format_RGB888)
        h, w = rgb_img.height(), rgb_img.width()
        arr = np.frombuffer(rgb_img.constBits(), dtype=np.uint8).reshape(
            h, rgb_img.bytesPerLine())[:, :w * 3].reshape(h, w, 3).copy()
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        kernel = np.ones((5, 5), np.uint8)
        for rect, bg, _fg, _fit in complex_jobs:
            # 先把 rect 严格裁切在画布内（防止 left/top=-2 导致 numpy 负索引切片为空抛 IndexError！）
            clamped = rect & QRect(0, 0, w, h)
            if clamped.width() < 2 or clamped.height() < 2:
                continue
            x0 = max(0, clamped.left() - 8)
            y0 = max(0, clamped.top() - 8)
            x1 = min(w, clamped.right() + 9)
            y1 = min(h, clamped.bottom() + 9)
            if x1 - x0 < 6 or y1 - y0 < 6:
                continue
            roi = bgr[y0:y1, x0:x1]
            rx0 = max(0, clamped.left() - x0)
            ry0 = max(0, clamped.top() - y0)
            rx1 = min(roi.shape[1], clamped.right() - x0 + 1)
            ry1 = min(roi.shape[0], clamped.bottom() - y0 + 1)
            if rx1 <= rx0 or ry1 <= ry0:
                continue
            sub = roi[ry0:ry1, rx0:rx1].astype(np.float32)
            if sub.size == 0:
                continue
            bg_bgr = np.array([bg.blue(), bg.green(), bg.red()], dtype=np.float32)
            dist = np.linalg.norm(sub - bg_bgr[None, None, :], axis=2)
            if dist.size == 0:
                continue
            thr = max(24.0, float(np.percentile(dist, 55)) * 0.85)
            local_mask = (dist >= thr).astype(np.uint8) * 255
            # 若掩码过满（例如极强对比渐变），退回自适应局部阈值
            if local_mask.mean() > 215:
                gray = cv2.cvtColor(roi[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY)
                blk_sz = max(7, min(31, (min(gray.shape[:2]) // 2) | 1))
                ad = cv2.adaptiveThreshold(
                    gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                    cv2.THRESH_BINARY_INV if bg.lightness() >= 120 else cv2.THRESH_BINARY,
                    blk_sz, 8)
                local_mask = ad
            full_mask = np.zeros(roi.shape[:2], dtype=np.uint8)
            full_mask[ry0:ry1, rx0:rx1] = local_mask
            full_mask = cv2.dilate(full_mask, kernel, iterations=1)
            if full_mask.any():
                bgr[y0:y1, x0:x1] = cv2.inpaint(roi, full_mask, 3, cv2.INPAINT_TELEA)
        out_rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        data = out_rgb.tobytes()
        return QImage(data, w, h, w * 3, QImage.Format_RGB888).copy()

    @staticmethod
    def _expand_rect_safely(rect: QRect, idx: int, all_rects: list,
                            bounds: QRect, h0: int) -> QRect:
        """在不碰撞其他文字块的前提下，向右/向下安全扩展排版空间。

        中译英等场景译文长度常为原文的 1.8~2.5 倍；在空白留白区顺滑扩宽/扩高
        可让绝大多数原本塞不下的译文清晰落框，彻底解决“只翻一部分”的问题。"""
        r = QRect(rect)
        max_r = min(bounds.right(), r.right() + min(260, max(48, int(r.width() * 1.5))))
        max_b = min(bounds.bottom(), r.bottom() + max(16, int(h0 * 1.4)))
        for j, o in enumerate(all_rects):
            if j == idx:
                continue
            # 右侧同水平带障碍
            if o.bottom() >= r.top() and o.top() <= r.bottom() and o.left() > r.right():
                max_r = min(max_r, o.left() - 4)
            # 下方同垂直带障碍
            if o.right() >= r.left() and o.left() <= max_r and o.top() > r.bottom():
                max_b = min(max_b, o.top() - 3)
        if max_r > r.right():
            r.setRight(max_r)
        if max_b > r.bottom():
            r.setBottom(max_b)
        return r & bounds

    def _build_replaced(self, blocks, translations) -> QPixmap:
        pm = self._pix.copy()
        dpr = pm.devicePixelRatio() or 1.0
        pm.setDevicePixelRatio(1.0)   # 画布统一到设备像素坐标（与 OCR 框一致），不受系统缩放干扰
        bounds = QRect(0, 0, pm.width(), pm.height())
        img = pm.toImage().convertToFormat(QImage.Format_RGB32)  # 采样只转一次
        p_probe = QPainter(pm)
        solid_jobs = []
        complex_jobs = []
        all_jobs = []
        tr_layer_boxes = []
        base_rects = [(b["rect"].adjusted(-2, -2, 2, 2) & bounds) for b in blocks]
        for idx, (blk, trans) in enumerate(zip(blocks, translations)):
            # 空/未变的译文：不擦底不重画，原样保留原文像素——绝不因翻译丢内容
            if not trans or trans == blk["text"]:
                continue
            raw_rect = base_rects[idx]
            if raw_rect.width() < 2 or raw_rect.height() < 2:
                continue
            rect = raw_rect
            fit = self._fit_trans(p_probe, trans, rect, blk["h"], min_size=9)
            if fit is None and blk["rect"].height() >= 12:
                # 第 2 步：无碰撞微扩空白区域（特别解决中译英译文变长）
                exp = self._expand_rect_safely(raw_rect, idx, base_rects, bounds, blk["h"])
                fit = self._fit_trans(p_probe, trans, exp, blk["h"], min_size=7)
                if fit is not None:
                    rect = exp
                else:
                    # 第 3 步：自动启用 82% 窄体 + 紧密行距在微扩框内排布，力争 100% 翻译覆盖
                    fit = self._fit_trans(p_probe, trans, exp, blk["h"],
                                          min_size=7, stretch=82, tight=True)
                    if fit is not None:
                        rect = exp
                    else:
                        # 第 4 步（中译英极紧凑框兜底）：自动算最小需高向下微扩至可完整排下，绝不漏翻
                        f_fb = QFont(_tr_family())
                        f_fb.setPixelSize(7)
                        f_fb.setStretch(82)
                        p_probe.setFont(f_fb)
                        fm_fb = p_probe.fontMetrics()
                        fh_fb = fm_fb.height()
                        adv_fb = max(7, fh_fb - 1)
                        w_fb = max(exp.width(), min(bounds.width() - exp.left(), max(80, raw_rect.width() * 2)))
                        lines_fb = self._wrap_lines(trans, f_fb, max(8, w_fb))
                        need_h = (len(lines_fb) - 1) * adv_fb + fh_fb if lines_fb else fh_fb
                        if need_h <= max(exp.height() * 3, 72) and lines_fb:
                            fb_rect = QRect(exp.left(), exp.top(), w_fb,
                                            min(bounds.bottom() - exp.top() + 1, need_h + 2)) & bounds
                            if fb_rect.height() >= need_h:
                                rect = fb_rect
                                fit = (f_fb, lines_fb, adv_fb, fh_fb)
            if fit is None:
                # 兜底尝试原框 7px 最小字号
                fit = self._fit_trans(p_probe, trans, raw_rect, blk["h"], min_size=7)
            if fit is None:
                continue
            bg, bstd = self._border_stats(img, rect)
            fg = self._sample_fg(img, rect, bg)
            use_inpaint = (cv2 is not None and bstd >= 12.0)
            job = (rect, bg, fg, fit, use_inpaint)
            all_jobs.append(job)
            if use_inpaint:
                complex_jobs.append((rect, bg, fg, fit))
            else:
                solid_jobs.append((rect, bg, fg, fit))
            f_tr, lines, advance, fh = fit
            fm_tr = QFontMetrics(f_tr)
            y = rect.top()
            for ln in lines:
                if ln.strip():
                    lw = min(rect.width(), max(8, fm_tr.horizontalAdvance(ln)))
                    tr_layer_boxes.append({
                        "quad": [[rect.left(), y], [rect.left() + lw, y],
                                 [rect.left() + lw, y + fh], [rect.left(), y + fh]],
                        "text": ln,
                        "score": 1.0,
                        "vertical": False,
                    })
                y += advance
        p_probe.end()
        self._tr_layer_boxes = tr_layer_boxes

        if complex_jobs:
            inpainted = self._inpaint_complex_jobs(img, complex_jobs)
            pm = QPixmap.fromImage(inpainted)

        # 两遍绘制：先铺全部纯色背景块、再统一绘制所有译文文字（绝不互相擦字）
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        for rect, bg, _fg, _fit in solid_jobs:
            p.setBrush(QBrush(bg))
            p.drawRect(rect)
        for rect, bg, fg, fit, use_inpaint in all_jobs:
            self._draw_trans_text(p, rect, fg, fit, halo=bg if use_inpaint else None)
        p.end()
        pm.setDevicePixelRatio(dpr)   # 恢复 DPR，贴图显示尺寸不变
        return pm

    def _fit_trans(self, p: QPainter, trans: str, rect: QRect, h0: int,
                   min_size: int = 8, stretch: int = 100, tight: bool = False):
        """译文排版预算：按 (行数-1)*advance + fh 核验总高度，支持窄体与紧距排布。"""
        w = max(8, rect.width())
        size = max(min_size, int(round(h0 * 0.80)))
        while True:
            f = QFont(_tr_family())
            f.setPixelSize(size)
            if stretch != 100:
                f.setStretch(stretch)
            p.setFont(f)
            fm = p.fontMetrics()
            fh = fm.height()
            advance = max(size, fh - 1) if tight else (fh + max(1, size // 8))
            lines = self._wrap_lines(trans, f, w)
            total_h = (len(lines) - 1) * advance + fh if lines else 0
            if total_h <= rect.height():
                return (f, lines, advance, fh)
            if size <= min_size:
                return None
            size -= 1

    def _draw_trans_text(self, p: QPainter, rect: QRect, fg: QColor, fit, halo: QColor = None):
        """逐行显式排版绘制；在复杂图片背景（inpaint 模式）上叠加轻微反色光晕提升对比度。"""
        f, lines, advance, fh = fit
        p.setFont(f)
        p.setClipRect(rect)
        w = max(8, rect.width())
        y = rect.top()
        halo_pen = None
        if halo is not None:
            hc = QColor(halo)
            hc.setAlpha(125)
            halo_pen = QPen(hc, 1)
        fg_pen = QPen(fg, 1)
        for ln in lines:
            if halo_pen is not None:
                p.setPen(halo_pen)
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    p.drawText(QRect(rect.left() + dx, y + dy, w, fh),
                               Qt.AlignLeft | Qt.AlignTop, ln)
            p.setPen(fg_pen)
            p.drawText(QRect(rect.left(), y, w, fh),
                       Qt.AlignLeft | Qt.AlignTop, ln)
            y += advance
        p.setClipping(False)

    @staticmethod
    def _wrap_lines(text: str, font: QFont, w: int) -> list:
        """与 TextWordWrap 同款断行规则（QTextLayout），返回每行字符串。"""
        tl = QTextLayout(text, font)
        opt = tl.textOption()
        opt.setWrapMode(QTextOption.WrapMode.WordWrap)
        tl.setTextOption(opt)
        out = []
        tl.beginLayout()
        while True:
            ln = tl.createLine()
            if not ln.isValid():
                break
            ln.setLineWidth(w)
            out.append(text[ln.textStart():ln.textStart() + ln.textLength()])
        tl.endLayout()
        return out

    @staticmethod
    def _sample_bg(img: QImage, box: QRect) -> QColor:
        xs = [max(0, box.left() - 3), min(img.width() - 1, box.right() + 3)]
        ys = [max(0, box.top() - 3), min(img.height() - 1, box.bottom() + 3)]
        rs = gs = bs = n = 0
        for x in xs:
            for y in range(max(0, box.top()), min(img.height(), box.bottom() + 1), 4):
                c = img.pixelColor(x, y)
                rs += c.red(); gs += c.green(); bs += c.blue(); n += 1
        for y in ys:
            for x in range(max(0, box.left()), min(img.width(), box.right() + 1), 4):
                c = img.pixelColor(x, y)
                rs += c.red(); gs += c.green(); bs += c.blue(); n += 1
        if n == 0:
            return QColor(Qt.white)
        return QColor(rs // n, gs // n, bs // n)

    @staticmethod
    def _sample_fg(img: QImage, box: QRect, bg: QColor) -> QColor:
        """按相对背景的最大亮度对比度采样前景色：精准区分白字/浅字与深字（含中亮渐变底）。"""
        bg_lum = bg.lightness()
        darkest, min_lum = QColor(23, 26, 33), 255
        brightest, max_lum = QColor(255, 255, 255), 0
        x0, x1 = max(0, box.left()), min(img.width() - 1, box.right())
        y0, y1 = max(0, box.top()), min(img.height() - 1, box.bottom())
        for y in range(y0, y1 + 1, 2):
            for x in range(x0, x1 + 1, 2):
                c = img.pixelColor(x, y)
                lum = c.lightness()
                if lum < min_lum:
                    min_lum, darkest = lum, c
                if lum > max_lum:
                    max_lum, brightest = lum, c
        diff_bright = max_lum - bg_lum
        diff_dark = bg_lum - min_lum
        if diff_bright > diff_dark + 12 or bg_lum < 110:
            return QColor(Qt.white) if (255 - bg_lum >= diff_bright and max_lum > 200) else brightest
        return darkest if diff_dark >= 80 else QColor(23, 26, 33)

    def show_original(self):
        self._show_translated = False
        self._side_by_side = False
        self._peeking_orig = False
        self._sync_text_layer()
        self._apply_pix()

    def show_translated(self):
        if self._translated_pix:
            self._show_translated = True
            self._side_by_side = False
            self._peeking_orig = False
            self._sync_text_layer()
            self._apply_pix()

    def show_side_by_side(self):
        """左右对照模式：左侧原图 + 2px 主题分割线 + 右侧译文图。"""
        if not self._translated_pix:
            return
        if self._sbs_pix is None:
            dpr = self._pix.devicePixelRatio() or 1.0
            a = self._pix.copy()
            b = self._translated_pix.copy()
            a.setDevicePixelRatio(1.0)
            b.setDevicePixelRatio(1.0)
            w, h = a.width(), max(a.height(), b.height())
            comb = QPixmap(w * 2 + 2, h)
            comb.fill(QColor(self._t["border_strong"]))
            p = QPainter(comb)
            p.drawPixmap(0, 0, a)
            p.drawPixmap(w + 2, 0, b)
            p.end()
            comb.setDevicePixelRatio(dpr)
            self._sbs_pix = comb
        self._side_by_side = True
        self._show_translated = True
        self._peeking_orig = False
        self._sync_text_layer()
        self._apply_pix()

    def _switch_target_lang(self, lang_code: str):
        self._cfg.setdefault("translate", {})["target"] = lang_code
        import config
        config.save(self._cfg)
        self.translate_replace(force_retranslate=True)

    # ------------------------------------------------ 右键菜单
    def contextMenuEvent(self, e):
        t = self._t
        ic_col = t["text2"]
        menu = QMenu(self)
        menu.setStyleSheet(theme.menu_qss(t))
        if self._side_by_side:
            menu.addAction(icon("nav_look", ic_col, 16, 1.5), "仅显示原文", self.show_original)
            menu.addAction(icon("nav_tr", ic_col, 16, 1.5), "仅显示译文", self.show_translated)
        elif self._show_translated:
            menu.addAction(icon("nav_look", ic_col, 16, 1.5), "显示原文（或按住 Space 预览）",
                           self.show_original)
            menu.addAction(icon("split", ic_col, 16, 1.5), "左右对照", self.show_side_by_side)
        else:
            menu.addAction(icon("nav_tr", ic_col, 16, 1.5), "翻译（替换原图）",
                           lambda: self.translate_replace(False))
            if self._translated_pix:
                menu.addAction("显示译文", self.show_translated)
                menu.addAction(icon("split", ic_col, 16, 1.5), "左右对照", self.show_side_by_side)

        # 快速切换目标语言并翻译
        if self._translator is not None:
            lang_menu = menu.addMenu("目标语言")
            lang_menu.setStyleSheet(theme.menu_qss(t))
            cur_tgt = self._cfg.get("translate", {}).get("target", "zh-CN")
            for code, label in (("zh-CN", "简体中文"), ("zh-TW", "繁體中文"),
                                ("en", "English"), ("ja", "日本語"), ("ko", "한국어")):
                act = lang_menu.addAction(("✓ " if code == cur_tgt else "   ") + label)
                act.triggered.connect(lambda _=False, c=code: self._switch_target_lang(c))

        menu.addSeparator()
        if self._text_layer.has_selection():
            menu.addAction(icon("copy", ic_col, 16, 1.5), "复制选中文字", self._copy_selection)
        if self._ocr_boxes:
            menu.addAction(icon("ocr", ic_col, 16, 1.5), "复制全部（自然段）",
                           lambda: self._copy_formatted("paragraph"))
            copy_fmt = menu.addMenu("按格式复制文字")
            copy_fmt.setStyleSheet(theme.menu_qss(t))
            copy_fmt.addAction("代码缩进格式", lambda: self._copy_formatted("code"))
            copy_fmt.addAction("表格 TSV（粘贴进 Excel）", lambda: self._copy_formatted("table"))
            copy_fmt.addAction("原样逐行", lambda: self._copy_formatted("lines"))
            menu.addAction(icon("search", ic_col, 16, 1.5), "查找文字 (Ctrl+F)", self._open_search)

        # 二维码快捷项（按需检测一次）
        if self._qrs is None:
            try:
                import ocr
                self._qrs = ocr.detect_qrcodes_pixmap(self._pix)
            except Exception:
                self._qrs = []
        if self._qrs:
            qr_txt = self._qrs[0]["text"]
            menu.addSeparator()
            menu.addAction(icon("qrcode", ic_col, 16, 1.5), "复制二维码内容",
                           lambda txt=qr_txt: QApplication.clipboard().setText(txt))
            if qr_txt.lower().startswith(("http://", "https://")):
                menu.addAction("打开二维码链接",
                               lambda txt=qr_txt: QDesktopServices.openUrl(QUrl(txt)))

        menu.addSeparator()
        menu.addAction(icon("copy", ic_col, 16, 1.5), "复制贴图",
                       lambda: clipimg.copy_image(self._current_pix()))
        menu.addAction(icon("save", ic_col, 16, 1.5), "保存", self._save)
        zoom = menu.addMenu("缩放")
        zoom.setStyleSheet(theme.menu_qss(t))
        for pct in (50, 75, 100, 150, 200):
            zoom.addAction(f"{pct}%", lambda p=pct: self._set_zoom(p / 100))
        op = menu.addMenu("透明度")
        op.setStyleSheet(theme.menu_qss(t))
        for pct in (30, 50, 70, 100):
            op.addAction(f"{pct}%", lambda p=pct: self.setWindowOpacity(p / 100))
        menu.addSeparator()
        menu.addAction(icon("close", ic_col, 16, 1.5), "关闭贴图", self.close_me)
        menu.addAction("关闭所有贴图", PinWindow.close_all)
        menu.exec(e.globalPos())

    def _copy_formatted(self, mode: str):
        text = ocr_layout.format_text(self._ocr_boxes, mode)
        if text:
            QApplication.clipboard().setText(text)
            self._toast_text("已复制文字")

    def _copy_all_text(self):
        self._copy_formatted("paragraph")

    def _save(self):
        import os
        import time
        d = os.path.join(os.path.expanduser("~"), "Pictures", "SnapPin")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "pin_" + time.strftime("%Y%m%d_%H%M%S") + ".png")
        self._current_pix().save(path, "PNG")
        self._toast_text(f"已保存 {path}")

    def _set_zoom(self, s):
        self._scale = s
        self._apply_pix()

    # ------------------------------------------------ 生命周期
    def _cleanup_on_close(self):
        """关闭贴图前解绑全部共享信号与定时器，杜绝窗口销毁后的野回调崩溃。"""
        self._closed = True
        for attr in ("_toast_timer", "_hover_hint_timer", "_auto_ocr_timer", "_tr_retry_timer"):
            t = getattr(self, attr, None)
            if t is not None:
                t.stop()
        self._unhook(self._auto_ocr_done, self._auto_ocr_failed)
        self._unhook(self._region_ocr_done, self._auto_ocr_failed)
        self._tr_unhook()
        self._inline_tr_unhook()

    def close_me(self):
        self._cleanup_on_close()
        self.deleteLater()
        if self in PinWindow.instances:
            PinWindow.instances.remove(self)

    def closeEvent(self, ev):
        self._cleanup_on_close()
        if self in PinWindow.instances:
            PinWindow.instances.remove(self)
        super().closeEvent(ev)

    # ------------------------------------------------ 绘制：在 BoxLayer 上
    def paint_boxes(self, layer):
        """只画贴图外框；OCR 文字块与选中高亮由 PixPin 文字图层绘制。"""
        p = QPainter(layer)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = layer.width(), layer.height()
        p.setPen(QPen(QColor(self._t["accent"]), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(0, 0, w - 1, h - 1)

    # ------------------------------------------------ 类操作
    @classmethod
    def close_all(cls):
        for w in list(cls.instances):
            w.close_me()

    @classmethod
    def toggle_visible(cls):
        vis = [w for w in cls.instances if w.isVisible()]
        if vis:
            for w in cls.instances:
                w.hide()
        else:
            for w in cls.instances:
                w.show()


if __name__ == "__main__":
    # 离屏自测：QT_QPA_PLATFORM=offscreen python pinwin.py
    # 翻译替换：像素字号严格适配不越界 + DPR 保存/恢复（贴图显示尺寸不变）
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import sys

    import config
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)

    def _make_pix(dpr=1.0):
        pix = QPixmap(300, 120)
        pix.fill(Qt.white)
        pix.setDevicePixelRatio(dpr)
        p = QPainter(pix)
        p.setPen(QPen(Qt.black, 1))
        p.setFont(QFont("Microsoft YaHei", 10))
        p.drawText(QRect(20, 20, 260, 20), Qt.AlignLeft | Qt.AlignVCenter, "The quick brown fox")
        p.drawText(QRect(20, 60, 260, 20), Qt.AlignLeft | Qt.AlignVCenter, "Second line here")
        p.end()
        return pix

    blocks = [{"rect": QRect(20, 20, 260, 22), "text": "The quick brown fox", "h": 20},
              {"rect": QRect(20, 60, 260, 22), "text": "Second line here", "h": 20}]

    for dpr in (1.0, 2.0):
        pw = PinWindow(_make_pix(dpr), QPoint(30, 30), config.load(), None, None)
        out = pw._build_replaced(blocks, ["你好，世界。这是一段中文翻译。",
                                          "第二行也翻译成中文。"])
        assert out.width() == 300 and out.height() == 120, "设备像素尺寸不应改变"
        assert (out.devicePixelRatio() or 1.0) == dpr, "DPR 应原样恢复"
        pw.close_me()
    print("pinwin 自测: 翻译字号/DPR OK，继续译文行距硬保证…")

    # ---- 译文行距硬保证：逐行显式排版后墨迹带之间必有间隙（换机重叠的回归）
    # 机器上字体解析各不相同，这里直接校验渲染结果的墨迹几何：
    # 多行译文的相邻墨迹带之间必须至少有 1px 空隙，行带相接/合并即失败。
    def _ink_gaps(img, box):
        bands, cur = [], None
        for y in range(box.top(), box.bottom() + 1):
            ink = any(img.pixelColor(x, y).lightness() < 200
                      for x in range(box.left(), box.right() + 1))
            if ink and cur is None:
                cur = [y, y]
            elif ink:
                cur[1] = y
            elif cur is not None:
                bands.append(tuple(cur))
                cur = None
        if cur is not None:
            bands.append(tuple(cur))
        return [bands[i + 1][0] - bands[i][1] - 1 for i in range(len(bands) - 1)]

    pw = PinWindow(_make_pix(1.0), QPoint(30, 30), config.load(), None, None)
    # 窄块 + 长译文 → 多行换行；块高足够 → 至少两行
    dense_blocks = [{"rect": QRect(20, 20, 120, 44), "text": "Original", "h": 44}]
    out = pw._build_replaced(dense_blocks,
                             ["这是一段比较长的中文翻译需要换行才能放下测试行距"])
    out.setDevicePixelRatio(1.0)
    gaps = _ink_gaps(out.toImage(), QRect(18, 18, 124, 48))
    assert len(gaps) >= 1, f"窄块长译文应换出多行，实际墨迹带 {gaps}"
    assert min(gaps) >= 1, f"译文行带相接/重叠: {gaps}"
    print(f"pinwin 自测: 译文行距硬保证 OK（行带间隙 {gaps}），继续两遍绘制回归…")

    # ---- 两遍绘制回归：紧凑双块（下块底色矩形会盖住上块译文尾部）不再互相擦字
    # 构造：A 块高、译文换出 4 行，末行墨迹压进 B 块的深红底色矩形。
    # A 原文黑色 → 译文近黑(max<100)；B 红底白字 → 填充红(max=150)、译文白(max=255)。
    # 旧的单块顺序下 B 的红色矩形会擦掉 A 的末行墨迹，近黑像素消失即回归失败。
    pix2 = QPixmap(300, 160)
    pix2.fill(Qt.white)
    p2 = QPainter(pix2)
    p2.setPen(QPen(Qt.black, 1))
    p2.setFont(QFont("Microsoft YaHei", 10))
    p2.drawText(QRect(20, 40, 120, 20), Qt.AlignLeft | Qt.AlignVCenter, "First line text")
    p2.fillRect(15, 60, 135, 30, QColor(150, 30, 30))
    p2.setPen(QPen(Qt.white, 1))
    p2.drawText(QRect(20, 66, 120, 12), Qt.AlignLeft | Qt.AlignVCenter, "Second line")
    p2.end()
    pw2 = PinWindow(pix2, QPoint(30, 30), config.load(), None, None)
    tight = [{"rect": QRect(20, 18, 120, 72), "text": "First line text", "h": 72},
             {"rect": QRect(20, 64, 120, 16), "text": "Second line", "h": 16}]
    out2 = pw2._build_replaced(
        tight,
        ["这是一段比较长的中文翻译需要换行显示完整测试多行排列效果",
         "第二行译文"])
    out2.setDevicePixelRatio(1.0)
    img2 = out2.toImage()
    tail = [img2.pixelColor(x, y) for x in range(20, 115) for y in range(71, 80)]
    assert any(max(c.red(), c.green(), c.blue()) < 100 for c in tail), \
        "下块铺底色不应擦掉上块译文（两遍绘制回归失败）"
    pw2.close_me()
    print("pinwin 自测: 两遍绘制 OK，继续翻译守卫与译文选字…")

    # ---- 翻译不丢内容回归：放不下的译文整块保留原文；译文=原文不动像素
    pw_t = PinWindow(_make_pix(1.0), QPoint(30, 30), config.load(), None, None)
    # 极矮块 + 必换行的超长译文：任何字号都放不下 → 原文必须原样保留
    tiny = [{"rect": QRect(20, 60, 260, 10), "text": "Second line here", "h": 10}]
    out_t = pw_t._build_replaced(
        tiny, ["这是一段长得根本放不下必须要换行好几行的超长译文必须整块保留原文不能擦掉原来的任何内容"])
    out_t.setDevicePixelRatio(1.0)
    it = out_t.toImage()
    orig = _make_pix(1.0).toImage()
    dark_before = sum(1 for x in range(22, 278) for y in range(62, 76)
                      if orig.pixelColor(x, y).lightness() < 128)
    dark_after = sum(1 for x in range(22, 278) for y in range(62, 76)
                     if it.pixelColor(x, y).lightness() < 128)
    assert dark_before > 0 and dark_after == dark_before, \
        f"放不下的译文必须保留原文墨迹: {dark_before} -> {dark_after}"
    # 译文与原文相同：不擦不画（混合语块引擎原样返回时不丢像素）
    out_e = pw_t._build_replaced(tiny, ["Second line here"])
    out_e.setDevicePixelRatio(1.0)
    assert out_e.toImage() == orig, "译文=原文时输出必须与原图逐像素一致"
    pw_t.close_me()
    print("pinwin 自测: 翻译不丢内容 OK，继续翻译守卫与译文选字…")

    # ---- 翻译守卫：OCR 未完成不静默失败(自动重试)；在途请求去重
    from PySide6.QtCore import QObject, Signal as _Signal

    class _FakeOcr:
        def __init__(self, busy=True):
            self._b = busy

        def busy(self):
            return self._b

    class _FakeTr(QObject):
        done = _Signal(list, int)
        failed = _Signal(str, int)

        def __init__(self, busy=False):
            super().__init__()
            self._b = busy
            self.calls = []

        def busy(self):
            return self._b

        def translate(self, texts, target, source="auto", tag=0):
            self.calls.append(list(texts))

    pw = PinWindow(_make_pix(1.0), QPoint(30, 30), config.load(), None, None)
    tr = _FakeTr()
    pw._translator = tr

    tr._b = True                                   # 上一批还在途 → 不重复发请求
    pw.translate_replace()
    assert tr.calls == [], "在途翻译时再点不应重复发请求"

    tr._b = False
    pw._ocr = _FakeOcr(busy=True)                  # 自动取字还在跑 → 等待重试，不报无文字
    pw.translate_replace()
    assert tr.calls == [], "OCR 进行中不应发请求"
    assert pw._toast.text() == "翻译中...", pw._toast.text()
    assert pw._tr_wait == 1, pw._tr_wait

    pw._ocr = _FakeOcr(busy=False)
    pw._ocr_done = True                            # 取字已出结果但没识别到文字
    pw._tr_wait = 0
    pw.translate_replace()
    assert tr.calls == [], "无文字时不应发请求"
    assert pw._toast.text() == "未识别到文字", pw._toast.text()

    pw._ocr_done = False                           # 取字完成（模拟 OCR 回来）
    pw._set_boxes([QRect(20, 20, 260, 22)], ["The quick brown fox"])
    pw.translate_replace()
    assert tr.calls == [["The quick brown fox"]], f"应发起翻译: {tr.calls}"
    assert pw._tr_wait == 0, "正常路径应清零等待计数"

    # 提示只显示「翻译中...」，翻译完成后消失（不弹统计文案）
    pw._toast_text("翻译中...", 0)
    assert not pw._toast.isHidden() and pw._toast.text() == "翻译中..."
    pw._tr_done(["你好，世界。"], 0)
    assert pw._toast.isHidden(), "翻译完成后提示应消失"
    assert pw._show_translated and pw._translated_pix is not None

    # ---- 译文模式下选字高亮必须可见（此前直接 return，看起来选字失效）
    pw._translated_pix = pw._build_replaced(
        [{"rect": QRect(20, 20, 260, 22), "text": "The quick brown fox", "h": 20}],
        ["你好，世界。"])
    pw._show_translated = True
    # PixPin 文字图层：选中态是字符区间，高亮由 QGraphicsItem 自己绘制
    pw._set_boxes([QRect(20, 20, 260, 22)], ["The quick brown fox"])
    item = pw._text_layer.items[0]
    item.set_selection(4, 8)
    assert item.selected_text() == "quick", item.selected_text()
    canvas = QImage(max(1, int(pw._scene.width())),
                    max(1, int(pw._scene.height())), QImage.Format_ARGB32)
    canvas.fill(Qt.transparent)
    pp = QPainter(canvas)
    pw._scene.render(pp)
    pp.end()
    assert canvas.pixelColor(100, 28).alpha() > 0, "译文模式下选中字符应有高亮"
    pw.close_me()
    print("pinwin 自测: 翻译/选字 OK，继续双击禁用与双击 Esc 关闭…")

    # ---- 双击=复制不关闭（防误触）；关闭只走双击 Esc
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QKeyEvent, QMouseEvent

    pw2 = PinWindow(_make_pix(1.0), QPoint(30, 30), config.load(), None, None)
    dbl = QMouseEvent(QEvent.MouseButtonDblClick, QPointF(50, 50), QPointF(80, 80),
                      Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    pw2.mouseDoubleClickEvent(dbl)
    assert pw2 in PinWindow.instances, "双击不得关闭贴图"
    # Qt 侧的读取依赖 WM_CLIPBOARDUPDATE 刷新，自测没有真实消息泵，
    # mimeData() 会停在旧缓存（真实运行有 app.exec，不受影响）——
    # 这里直接验证系统剪贴板落下了 CF_DIB/CF_DIBV5。
    import ctypes as _ct
    _u = _ct.windll.user32
    _u.OpenClipboard(None)
    _formats, _f = set(), 0
    while True:
        _f = _u.EnumClipboardFormats(_f)
        if not _f:
            break
        _formats.add(_f)
    _u.CloseClipboard()
    assert {8, 17} <= _formats, f"双击应复制贴图，剪贴板格式={sorted(_formats)}"

    esc = lambda: pw2.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape,
                                              Qt.NoModifier))
    esc()                                          # 第一击：仅提示
    assert pw2 in PinWindow.instances, "单击 Esc 不得关闭贴图"
    esc()                                          # 第二击（0.6s 窗口内）：关闭
    assert pw2 not in PinWindow.instances, "双击 Esc 应关闭贴图"

    pw3 = PinWindow(_make_pix(1.0), QPoint(30, 30), config.load(), None, None)
    pw3._set_boxes([QRect(20, 20, 260, 22)], ["Hello world"])
    pw3._text_layer.begin_selection(QPointF(25, 30))
    pw3._text_layer.drag_selection(QPointF(200, 30))
    pw3._text_layer.end_selection()
    assert pw3._text_layer.has_selection(), "应已选中文字"
    pw3.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert not pw3._text_layer.has_selection() and pw3 in PinWindow.instances, \
        "有选字时 Esc 应先清选字"
    pw3.close_me()

    # ---- 文字图层跨块流式选择（PixPin 字符区间语义）
    pw4 = PinWindow(_make_pix(1.0), QPoint(30, 30), config.load(), None, None)
    pw4._set_boxes([QRect(20, 20, 260, 22), QRect(20, 60, 260, 22)],
                   ["The quick brown fox", "Second line here"])
    tl = pw4._text_layer
    assert len(tl.items) == 2, len(tl.items)
    tl.begin_selection(QPointF(100, 31))          # 第一行中部
    tl.drag_selection(QPointF(150, 71))           # 第二行中部
    ranges = tl.selection_ranges()
    assert len(ranges) == 2, ranges
    assert ranges[0][2] == 18, f"第一行应从锚点延伸到行尾: {ranges[0]}"
    assert ranges[1][1] == 0, f"第二行必须从首字开始: {ranges[1]}"
    assert ranges[1][2] < 15, f"当前列之后的字符不应选中: {ranges[1]}"
    tl.end_selection()
    # 反向：从第二行划回第一行
    tl.clear_selection()
    tl.begin_selection(QPointF(150, 71))
    tl.drag_selection(QPointF(100, 31))
    r2 = tl.selection_ranges()
    assert len(r2) == 2 and r2[1][1] == 0, r2
    # 同行只波及一块
    tl.clear_selection()
    tl.begin_selection(QPointF(30, 31))
    tl.drag_selection(QPointF(120, 31))
    assert len(tl.selection_ranges()) == 1, tl.selection_ranges()
    # 原地按下：只选 1 个字符（字符区间语义，不是整块）
    tl.clear_selection()
    tl.begin_selection(QPointF(30, 31))
    assert tl.selection_count() == 1, tl.selection_count()
    # 复制：字符区间回收文本
    assert tl.selection_text(), tl.selection_text()
    # ---- _TextLayerView 滚轮缩放 & Ctrl+滚轮调透明度回归（日志 86 次 AttributeError 根治）
    from PySide6.QtGui import QWheelEvent
    s0 = pw4._scale
    we = QWheelEvent(QPointF(50, 50), QPointF(80, 80), QPoint(0, 0), QPoint(0, 120),
                     Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    pw4._view.wheelEvent(we)
    assert pw4._scale > s0, f"滚轮向上应放大贴图: {s0} -> {pw4._scale}"
    pw4.setWindowOpacity(1.0)
    we_op = QWheelEvent(QPointF(50, 50), QPointF(80, 80), QPoint(0, 0), QPoint(0, -120),
                        Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
    pw4._view.wheelEvent(we_op)
    assert pw4.windowOpacity() < 1.0, f"Ctrl+滚轮应调低透明度: {pw4.windowOpacity()}"
    # ---- 高 DPI 局部 OCR 框选坐标换算
    pw_dpi = PinWindow(_make_pix(2.0), QPoint(30, 30), config.load(), None, None)
    pw_dpi._scale = 1.0
    orig_r = pw_dpi._to_orig_rect(QRect(MARGIN + 10, MARGIN + 20, 50, 30))
    assert orig_r == QRect(20, 40, 100, 60), f"2x DPR 下局部框应乘回 DPR: {orig_r}"
    pw_dpi.close_me()

    # ---- 新特性回归：段落级翻译 + 渐变背景 cv2.inpaint + 译文层可选 + 划词胶囊 + Space 对照 + 左右对照 + Ctrl+F
    from PySide6.QtGui import QLinearGradient
    grad_pix = QPixmap(320, 140)
    pg = QPainter(grad_pix)
    lg = QLinearGradient(0, 0, 320, 140)
    lg.setColorAt(0.0, QColor("#1E3A8A"))
    lg.setColorAt(1.0, QColor("#0EA5E9"))
    pg.fillRect(0, 0, 320, 140, lg)
    pg.setPen(QPen(Qt.white, 1))
    pg.setFont(QFont("Microsoft YaHei", 11))
    pg.drawText(QRect(20, 24, 280, 22), Qt.AlignLeft | Qt.AlignVCenter, "Gradient background line one")
    pg.drawText(QRect(20, 48, 280, 22), Qt.AlignLeft | Qt.AlignVCenter, "continues seamlessly here.")
    pg.end()
    tr5 = _FakeTr()
    pw5 = PinWindow(grad_pix, QPoint(30, 30), config.load(), None, tr5)
    pw5._set_boxes([QRect(20, 24, 280, 22), QRect(20, 48, 280, 22)],
                   ["Gradient background line one", "continues seamlessly here."])
    pw5.translate_replace()
    assert len(tr5.calls) == 1 and len(tr5.calls[0]) == 1, \
        f"相邻两行正文应合并为 1 个自然段整体送翻: {tr5.calls}"
    pw5._tr_done(["渐变背景第一行译文在这里无缝衔接。"], 0)
    assert pw5._show_translated and len(pw5._tr_layer_boxes) >= 1, "译文图层应可划选"
    assert "渐变背景" in pw5._text_layer.items[0].text, "译文模式下文字图层应切换为译文"
    # 按住 Space 临时预览原文，松开恢复译文
    pw5.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier))
    assert pw5._peeking_orig and pw5._current_pix() is pw5._pix
    pw5.keyReleaseEvent(QKeyEvent(QEvent.KeyRelease, Qt.Key_Space, Qt.NoModifier))
    assert not pw5._peeking_orig and pw5._current_pix() is pw5._translated_pix
    # 左右对照
    pw5.show_side_by_side()
    assert pw5._side_by_side and pw5._current_pix().width() == grad_pix.width() * 2 + 2
    pw5.show_translated()
    # Ctrl+F 搜索高亮 + Esc 优先关闭搜索条
    pw5._open_search()
    pw5._search_edit.setText("渐变")
    assert len(pw5._search_matches) >= 1 and pw5._search_count.text().startswith("1/")
    pw5.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert pw5._search_bar.isHidden() and pw5 in PinWindow.instances
    # 划词悬浮胶囊 + 独立目标语言下拉框（不影响全局设置）+ 译文划词 IBeam 指针 + 边缘块 inpaint 不崩溃
    pw5._text_layer.items[0].set_selection(0, 3)
    pw5._after_select()
    assert not pw5._sel_capsule.isHidden()
    orig_tgt = pw5._cfg["translate"]["target"]
    pw5._capsule_translate()
    assert not pw5._inline_pop.isHidden()
    assert pw5._inline_text.cursor().shape() == Qt.IBeamCursor
    assert pw5._inline_pop.cursor().shape() == Qt.ArrowCursor
    pw5._inline_lang_cb.setCurrentIndex(3)        # 临时切日语
    assert pw5._inline_target == "ja" and pw5._cfg["translate"]["target"] == orig_tgt
    # 贴边块（left=0, top=0）在渐变背景走 inpaint 不得抛 IndexError
    edge_blk = [{"rect": QRect(0, 0, 180, 22), "text": "Edge text", "h": 20}]
    out_edge = pw5._build_replaced(edge_blk, ["贴边文字翻译测试"])
    assert out_edge.width() == grad_pix.width()
    # 移入贴图划词提示
    pw5._text_layer.clear_selection()
    pw5._inline_pop.hide()
    pw5._maybe_show_hover_hint()
    assert not pw5._hover_hint.isHidden()
    # 中译英（译文膨胀 2~2.5 倍）紧凑菜单 100% 全部译出回归
    zh_pix = QPixmap(420, 180)
    zh_pix.fill(Qt.white)
    pzh = QPainter(zh_pix)
    pzh.setPen(Qt.black)
    pzh.setFont(QFont("Microsoft YaHei", 10))
    zh_samples = [
        (QRect(16, 16, 68, 18), "通用设置", "General Settings"),
        (QRect(16, 46, 86, 18), "开机自动启动", "Launch at System Startup"),
        (QRect(16, 76, 86, 18), "自动保存截图", "Automatically Save Screenshots"),
        (QRect(16, 106, 72, 18), "局域网同步", "Local Network Sync"),
    ]
    for r0, zt, _et in zh_samples:
        pzh.drawText(r0, Qt.AlignLeft | Qt.AlignVCenter, zt)
    pzh.end()
    pw_ze = PinWindow(zh_pix, QPoint(30, 30), config.load(), None, None)
    ze_blocks = [{"rect": r0, "text": zt, "h": 18} for r0, zt, _et in zh_samples]
    pw_ze._build_replaced(ze_blocks, [et for _, _, et in zh_samples])
    got_tr_texts = " ".join(b["text"] for b in pw_ze._tr_layer_boxes)
    for _, _, et in zh_samples:
        assert et.split()[0] in got_tr_texts, f"中译英不得漏翻 {et!r}，实际译文层: {got_tr_texts!r}"
    pw_ze.close_me()
    pw5.close_me()
    pw4.close_me()
    print("pinwin 自测通过: 段落级翻译/渐变背景inpaint/译文层选字/划词胶囊/Space对照/"
          "左右对照/Ctrl+F搜索/滚轮缩放与透明度/高DPI局部OCR/双击禁用/双击Esc关闭 全部 OK")
