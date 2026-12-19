"""生成 README 最新界面截图 — python tools/make_readme_shots.py（真平台，非 offscreen）

不拍用户真实桌面：截图层的背景用合成的假桌面图像替换；绝不修改用户的 config.json。
产出 docs/img/：
  capture.png / pin_ocr.png / pin_translate.png /
  clip_history.png / settings.png / longshot.png / gif_record.png
"""
import copy
import hashlib
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from PySide6.QtCore import QBuffer, QEventLoop, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QLinearGradient,
                           QPainter, QPixmap)
from PySide6.QtWidgets import QApplication

OUT = os.path.join(ROOT, "docs", "img")
os.makedirs(OUT, exist_ok=True)

app = QApplication.instance() or QApplication(sys.argv)

import config
config.save = lambda c: None          # 截图期间严禁覆写用户真实配置

from clip import ClipMonitor, ClipStore
from pwman import PasswordStore

BASE_CFG = copy.deepcopy(config.DEFAULTS)
BASE_CFG["system"]["theme"] = "light"
BASE_CFG["capture"]["show_hint"] = True
BASE_CFG["capture"]["autosave"] = False
BASE_CFG["translate"]["engine"] = "online"
BASE_CFG["translate"]["target"] = "zh"

TMP = tempfile.mkdtemp(prefix="snappin_shots_")


def save(img_or_pix, name):
    path = os.path.join(OUT, name)
    img_or_pix.save(path)
    print(f"  saved {name:20s} ({os.path.getsize(path) // 1024:4d} KB)")


def wait_until(fn, timeout_ms=30000, what=""):
    loop = QEventLoop()
    state = {"ok": False}

    def _poll():
        if fn():
            state["ok"] = True
            loop.quit()

    t = QTimer()
    t.setSingleShot(True)
    t.timeout.connect(loop.quit)
    poll = QTimer()
    poll.setInterval(120)
    poll.timeout.connect(_poll)
    poll.start()
    t.start(timeout_ms)
    _poll()
    if not state["ok"]:
        loop.exec()
    poll.stop()
    if not state["ok"] and not fn():
        print(f"  [warn] 等待超时: {what}")
    return state["ok"]


