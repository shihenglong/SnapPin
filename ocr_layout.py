"""OCR 几何排版重构引擎 — 自然段智能合并 / 代码缩进还原 / 表格 TSV / 多栏切分。

纯 Python + PySide6.QtCore.QRect 实现（零额外模型依赖），同时服务两处：
1. OCR 复制（自然段 / 代码块 / 表格 TSV / 原样逐行）；
2. 贴图原文翻译（按自然段整段送翻，彻底消除逐行破碎机翻与矮框放不下译文）。
"""
import re
from statistics import median

from PySide6.QtCore import QRect

_LIST_START = re.compile(r"^(?:[\u2022\u25cf\u25cb\u25aa\u25ab•·\-*+]\s+|\(?\d+[.)、]\s*|[A-Za-z][.)]\s+)")
_SENT_END = (".", "!", "?", "。", "！", "？", "；", ";", "：", ":")


def is_cjk(ch: str) -> bool:
    return "\u2e80" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef"


def join_text(a: str, b: str, merge_hyphen: bool = False) -> str:
    """智能拼接两段文本：英文行尾连字符自动直连，中日韩间不加空格，西文间加空格。"""
    a = (a or "").rstrip()
    b = (b or "").lstrip()
    if not a:
        return b
    if not b:
        return a
    if merge_hyphen and a.endswith("-") and len(a) >= 2 and a[-2].isascii() and a[-2].isalpha() \
            and b[0].isascii() and b[0].isalpha():
        return a[:-1] + b
    sep = "" if (is_cjk(a[-1]) or is_cjk(b[0])) else " "
    return a + sep + b


def _normalize_items(items: list) -> list[dict]:
    """兼容 ocr.py 原始四点格式与 pinwin._ocr_boxes QRect 格式。"""
    out = []
    for it in items or []:
        text = (it.get("text") or "").strip()
        if not text:
            continue
        b = it.get("box")
        if isinstance(b, QRect):
            r = QRect(b)
        elif isinstance(b, (list, tuple)) and len(b) >= 4:
            xs = [int(round(p[0])) for p in b]
            ys = [int(round(p[1])) for p in b]
            r = QRect(min(xs), min(ys), max(1, max(xs) - min(xs)), max(1, max(ys) - min(ys)))
        else:
            continue
        if r.width() <= 0 or r.height() <= 0:
            continue
        out.append({
            "box": r,
            "text": text,
            "vertical": bool(it.get("vertical", False)),
            "raw": it,
        })
    return out


def merge_lines(items: list, split_cols: bool = True) -> list[dict]:
    """把同一视觉行上的碎片 OCR 框按阅读序整理为行段。

    split_cols=True 时，水平间隙大于 max(20, 1.25 * 行高) 切分为独立栏段，
    避免双栏/表格/九宫格被错并成通栏长行。"""
    norm = _normalize_items(items)
    if not norm:
        return []
    # 竖排文本单独保留，不混进横排视觉行聚类
    verts = [it for it in norm if it["vertical"]]
    horz = sorted([it for it in norm if not it["vertical"]],
                  key=lambda it: (it["box"].y(), it["box"].x()))
    lines = []
    for it in horz:
        b = it["box"]
        cy = b.center().y()
        placed = False
        for ln in lines:
            if abs(cy - ln["cy"]) <= max(10, 0.45 * min(b.height(), ln["h"])):
                ln["items"].append(it)
                ln["cy"] = sum(x["box"].center().y() for x in ln["items"]) / len(ln["items"])
                ln["h"] = max(ln["h"], b.height())
                placed = True
                break
        if not placed:
            lines.append({"items": [it], "cy": cy, "h": b.height()})

    segs_out = []
    for ln in lines:
        row_items = sorted(ln["items"], key=lambda x: x["box"].x())
        segs = [[row_items[0]]]
        for it in row_items[1:]:
            gap = it["box"].left() - segs[-1][-1]["box"].right()
            if split_cols and gap > max(20, int(ln["h"] * 1.25)):
                segs.append([it])
            else:
                segs[-1].append(it)
        for seg in segs:
            rect = QRect(seg[0]["box"])
            text = ""
            for it in seg:
                text = join_text(text, it["text"])
                rect = rect.united(it["box"])
            segs_out.append({
                "rect": rect,
                "text": text,
                "h": max(8, ln["h"]),
                "vertical": False,
                "items": seg,
            })

    for v in verts:
        segs_out.append({
            "rect": QRect(v["box"]),
            "text": v["text"],
            "h": max(8, v["box"].width()),
            "vertical": True,
            "items": [v],
        })
    segs_out.sort(key=lambda s: (s["rect"].top(), s["rect"].left()))
    return segs_out


