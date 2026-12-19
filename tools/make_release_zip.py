# -*- coding: utf-8 -*-
"""组装精简发布目录并重建发布 zip（真 ZIP 格式）+ 三重验证。

用法:
  python tools/make_release_zip.py            # 自动从 dist/SnapPin.exe + 精简 vendor 组装并打包
  python tools/make_release_zip.py [暂存目录]  # 用指定暂存目录名（如运行中的 exe 锁文件时）

精简策略：
  - OCR：仅打包 PP-OCRv5 Mobile（中/英/日/繁一体化，20.5 MB）+ 方向分类模型（0.56 MB），
    不再携带 65 MB 旧版 v3/v4 冗余模型与 16 MB RapidOCR-json.exe；
  - 离线翻译：仅打包 3.83 MB dict_en_zh.zdict，不再区分标准版/full 大包。
"""
import hashlib
import os
import shutil
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import version

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT_DIR, "dist")
VENDOR_SRC = os.path.join(ROOT_DIR, "vendor")

# 发布包白名单（相对 vendor/）
_VENDOR_FILES = (
    "plugins/ocr/models/ch_PP-OCRv5_det_mobile.onnx",
    "plugins/ocr/models/ch_PP-OCRv5_rec_mobile.onnx",
    "plugins/ocr/models/ppocrv5_dict.txt",
    "plugins/ocr/models/ch_ppocr_mobile_v2.0_cls_infer.onnx",
    "plugins/translation/dict_en_zh.zdict",
)
_VENDOR_OPTIONAL = (
    "plugins/translation/README.md",
)


def assemble_stage(stage_name: str) -> str:
    """用最新 dist/SnapPin.exe 与精简 vendor 白名单重新生成 dist/<stage_name>。"""
    exe_src = os.path.join(DIST, "SnapPin.exe")
    if not os.path.isfile(exe_src):
        raise FileNotFoundError(f"未找到 {exe_src}，请先执行 python -m PyInstaller --noconfirm snappin.spec")

    stage_dir = os.path.join(DIST, stage_name)
    if os.path.exists(stage_dir):
        shutil.rmtree(stage_dir)
    os.makedirs(stage_dir, exist_ok=True)
    shutil.copy2(exe_src, os.path.join(stage_dir, "SnapPin.exe"))

    for rel in _VENDOR_FILES:
        src = os.path.join(VENDOR_SRC, *rel.split("/"))
        if not os.path.isfile(src):
            raise FileNotFoundError(f"缺少必需插件文件: {src}")
        dst = os.path.join(stage_dir, "vendor", *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)

    for rel in _VENDOR_OPTIONAL:
        src = os.path.join(VENDOR_SRC, *rel.split("/"))
        if os.path.isfile(src):
            dst = os.path.join(stage_dir, "vendor", *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)

    total = sum(
        os.path.getsize(os.path.join(r, f))
        for r, _d, fs in os.walk(stage_dir)
        for f in fs
    )
    print(f"已组装精简目录 {stage_dir}: {total/1048576:.2f} MB")
    return stage_dir


def build_zip(stage_dir: str, out_name: str, extra_must: tuple = ()):
    """把 stage_dir 打成 zip（内部根目录 SnapPin/）并验证。"""
    out = os.path.join(DIST, out_name)
    if os.path.exists(out):
        os.remove(out)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dirpath, _dirs, files in os.walk(stage_dir):
            for f in sorted(files):
                p = os.path.join(dirpath, f)
                z.write(p, "SnapPin/" + os.path.relpath(p, stage_dir).replace(os.sep, "/"))
    with zipfile.ZipFile(out) as z:
        bad = z.testzip()
        names = z.namelist()
        checks = {"exe": "SnapPin/SnapPin.exe" in names}
        src = hashlib.md5(open(os.path.join(stage_dir, "SnapPin.exe"), "rb").read()).hexdigest()
        checks["exe md5 一致"] = src == hashlib.md5(z.read("SnapPin/SnapPin.exe")).hexdigest()
        for c in extra_must:
            checks[c] = any(n.replace("\\", "/") == c or n.replace("\\", "/").startswith(c) for n in names)
        ok_crc = bad is None
        print(f"{out}: {os.path.getsize(out)/1048576:.2f} MB | 条目 {len(names)} | "
              f"testzip {'OK' if ok_crc else 'BAD:' + str(bad)} | "
              f"vendor {sum(1 for n in names if n.startswith('SnapPin/vendor/'))} 文件")
        for k, v in checks.items():
            print(f"  {k}: {'OK' if v else 'MISSING'}")
    magic = open(out, "rb").read(4)
    print("魔数:", magic, "→ ZIP OK" if magic == b"PK\x03\x04" else "→ 仍不对!")
    return magic == b"PK\x03\x04" and ok_crc and all(checks.values())


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    stage_name = args[0] if args else "SnapPin"
    out = f"SnapPin-{version.APP_VERSION}-windows-x64.zip"
    stage_dir = assemble_stage(stage_name)
    ok = build_zip(
        stage_dir,
        out,
        extra_must=(
            "SnapPin/vendor/plugins/ocr/models/ch_PP-OCRv5_det_mobile.onnx",
            "SnapPin/vendor/plugins/ocr/models/ch_PP-OCRv5_rec_mobile.onnx",
            "SnapPin/vendor/plugins/ocr/models/ppocrv5_dict.txt",
            "SnapPin/vendor/plugins/translation/dict_en_zh.zdict",
        ),
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