# ================================================================ 假桌面
def fake_desktop(w=1280, h=800) -> QImage:
    img = QImage(w, h, QImage.Format_ARGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    g = QLinearGradient(0, 0, w, h)
    g.setColorAt(0, QColor("#1E293B"))
    g.setColorAt(0.55, QColor("#0F172A"))
    g.setColorAt(1, QColor("#1E1B4B"))
    p.fillRect(0, 0, w, h, QBrush(g))

    def window(x, y, ww, hh, title):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 95))
        p.drawRoundedRect(x + 4, y + 8, ww, hh, 12, 12)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(x, y, ww, hh, 12, 12)
        p.setBrush(QColor("#F5F6F8"))
        p.drawRoundedRect(x, y, ww, 36, 12, 12)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRect(x, y + 26, ww, 10)
        for i, c in enumerate(("#FF5F57", "#FEBC2E", "#28C840")):
            p.setBrush(QColor(c))
            p.drawEllipse(x + 14 + i * 20, y + 12, 11, 11)
        p.setFont(QFont("Microsoft YaHei UI", 9))
        p.setPen(QColor("#4E5969"))
        p.drawText(QRect(x + 84, y, ww - 100, 36), Qt.AlignVCenter | Qt.AlignLeft, title)

    # 假编辑器窗口（左侧）
    ex, ey, ew, eh = 64, 82, 680, 488
    window(ex, ey, ew, eh, "ocr_engine.py — SnapPin")
    p.setBrush(QColor("#F8FAFC"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(ex + 10, ey + 46, 152, eh - 56, 8, 8)
    p.setFont(QFont("Segoe UI", 9))
    for i, name in enumerate(("main.py", "capture.py", "ocr_engine.py", "pinwin.py", "clipwin.py", "settings_ui.py")):
        if i == 2:
            p.setBrush(QColor("#EFF6FF"))
            p.drawRoundedRect(ex + 16, ey + 54 + i * 26, 140, 22, 5, 5)
        p.setPen(QColor("#2563EB" if i == 2 else "#64748B"))
        p.drawText(ex + 26, ey + 70 + i * 26, name)
    import random
    rnd = random.Random(11)
    code_colors = ["#3B82F6", "#8B5CF6", "#0EA5E9", "#10B981", "#64748B"]
    for r in range(16):
        x = ex + 196
        y = ey + 64 + r * 25
        for seg in range(rnd.randint(2, 5)):
            wseg = rnd.randint(28, 96)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(code_colors[rnd.randrange(len(code_colors))]).lighter(150 if seg % 2 else 125))
            p.drawRoundedRect(x, y, wseg, 9, 4, 4)
            x += wseg + 10
    p.setFont(QFont("Consolas", 8))
    p.setPen(QColor("#CBD5E1"))
    for r in range(16):
        p.drawText(ex + 174, ey + 72 + r * 25, str(r + 1))

    # 假浏览器窗口（右上）
    bx, by, bw, bh = 794, 68, 430, 308
    window(bx, by, bw, bh, "SnapPin — GitHub")
    p.setBrush(QColor("#F1F5F9"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(bx + 14, by + 46, bw - 28, 28, 14, 14)
    p.setFont(QFont("Segoe UI", 9))
    p.setPen(QColor("#64748B"))
    p.drawText(bx + 30, by + 64, "github.com/shihenglong/SnapPin")
    for r in range(6):
        p.setBrush(QColor("#E2E8F0"))
        p.drawRoundedRect(bx + 20, by + 96 + r * 31, int((bw - 56) * (0.92 if r % 2 else 0.72)), 11, 5, 5)

    # 假卡片（右下）
    cx, cy, cw, ch = 794, 418, 430, 260
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(0, 0, 0, 95))
    p.drawRoundedRect(cx + 4, cy + 8, cw, ch, 12, 12)
    g2 = QLinearGradient(cx, cy, cx + cw, cy + ch)
    g2.setColorAt(0, QColor("#2563EB"))
    g2.setColorAt(1, QColor("#6366F1"))
    p.setBrush(QBrush(g2))
    p.drawRoundedRect(cx, cy, cw, ch, 12, 12)
    p.setPen(QColor("#FFFFFF"))
    p.setFont(QFont("Microsoft YaHei UI", 15, QFont.Bold))
    p.drawText(cx + 28, cy + 54, "SnapPin · 轻量桌面工具箱")
    p.setFont(QFont("Microsoft YaHei UI", 10))
    p.setPen(QColor(255, 255, 255, 205))
    p.drawText(cx + 28, cy + 84, "PP-OCRv5 · 原图翻译 · 滚动长截图 · 剪贴板历史")
    for r in range(4):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 52))
        p.drawRoundedRect(cx + 26, cy + 112 + r * 30, cw - 52, 20, 6, 6)
    p.end()
    return img


def darken(base: QPixmap, alpha=95) -> QPixmap:
    pm = QPixmap(base)
    pd = QPainter(pm)
    pd.fillRect(pm.rect(), QColor(0, 0, 0, alpha))
    pd.end()
    return pm


def flatten(pix: QPixmap, bg="#F1F5F9", pad=16) -> QImage:
    out = QImage(pix.width() + pad * 2, pix.height() + pad * 2, QImage.Format_ARGB32)
    out.fill(QColor(bg))
    pd = QPainter(out)
    pd.drawPixmap(pad, pad, pix)
    pd.end()
    return out


# ================================================================ 1. 截图与标注工具栏
def shot_capture():
    from capture import CaptureOverlay
    cfg = copy.deepcopy(BASE_CFG)
    ov = CaptureOverlay(app.primaryScreen(), cfg)
    base = QPixmap.fromImage(fake_desktop())
    ov.setGeometry(0, 0, base.width(), base.height())
    ov._origin = QPoint(0, 0)
    ov._dpr = 1.0
    ov._base = base
    ov._dark = darken(base)
    ov._hint.move(24, ov.height() - ov._hint.height() - 24)
    ov._sel = QRect(220, 145, 510, 355)
    ov._anns = [
        {"tool": "rect", "pts": [QPoint(252, 224), QPoint(476, 312)], "color": "#EF4444", "width": 3},
        {"tool": "arrow", "pts": [QPoint(585, 430), QPoint(482, 316)], "color": "#EF4444", "width": 3},
    ]
    _ = ov.toolbar
    ov._place_toolbar()
    ov._tip.setText("510 × 355")
    ov._tip.adjustSize()
    ov._tip.move(ov._sel.left(), ov._sel.top() - ov._tip.height() - 6)
    ov._tip.show()
    ov._tip.raise_()
    out = QImage(ov.size(), QImage.Format_ARGB32)
    out.fill(Qt.white)
    ov.render(out)
    save(out, "capture.png")
    ov._tip.hide()
    ov._cancel()