def _horiz_overlap_ratio(a: QRect, b: QRect) -> float:
    inter = min(a.right(), b.right()) - max(a.left(), b.left()) + 1
    if inter <= 0:
        return 0.0
    return inter / float(max(1, min(a.width(), b.width())))


def merge_paragraphs(items: list) -> list[dict]:
    """自然段几何聚合：把同一栏内连续的多行文本合并为自然段块。

    每个返回项：{"rect": QRect, "text": str, "h": int, "lines": list[dict], "vertical": bool}。
    标题、列表项、表格单元格、多栏卡片会自动保持分离，不被乱拼。"""
    lines = merge_lines(items, split_cols=True)
    if not lines:
        return []
    horz = [ln for ln in lines if not ln["vertical"]]
    verts = [ln for ln in lines if ln["vertical"]]

    # 估算常规正文字高与行距
    heights = [ln["h"] for ln in horz]
    h_med = float(median(heights)) if heights else 16.0

    # 先按水平投影把明显互不重叠的多栏/卡片分组（粗分栏）
    horz.sort(key=lambda ln: (ln["rect"].top(), ln["rect"].left()))
    paras = []

    for ln in horz:
        r = ln["rect"]
        best_idx = -1
        best_score = -1.0
        for idx, p in enumerate(paras):
            prev = p["lines"][-1]
            pr = prev["rect"]
            # 1) 必须在上一行下方且行距符合同一自然段（超过 0.72 倍行高即视为段间距/新卡片）
            vgap = r.top() - pr.bottom()
            if vgap < -int(min(ln["h"], prev["h"]) * 0.35):
                continue
            max_vgap = max(10, int(min(ln["h"], prev["h"]) * 0.72))
            if vgap > max_vgap:
                continue
            # 2) 字号高度应非常接近（防标题与正文混并）
            h_ratio = min(ln["h"], prev["h"]) / float(max(1, max(ln["h"], prev["h"])))
            if h_ratio < 0.84:
                continue
            # 3) 水平同栏校验（重叠度或左对齐相近，兼容首行缩进）
            ov = _horiz_overlap_ratio(p["rect"], r)
            left_diff = abs(r.left() - p["rect"].left())
            if ov < 0.35 and left_diff > max(24, int(h_med * 1.6)):
                continue
            # 4) 语义断段：列表开头、明显短行且以句末标点结尾、或两行都极短（如表格/按钮标签）
            if _LIST_START.match(ln["text"]):
                continue
            if len(prev["text"]) <= 12 and len(ln["text"]) <= 12 and prev["rect"].width() < h_med * 8:
                # 极短菜单项/表头：仅当左边界极近且紧贴时才考虑，否则保持独立
                if vgap > int(prev["h"] * 0.55) or left_diff > max(8, int(h_med * 0.6)):
                    continue
            prev_ends = prev["text"].rstrip().endswith(_SENT_END)
            if prev_ends and pr.right() < p["rect"].right() - max(28, int(h_med * 2.2)):
                continue
            # 首行新缩进明显向右偏移（> 1.5 倍行高）通常是新自然段
            if r.left() - p["rect"].left() > max(22, int(h_med * 1.5)) and prev_ends:
                continue
            score = ov * 2.0 + (1.0 - min(1.0, vgap / float(max(1, max_vgap)))) \
                + (1.0 - min(1.0, left_diff / float(max(1, h_med * 3.0))))
            if score > best_score:
                best_score = score
                best_idx = idx

        if best_idx >= 0:
            p = paras[best_idx]
            p["lines"].append(ln)
            p["rect"] = p["rect"].united(r)
            p["text"] = join_text(p["text"], ln["text"], merge_hyphen=True)
            p["h"] = int(round(median(x["h"] for x in p["lines"])))
        else:
            paras.append({
                "rect": QRect(r),
                "text": ln["text"],
                "h": ln["h"],
                "lines": [ln],
                "vertical": False,
            })

    for v in verts:
        paras.append({
            "rect": QRect(v["rect"]),
            "text": v["text"],
            "h": v["h"],
            "lines": [v],
            "vertical": True,
        })
    paras.sort(key=lambda p: (p["rect"].top(), p["rect"].left()))
    return paras


def format_code_blocks(items: list) -> str:
    """代码块排版还原：保留逐行结构并按左边界像素差推算缩进空格数。"""
    lines = merge_lines(items, split_cols=False)
    if not lines:
        return ""
    x_min = min(ln["rect"].left() for ln in lines)
    # 估算单字符宽度（等宽字体约 0.52 * 行高）
    char_ws = []
    for ln in lines:
        n_ch = sum(2 if is_cjk(c) else 1 for c in ln["text"])
        if n_ch >= 4:
            char_ws.append(ln["rect"].width() / float(n_ch))
    char_w = float(median(char_ws)) if char_ws else max(6.0, float(median(ln["h"] for ln in lines)) * 0.55)
    char_w = max(4.0, char_w)
    out = []
    for ln in lines:
        indent = int(round(max(0, ln["rect"].left() - x_min) / char_w))
        # 对齐到 2 空格的倍数更像真实代码缩进
        if indent == 1:
            indent = 0
        out.append((" " * indent) + ln["text"])
    return "\n".join(out)


