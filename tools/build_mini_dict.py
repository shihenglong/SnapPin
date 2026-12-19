# -*- coding: utf-8 -*-
"""从开源 ECDICT 构建超轻单文件离线词典（~2.5MB，取代 273MB CTranslate2 大包）。

用法: python tools/build_mini_dict.py
输出: vendor/plugins/translation/dict_en_zh.zdict (zlib 压缩 UTF-8 TSV: word\tzh\texchange)
"""
import csv
import io
import os
import re
import sys
import urllib.request
import zipfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT, "vendor", "plugins", "translation", "dict_en_zh.zdict")

# ECDICT 官方 release 轻量压缩包或 raw csv
URLS = [
    ("zip", "https://github.com/skywind3000/ECDICT/releases/download/1.0.28/ecdict-sqlite-28.zip"),
    ("csv", "https://raw.githubusercontent.com/skywind3000/ECDICT/master/ecdict.csv"),
]

_POS_PREFIX = re.compile(
    r"^(?:n|v|vt|vi|adj|adv|prep|conj|pron|art|num|int|aux|modal|pl|abbr|a|ad|na|s)\.\s*",
    re.I,
)
_BRACKET_NOTE = re.compile(r"\[[^\]]*\]|<[^>]*>|（[^）]{1,16}）|\([^)]{1,16}\)")
_SPLIT_MEAN = re.compile(r"[；;，,]")


def clean_zh(raw: str) -> str:
    """把 ECDICT 多行释义提炼成最适合屏幕翻译替换的 1~2 个简短主词义。"""
    if not raw:
        return ""
    lines = [ln.strip() for ln in raw.replace("\\n", "\n").splitlines() if ln.strip()]
    picks = []
    for ln in lines:
        if ln.startswith(("[", "【", "网络", "人名", "地名")):
            continue
        s = _POS_PREFIX.sub("", ln).strip()
        s = _BRACKET_NOTE.sub("", s).strip()
        if not s:
            continue
        for seg in _SPLIT_MEAN.split(s):
            seg = seg.strip(" 。.…·-")
            if seg and any("\u4e00" <= ch <= "\u9fff" for ch in seg):
                if seg not in picks:
                    picks.append(seg)
                break
        if len(picks) >= 1:
            break
    if not picks and lines:
        s = _POS_PREFIX.sub("", lines[0]).strip()
        s = _BRACKET_NOTE.sub("", s).strip()
        picks = [s.split(";")[0].split("；")[0].split("，")[0].strip()]
    out = picks[0] if picks else ""
    if len(out) > 16:
        out = out[:16]
    return out


def parse_csv_rows(fp):
    """筛选最有价值的高频/常用词与常见短语（约 7~9 万条，压缩后 ~2MB）。"""
    reader = csv.DictReader(fp)
    kept = {}
    for row in reader:
        w = (row.get("word") or "").strip()
        if not w or len(w) > 42:
            continue
        lw = w.lower()
        # 只保留纯英文词与常见 2~3 词短语
        if not all(ch.isalpha() or ch in " -'" for ch in lw):
            continue
        if lw.count(" ") > 2:
            continue
        zh = clean_zh(row.get("translation") or "")
        if not zh:
            continue
        tag = (row.get("tag") or "").strip()
        collins = int(row.get("collins") or 0) if str(row.get("collins") or "").isdigit() else 0
        oxford = int(row.get("oxford") or 0) if str(row.get("oxford") or "").isdigit() else 0
        bnc = int(row.get("bnc") or 0) if str(row.get("bnc") or "").isdigit() else 0
        frq = int(row.get("frq") or 0) if str(row.get("frq") or "").isdigit() else 0
        ex = (row.get("exchange") or "").strip()
        # 保留条件：有考试标签 / 牛津 / 柯林斯 / 高频 BNC/FRQ / 词形变化 / 常见2词短语
        is_phrase = " " in lw
        important = bool(tag or collins or oxford or (0 < bnc <= 60000) or (0 < frq <= 60000) or ex)
        if is_phrase and not (tag or collins or oxford or (0 < bnc <= 30000) or (0 < frq <= 30000)):
            continue
        if not important and len(lw) > 18:
            continue
        # 计算优先级，同小写词保留最常用释义
        rank = (10 if oxford else 0) + collins * 2 + (5 if tag else 0) + (
            4 if (0 < frq <= 10000) else (2 if (0 < frq <= 30000) else 0))
        prev = kept.get(lw)
        if prev is None or rank > prev[0]:
            kept[lw] = (rank, zh, ex)
    return kept


def fetch_ecdict():
    """下载 ECDICT CSV 并解析；优先 raw ecdict.csv（单文件约 42MB，流式解析省磁盘）。"""
    csv_url = "https://raw.githubusercontent.com/skywind3000/ECDICT/master/ecdict.csv"
    print("Downloading ECDICT CSV...", flush=True)
    req = urllib.request.Request(csv_url, headers={"User-Agent": "SnapPin/0.7"})
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read().decode("utf-8-sig", errors="replace")
    print(f"Downloaded {len(raw)/1048576:.1f} MB, parsing...", flush=True)
    return parse_csv_rows(io.StringIO(raw))


def main():
    kept = fetch_ecdict()
    lines = []
    # 只保留最重要的词形还原映射 f:0 / d: / p: / i: / s: / r: / t:
    for w in sorted(kept.keys()):
        _rank, zh, ex = kept[w]
        # 只保留指向原形的 0:xxx 字段，大幅压缩体积
        lemma = ""
        if ex:
            for part in ex.split("/"):
                if part.startswith("0:"):
                    lemma = part[2:].strip().lower()
                    break
        if lemma and lemma != w:
            lines.append(f"{w}\t{zh}\t{lemma}")
        else:
            lines.append(f"{w}\t{zh}")
    blob = zlib.compress("\n".join(lines).encode("utf-8"), level=9)
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "wb") as f:
        f.write(b"SNPDICT1" + blob)
    print(f"Built {OUT_PATH}: {len(lines)} entries, {len(blob)/1048576:.2f} MB", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