# ================================================================ 贴图底图：英文说明卡片
ART_W, ART_H = 880, 446
BODY = [
    "SnapPin is a lightweight Windows screenshot toolbox powered by PySide6.",
    "It combines PP-OCRv5 mobile recognition, vertical and dark-mode text support,",
    "and instant inline or full-image translation right on top of pinned windows.",
    "Smart scroll stitching handles long PDFs and duplicate blocks cleanly,",
    "while the built-in clipboard history offers 0.5s hover previews for both",
    "images and multi-line text, plus a DPAPI encrypted local password vault.",
]


def article_pix() -> QPixmap:
    pm = QPixmap(ART_W, ART_H)
    pm.fill(QColor("#FFFFFF"))
    p = QPainter(pm)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.fillRect(0, 0, ART_W, 56, QColor("#F8FAFC"))
    p.setPen(QColor("#E2E8F0"))
    p.drawLine(0, 56, ART_W, 56)
    p.setPen(QColor("#0F172A"))
    p.setFont(QFont("Segoe UI", 15, QFont.Bold))
    p.drawText(36, 37, "SnapPin — PP-OCRv5 & Inline Translation")
    p.setPen(QColor("#64748B"))
    p.setFont(QFont("Segoe UI", 9))
    p.drawText(ART_W - 256, 37, "Windows x64 · Portable · 102 MB")
    y = 108
    p.setFont(QFont("Segoe UI", 12))
    p.setPen(QColor("#1E293B"))
    for line in BODY:
        p.drawText(36, y, line)
        y += 31
    y += 10
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#F1F5F9"))
    p.drawRoundedRect(32, y, ART_W - 64, 66, 8, 8)
    p.setPen(QColor("#7C3AED"))
    p.setFont(QFont("Consolas", 11))
    p.drawText(48, y + 27, "pip install PySide6 onnxruntime   # or run portable zip")
    p.drawText(48, y + 51, "SnapPin.exe                       # press Ctrl+1 to capture")
    y += 96
    p.setPen(QColor("#334155"))
    p.setFont(QFont("Segoe UI", 12))
    p.drawText(36, y, "Select any words on a pinned image to copy or translate with an independent language picker.")
    p.end()
    return pm


def make_pin(engine="online"):
    from ocr import OcrRunner, available as ocr_available
    from pinwin import PinWindow
    from translate import TranslateClient
    assert ocr_available(), "vendor OCR 缺失"
    cfg = copy.deepcopy(BASE_CFG)
    cfg["translate"]["engine"] = engine
    cfg["translate"]["target"] = "zh"
    win = PinWindow(article_pix(), QPoint(-2200, -2200), cfg, OcrRunner(),
                    TranslateClient(cfg))
    return win


# ================================================================ 2. 贴图取字 + 划词翻译弹窗
def shot_pin_ocr():
    win = make_pin("online")
    ok = wait_until(lambda: bool(win._ocr_boxes) and bool(win._text_layer.items), 60000, "PP-OCRv5 自动取字")
    if not ok:
        win.close()
        return False
    # 选中正文前两行，展示真实 PixPin 蓝高亮 + 带独立目标语言下拉框的划词翻译弹窗
    items = win._text_layer.items
    pick = [it for it in items if "SnapPin is" in it.text or "mobile recognition" in it.text]
    if not pick and len(items) >= 3:
        pick = items[1:3]
    for it in pick:
        it.set_selection(0, len(it.text))
    win._text_layer.update()
    win._show_inline_pop(
        "SnapPin 是一款基于 PySide6 构建的轻量级 Windows 截图工具箱，"
        "集成了 PP-OCRv5 轻量识别、竖排与深色模式支持，并可在贴图上直接划词或整图翻译。"
    )
    app.processEvents()
    save(flatten(win.grab(), "#F1F5F9", pad=12), "pin_ocr.png")
    win.close()
    return True