def format_table_tsv(items: list) -> str:
    """按表格列聚类输出制表符分隔 TSV，可直接粘贴进 Excel / 飞书表格自动分列。"""
    segs = merge_lines(items, split_cols=True)
    if not segs:
        return ""
    # 1) 重新按视觉行分组
    segs.sort(key=lambda s: (s["rect"].center().y(), s["rect"].left()))
    rows = []
    for s in segs:
        cy = s["rect"].center().y()
        placed = False
        for rw in rows:
            if abs(cy - rw["cy"]) <= max(10, 0.5 * min(s["h"], rw["h"])):
                rw["cells"].append(s)
                rw["cy"] = sum(c["rect"].center().y() for c in rw["cells"]) / len(rw["cells"])
                rw["h"] = max(rw["h"], s["h"])
                placed = True
                break
        if not placed:
            rows.append({"cells": [s], "cy": cy, "h": s["h"]})

    # 2) 按单元格左边缘聚类为列槽位
    all_lefts = sorted(c["rect"].left() for rw in rows for c in rw["cells"])
    h_med = float(median(s["h"] for s in segs))
    col_tol = max(24, int(h_med * 1.8))
    cols = []
    for x in all_lefts:
        if not cols or x - cols[-1][-1] > col_tol:
            cols.append([x])
        else:
            cols[-1].append(x)
    col_anchors = [sum(c) / len(c) for c in cols]

    # 3) 填充二维表格
    lines_out = []
    for rw in rows:
        grid = [""] * len(col_anchors)
        for cell in sorted(rw["cells"], key=lambda c: c["rect"].left()):
            lx = cell["rect"].left()
            ci = min(range(len(col_anchors)), key=lambda i: abs(col_anchors[i] - lx))
            grid[ci] = join_text(grid[ci], cell["text"])
        # 去掉尾部空列
        while grid and not grid[-1]:
            grid.pop()
        lines_out.append("\t".join(grid))
    return "\n".join(lines_out)


def format_text(items: list, mode: str = "paragraph") -> str:
    """统一文本格式化入口：paragraph / code / table / lines。"""
    if mode == "code":
        return format_code_blocks(items)
    if mode == "table":
        return format_table_tsv(items)
    if mode == "lines":
        return "\n".join(ln["text"] for ln in merge_lines(items, split_cols=False))
    return "\n\n".join(p["text"] for p in merge_paragraphs(items))


if __name__ == "__main__":
    def box(x, y, w, h, text):
        return {"box": QRect(x, y, w, h), "text": text}

    # 1. 自然段合并 + 英文断词连字符 + 多栏隔离
    sample = [
        box(20, 20, 220, 18, "This is a multi-line para-"),
        box(20, 44, 210, 18, "graph that should merge cleanly."),
        box(20, 96, 200, 18, "Second paragraph after big gap."),
        box(320, 20, 160, 18, "Right column note"),
        box(320, 44, 150, 18, "stays separate."),
    ]
    ps = merge_paragraphs(sample)
    assert len(ps) == 3, [p["text"] for p in ps]
    assert "paragraph that should merge cleanly." in ps[0]["text"], ps[0]["text"]
    assert ps[1]["text"] == "Right column note stays separate.", ps[1]["text"]

    # 2. 代码块缩进还原
    code_items = [
        box(10, 10, 140, 16, "def hello(name):"),
        box(46, 32, 160, 16, "if name:"),
        box(82, 54, 180, 16, "return name"),
    ]
    code_txt = format_code_blocks(code_items)
    clines = code_txt.splitlines()
    assert len(clines) == 3 and clines[1].startswith("  ") and len(clines[2]) - len(clines[2].lstrip()) > len(clines[1]) - len(clines[1].lstrip()), clines

    # 3. 表格 TSV
    tbl = [
        box(10, 10, 60, 18, "姓名"), box(150, 10, 60, 18, "年龄"), box(290, 10, 60, 18, "城市"),
        box(10, 38, 60, 18, "张三"), box(150, 38, 40, 18, "28"),   box(290, 38, 60, 18, "北京"),
    ]
    tsv = format_table_tsv(tbl)
    assert tsv == "姓名\t年龄\t城市\n张三\t28\t北京", repr(tsv)
    print("ocr_layout 自测通过: 自然段合并/多栏隔离/连字符拼接/代码缩进/表格TSV 全部 OK")