# ================================================================ 3. 整图翻译替换
def shot_pin_translate():
    win = make_pin("online")
    wait_until(lambda: bool(win._ocr_boxes), 60000, "OCR 取字")
    win.translate_replace()
    ok = wait_until(lambda: win._show_translated and win._translated_pix is not None,
                    45000, "整图翻译")
    if not ok:
        win.close()
        win = make_pin("local")
        wait_until(lambda: bool(win._ocr_boxes), 60000, "OCR 取字(离线兜底)")
        win.translate_replace()
        ok = wait_until(lambda: win._show_translated and win._translated_pix is not None,
                        30000, "离线兜底翻译")
    if ok:
        app.processEvents()
        save(flatten(win.grab(), "#F1F5F9", pad=12), "pin_translate.png")
    win.close()
    return ok


# ================================================================ 4. 剪贴板历史 + 文本悬停预览
def shot_clip():
    db = os.path.join(TMP, "clip.db")
    st = ClipStore(db)
    rows = [
        ("pip install PySide6 numpy pillow onnxruntime opencv-python-headless", "终端"),
        ("git push origin main   # 推送最新重构代码与 README", "终端"),
        ("https://github.com/shihenglong/SnapPin/releases/latest", "Chrome"),
        ("password = dpapi.decrypt(blob)  # 粘贴 30s 后自动清空剪贴板", "VS Code"),
        ("版本检查清单：\n1. 剔除 37.7 MB 冗余 DLL，exe 降至 81 MB\n2. 离线翻译从 192 MB 压至 3.83 MB\n3. 剪贴板支持图片与多行文本 0.5s 悬停预览\n4. 设置页重构为 macOS 苹果风双主题", "飞书"),
    ]
    for text, src in rows:
        st.add({"formats": {"text/plain": text.encode("utf-8")}, "text": text,
                "source_app": src, "hash": hashlib.sha256(text.encode()).hexdigest()})

    # 添加一条图片记录
    img = QImage(320, 200, QImage.Format_ARGB32)
    gp = QPainter(img)
    gp.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, 320, 200)
    g.setColorAt(0, QColor("#2563EB"))
    g.setColorAt(1, QColor("#0EA5E9"))
    gp.fillRect(0, 0, 320, 200, QBrush(g))
    gp.setPen(QColor("white"))
    gp.setFont(QFont("Microsoft YaHei UI", 14, QFont.Bold))
    gp.drawText(img.rect(), Qt.AlignCenter, "界面截图预览.png")
    gp.end()
    ba = QBuffer()
    ba.open(QBuffer.ReadWrite)
    img.save(ba, "PNG")
    st.add({"formats": {"image/png": bytes(ba.data())}, "text": "",
            "source_app": "SnapPin", "hash": hashlib.sha256(bytes(ba.data())).hexdigest()})

    # 添加一条超长多行代码记录（最新，排第 1 条，用于演示悬停多行省略预览）
    sql_txt = (
        "SELECT a.contract_no, a.project_name,\n"
        "       SUM(b.pay_amount) AS total_paid,\n"
        "       MAX(b.approve_time) AS last_time\n"
        "FROM cm_contract_main a\n"
        "LEFT JOIN cm_payment_apply b ON b.contract_id = a.id\n"
        "WHERE a.status = 'APPROVED'\n"
        "  AND a.create_time >= '2026-01-01'\n"
        "GROUP BY a.contract_no, a.project_name\n"
        "ORDER BY total_paid DESC\n"
        "LIMIT 50;"
    )
    st.add({"formats": {"text/plain": sql_txt.encode("utf-8")}, "text": sql_txt,
            "source_app": "VS Code", "hash": hashlib.sha256(sql_txt.encode()).hexdigest()})

    # 把倒数第二条（中文版本清单）置顶标为常用
    con = sqlite3.connect(db)
    con.execute("UPDATE clips SET pinned=1 WHERE source_app='飞书'")
    con.commit()
    con.close()

    pw = PasswordStore(os.path.join(TMP, "pw.db"))
    pw.add("GitHub", "shihenglong", "ghp_demo_not_a_real_token")

    from clipwin import ClipWindow
    cfg = copy.deepcopy(BASE_CFG)
    win = ClipWindow(st, cfg, ClipMonitor(st, enabled=False),
                     on_settings=lambda: None,
                     pw_provider=lambda: pw, on_pwman=lambda: None)
    win.move(-2200, -2200)
    win.show()
    win.refresh()
    app.processEvents()

    # 选中并触发超长 SQL 条目（item 0）与图片条目（item 1）的真实悬停预览浮窗，并排合成展示
    win.list.setCurrentRow(0)
    win._show_tip(win.list.item(0))
    app.processEvents()
    pm_win = win.grab()
    pm_txt_tip = win._tip.grab()

    win._show_tip(win.list.item(1))
    app.processEvents()
    pm_img_tip = win._tip.grab()

    canvas = QImage(pm_win.width() + max(pm_txt_tip.width(), pm_img_tip.width()) + 56,
                    pm_win.height() + 36, QImage.Format_ARGB32)
    canvas.fill(QColor("#F1F5F9"))
    cp = QPainter(canvas)
    cp.setRenderHint(QPainter.Antialiasing)
    cp.drawPixmap(18, 18, pm_win)
    rx = 18 + pm_win.width() + 16
    cp.setFont(QFont("Microsoft YaHei UI", 9))
    cp.setPen(QColor("#475569"))
    cp.drawText(rx, 36, "多行文本悬停预览（0.5s · 超长 …）")
    cp.drawPixmap(rx, 44, pm_txt_tip)
    y2 = 44 + pm_txt_tip.height() + 28
    cp.drawText(rx, y2 - 8, "图片悬停预览（0.5s · 鼠标穿透）")
    cp.drawPixmap(rx, y2, pm_img_tip)
    cp.end()
    save(canvas, "clip_history.png")
    win.hide()
    win.close()
    pw.close()


# ================================================================ 5. Apple 苹果风设置窗口（浅色 + 深色双主题）
def shot_settings():
    from settings_ui import SettingsDialog

    cfg_l = copy.deepcopy(BASE_CFG)
    cfg_l["system"]["theme"] = "light"
    dlg_l = SettingsDialog(cfg_l, lambda: None)
    dlg_l.nav.setCurrentRow(0)
    dlg_l.move(-2600, -2600)
    dlg_l.show()
    app.processEvents()
    pm_l = dlg_l.grab()
    dlg_l.close()

    cfg_d = copy.deepcopy(BASE_CFG)
    cfg_d["system"]["theme"] = "dark"
    dlg_d = SettingsDialog(cfg_d, lambda: None)
    dlg_d.nav.setCurrentRow(5)       # 翻译页：展示免 Key 在线直连 + 3.83 MB 离线词典
    dlg_d.move(-2600, -2600)
    dlg_d.show()
    app.processEvents()
    pm_d = dlg_d.grab()
    dlg_d.close()

    gap = 20
    pad = 18
    canvas = QImage(pm_l.width() + pm_d.width() + gap + pad * 2,
                    max(pm_l.height(), pm_d.height()) + pad * 2, QImage.Format_ARGB32)
    canvas.fill(QColor("#E2E8F0"))
    cp = QPainter(canvas)
    cp.drawPixmap(pad, pad, pm_l)
    cp.drawPixmap(pad + pm_l.width() + gap, pad, pm_d)
    cp.end()
    save(canvas, "settings.png")


# ================================================================ 6. 长截图预览窗 + 工具栏
def shot_longshot_preview():
    from capture import LongshotPreview, LongshotToolbar
    pm = QPixmap(200, 440)
    p = QPainter(pm)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.fillRect(pm.rect(), QColor("#FFFFFF"))
    p.setPen(QColor("#0F172A"))
    p.setFont(QFont("Microsoft YaHei UI", 11, QFont.Bold))
    p.drawText(12, 28, "滚动拼接长图预览")
    p.setPen(QColor("#64748B"))
    p.setFont(QFont("Segoe UI", 8))
    p.drawText(12, 44, "bidirectional · duplicate-safe")
    p.setPen(QColor("#334155"))
    p.setFont(QFont("Microsoft YaHei UI", 8))
    lines = (
        "选区冻结，支持上下双向拼接",
        "回滚自动对齐，不重影不覆盖",
        "",
        "自动滚动：150ms 丝滑节拍",
        "重复图片 / 空白页不误停",
        "",
        "支持首尾裁切与一键贴图翻译",
    )
    for i, t in enumerate(lines):
        p.drawText(12, 72 + i * 16, t)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#F1F5F9"))
    p.drawRoundedRect(12, 198, 176, 52, 6, 6)
    p.setPen(QColor("#7C3AED"))
    p.setFont(QFont("Consolas", 8))
    p.drawText(20, 220, "$ snappin --longshot")
    p.drawText(20, 238, "  stitched: 818 x 2460")
    p.setBrush(QColor("#EFF6FF"))
    p.drawRoundedRect(12, 266, 176, 94, 6, 6)
    p.setPen(QColor("#1E293B"))
    p.setFont(QFont("Segoe UI", 8))
    for i in range(6):
        p.drawText(20, 286 + i * 13, "· smooth frame stitched OK")
    p.end()

    cfg = copy.deepcopy(BASE_CFG)
    pv = LongshotPreview(None, cfg)
    pv.set_pix(pm, "818 × 2460", (0.28, 0.56))
    bar = LongshotToolbar(None, cfg)
    bar.set_size(818, 2460)
    bar.adjustSize()
    app.processEvents()

    pm_pv = pv.grab()
    pm_bar = bar.grab()
    w = max(pm_pv.width(), pm_bar.width()) + 40
    h = pm_pv.height() + pm_bar.height() + 48
    canvas = QImage(w, h, QImage.Format_ARGB32)
    canvas.fill(QColor("#F1F5F9"))
    cp = QPainter(canvas)
    cp.drawPixmap((w - pm_pv.width()) // 2, 16, pm_pv)
    cp.drawPixmap((w - pm_bar.width()) // 2, 16 + pm_pv.height() + 16, pm_bar)
    cp.end()
    save(canvas, "longshot.png")
    pv.close()
    bar.close()


# ================================================================ 7. GIF 录制结果
def shot_gif_result():
    import numpy as np
    from capture import CaptureOverlay, GifResult
    W, H = 340, 220
    frames = []
    for i in range(10):
        yy, xx = np.mgrid[0:H, 0:W]
        r = (xx * 255 // W).astype(np.uint8)
        g = (yy * 255 // H).astype(np.uint8)
        b = ((i * 26 + xx) % 256).astype(np.uint8)
        f = np.stack([r, g, b], axis=2)
        f[36:92, 20:98] = np.array([239, 68, 68], np.uint8)
        f[104:162, 160:250] = np.array([34, 197, 94], np.uint8)
        f[122:172, 42:142] = np.array([59, 130, 246], np.uint8)
        frames.append(f)
    path = os.path.join(TMP, "readme_demo.gif")
    CaptureOverlay._encode_gif(frames, path)
    res = GifResult(path, QPoint(-2200, -2200), frames)
    app.processEvents()
    save(flatten(res.grab(), "#F1F5F9", pad=16), "gif_record.png")
    res.close()


if __name__ == "__main__":
    print("== 1/7 截图与标注工具栏 ==")
    shot_capture()
    print("== 2/7 贴图取字与划词翻译 ==")
    shot_pin_ocr()
    print("== 3/7 整图翻译替换 ==")
    shot_pin_translate()
    print("== 4/7 剪贴板历史与悬停预览 ==")
    shot_clip()
    print("== 5/7 Apple 苹果风设置页（浅/深双主题） ==")
    shot_settings()
    print("== 6/7 长截图预览与工具栏 ==")
    shot_longshot_preview()
    print("== 7/7 GIF 录制结果 ==")
    shot_gif_result()
    print("done ->", OUT)
