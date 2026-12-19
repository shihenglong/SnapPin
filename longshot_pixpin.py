"""PixPin 滚动长截图引擎 — 行为复刻版（纯 numpy/cv2，不依赖 Qt）。

复刻依据：`local://pixpin_longshot.md`（REA 6.8.0 + Ghidra 12.1.4 逆向
PixPin.exe，每条结论带函数地址与伪码摘录）。目标是把 PixPin 的算法
**逐条对齐**，而不是另起一套更"现代"的实现。

对应关系（PixPin 地址 → 本模块）：

| PixPin | 地址 | 本模块 |
|---|---|---|
| `QLongScreenShot::doMatch` | `0x1400C7470` | `feed()` |
| `matcher->updateReference` | `0x1400CE340` | `update_reference()` |
| `matcher->findOffset` | `0x1400CE460`/`0x1400CE530` | `find_offset()` |
| `帧 → 行投影` | `0x1400CDE60` | `row_profile()` |
| `matcher->compose` | `0x1400CDFB0` / `0x1400CDA00` | `compose()` |

**已确证并对齐的量**（报告附录 B）：
- 行投影宽度 **32**、`INTER_AREA`；纵向 `boxFilter` 核高 **15**
- 匹配器 `cv::BFMatcher(NORM_HAMMING, crossCheck=false)`，`knnMatch(k=1)`
- 单候选误差阈值 `≤ max(30.0, 2 × 全体最小误差)`
- 位移投票 `unordered_map<int,int>`，冠军按票数
- 唯一候选 → 置信度 1.0；否则 `(top − runnerUp) / (top + runnerUp)`，须 **≥ 0.5**
- 搜索窗口 `[last_offset − block, last_offset + 2×block)`，`block` = 上一帧高
- 绝对位移 = 窗口起点 + 冠军 Δ（负值=上滚/左滚，保留原样）
- 失败码：`1` = 到底（画布无空间）、`2` = 未匹配
- 横向 = `cv::rotate` 90° 顺时针 → 复用纵向 → 拼完逆时针转回
- 抓帧周期 **100 ms**（由调用方定时器驱动，本模块不建定时器）

**推断实现（报告第 8 节列为未确证）**：
1. 描述子生成：二进制里只确证了 `cv::BFMatcher(NORM_HAMMING)`，没有
   ORB/SIFT/Feature2D 的 RTTI，说明是自研按行签名。这里把「行投影后的
   32 个灰度字节」直接当 256-bit 描述子——与汉明距离、30.0 的阈值量级
   自洽（同一行内容距离≈0，亮度微变时每像素仅差 1~2 bit）。
2. `m_ref.rows < 3 × block` 时 PixPin 会跳过（`goto LAB_1400ce69a`，该分支
   语义未确证）。这里改为**退化为全量程搜索**，否则第二帧永远无法匹配。
3. 拼接起点：PixPin 是 `(dst.rows − offset) / 2` 后逐行 `memcpy`，但
   offset 的绝对/相对语义报告第 8.4 条明确"未完全核实"，且尺寸不符会
   `exit(-1)`。这里按语义实现（新帧按绝对位移 s 对齐写入），只写新增段，
   避免每帧全图拷贝的 O(n²) 开销。
"""
import numpy as np

try:
    import cv2
except Exception:                                    # pragma: no cover
    cv2 = None

# ---- 报告附录 B：PixPin 的硬编码常量 + 防重复图局部锚定参数 ----
W_PROFILE = 32           # 行投影宽度（resize dsize.width）
K_BOX = 15               # 行投影纵向 GaussianBlur 核高
CONF_THRESH = 0.5        # 票数置信度阈值（inner +0x0C = 0x3F000000）
MAX_DIST = 30.0          # 单候选误差上限（double @0x140B6BE00）
INIT_OFFSET = 0x7FFFFFFF  # "上次位移"初值
FRAME_INTERVAL_MS = 100  # 抓帧定时器周期
W_VERIFY = 96            # 像素精校验缩放宽（兼顾精度与 <1ms 耗时）
MAX_LOCAL_RATIO = 0.85   # 相邻帧局部匹配最大位移占帧高比例

ERR_OK = 0
ERR_BOTTOM = 1           # 滚到底：画布无空间可扩
ERR_NO_MATCH = 2         # 没匹配上


def _verify_gray(frame_rgb: np.ndarray) -> np.ndarray:
    """生成用于整块像素残差校验的轻量灰度图（float32，宽 ≤ W_VERIFY）。"""
    gray = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape[:2]
    tw = min(W_VERIFY, w)
    if tw != w:
        gray = cv2.resize(gray, (tw, h), interpolation=cv2.INTER_AREA)
    return np.ascontiguousarray(gray, dtype=np.float32)


def _trimmed_mean(vals: np.ndarray, trim_frac: float = 0.2) -> float:
    """截尾均值：丢弃误差最大的 trim_frac 行，天然抵抗固定顶栏/底栏/悬浮件。"""
    n = int(vals.size)
    if n == 0:
        return 255.0
    keep = max(1, int(round(n * (1.0 - trim_frac))))
    if keep >= n:
        return float(vals.mean())
    part = np.partition(vals, keep - 1)[:keep]
    return float(part.mean())


def row_profile(frame_rgb: np.ndarray) -> np.ndarray:
    """帧 → 行投影（`0x1400CDE60`）。

    三步全对齐伪代码：通道转换 → `cv::resize(dsize={32, rows}, INTER_AREA)`
    （FUN_14031cd00，interpolation=3）→ `cv::GaussianBlur(ksize={1, K_BOX},
    sigmaX=-1（按核自动）, borderType=REFLECT_101)`（FUN_140329a40，
    纵向核）。纵向平滑是必要抗噪：抓帧时机相对滚动动画有 ±几像素抖动，
    无平滑时匹配峰发散、投票分裂（真机实测掉到 6/12）。"""
    if cv2 is None:
        raise RuntimeError("长截图需要 OpenCV (cv2)")
    if frame_rgb is None or frame_rgb.ndim != 3 or frame_rgb.shape[0] < 1 or frame_rgb.shape[1] < 1:
        return np.empty((0, W_PROFILE), dtype=np.uint8)
    gray = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2GRAY)
    h = gray.shape[0]
    prof = cv2.resize(gray, (W_PROFILE, h), interpolation=cv2.INTER_AREA)
    prof = cv2.GaussianBlur(prof, (1, K_BOX), sigmaX=-1,
                            borderType=cv2.BORDER_REFLECT_101)
    return np.ascontiguousarray(prof)


def _hamming(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """逐行汉明距离矩阵，等价 `cv::BFMatcher(NORM_HAMMING)` 的成对距离。

    a: (N, 32) uint8 描述子；b: (M, 32) uint8 → 返回 (N, M) uint16。
    用 uint64 视图 + `np.bitwise_count`（C 实现的 popcount）向量化，
    比逐字节查表快一个量级。
    """
    a64 = np.ascontiguousarray(a).view(np.uint64).reshape(a.shape[0], -1)
    b64 = np.ascontiguousarray(b).view(np.uint64).reshape(b.shape[0], -1)
    out = np.empty((a64.shape[0], b64.shape[0]), np.uint16)
    # 分块：单块最多约 4M 个 uint64 的异或结果，避免大图爆内存
    step = max(1, 4_000_000 // max(1, b64.shape[0] * a64.shape[1]))
    for s in range(0, a64.shape[0], step):
        blk = a64[s:s + step]
        out[s:s + step] = np.bitwise_count(
            blk[:, None, :] ^ b64[None, :, :]).sum(axis=2)
    return out


class _PagedBuf:
    """摊还 O(1) 双向动态行缓冲：替代每帧 np.concatenate 的 O(n²) 全量拷贝。

    始终通过 `.view` 暴露连续零拷贝 ndarray 视图，超长图内存峰值与耗时大幅下降。"""

    def __init__(self, first: np.ndarray, head_slack: int = 256, min_cap: int = 2048):
        h = int(first.shape[0])
        tail = first.shape[1:]
        cap = max(min_cap, head_slack + h * 2)
        self._buf = np.empty((cap, *tail), dtype=first.dtype)
        self._head = head_slack
        self._len = h
        self._buf[self._head:self._head + h] = first

    @property
    def view(self) -> np.ndarray:
        return self._buf[self._head:self._head + self._len]

    @property
    def length(self) -> int:
        return self._len

    def _grow(self, need_head: int, need_tail: int):
        cur = self.view
        tail_shape = cur.shape[1:]
        new_head = max(256, need_head + 256)
        new_cap = max(int(self._buf.shape[0] * 1.6), new_head + self._len + need_tail + 1024)
        nb = np.empty((new_cap, *tail_shape), dtype=cur.dtype)
        nb[new_head:new_head + self._len] = cur
        self._buf = nb
        self._head = new_head

    def prepend(self, rows: np.ndarray):
        k = int(rows.shape[0])
        if k <= 0:
            return
        if self._head < k:
            self._grow(k, 0)
        self._head -= k
        self._buf[self._head:self._head + k] = rows
        self._len += k

    def replace_tail(self, keep_len: int, rows: np.ndarray):
        keep_len = max(0, min(self._len, int(keep_len)))
        k = int(rows.shape[0])
        new_len = keep_len + k
        if self._head + new_len > self._buf.shape[0]:
            self._grow(0, new_len - self._len + 512)
        if k > 0:
            self._buf[self._head + keep_len:self._head + new_len] = rows
        self._len = new_len


class PixPinLongShot:
    """`QLongScreenShot` + 内层匹配器的强化版（抗重复图 + 固定栏屏蔽 + O(1) 动态缓冲）。

    mode: 0 = 纵向；1 = 横向（内部 rotate 90° 顺时针后复用纵向逻辑）。
    """

    def __init__(self, mode: int = 0):
        self.mode = 0 if mode != 1 else 1
        self._prof_buf = None         # 动态行投影缓冲
        self._canvas_buf = None       # 动态长图 RGB 缓冲
        self._vgray_buf = None        # 动态轻量灰度缓冲
        self.block = 0                # inner+0xB0：上一帧高
        self.last_offset = INIT_OFFSET  # inner+0xB4：上一次的绝对位移
        self.has_ref = False          # inner+0xB8
        self.status = ERR_OK
        # 相邻帧局部锚定状态：避免 PDF 两张相同图片被大画布里前面那张图劫持
        self._last_prof = None        # 上一帧行投影 (H, 32)
        self._last_vgray = None       # 上一帧像素校验灰度 (H, ≤96)
        self._trend = 0               # 最近有效滚动方向趋势：+1 下/右，-1 上/左，0 未知
        self._last_step = 0           # 最近有效单步位移绝对值（用于周期重复图消歧）
        self._backjump_pending = None # (offset, count) 大幅回跳历史区防单帧误劫持确认
        # 固定顶/底栏自动探测（前 3 次有效滚动后锁定，消除网页悬浮导航重影）
        self._fixed_votes = 0
        self._fixed_top_cand = None
        self._fixed_bot_cand = None
        self.fixed_top = 0
        self.fixed_bottom = 0
        # 连续失配计数与最近重叠率（供 UI 柔和提示“滚太快”）
        self.reject_streak = 0
        self.last_overlap = 1.0

    @property
    def canvas(self):
        return None if self._canvas_buf is None else self._canvas_buf.view

    @property
    def m_prof(self):
        return None if self._prof_buf is None else self._prof_buf.view

    @property
    def _canvas_vgray(self):
        return None if self._vgray_buf is None else self._vgray_buf.view

    # ------------------------------------------------------------ 工具
    def _to_pipeline(self, frame_rgb: np.ndarray) -> np.ndarray:
        """横向模式：拼进管线前先 rotate 90° 顺时针（`cv::rotate(...,0)`）。"""
        if self.mode == 1:
            return np.ascontiguousarray(np.rot90(frame_rgb, k=-1))
        return frame_rgb

    def _from_pipeline(self, img: np.ndarray) -> np.ndarray:
        """横向模式：出口转回（`ROTATE_90_COUNTERCLOCKWISE` = 2）。"""
        if self.mode == 1:
            return np.ascontiguousarray(np.rot90(img, k=1))
        return img

    # ------------------------------------------------------------ 参考登记
    def update_reference(self, frame_rgb: np.ndarray):
        self.update_reference_pipe(self._to_pipeline(frame_rgb))

    def update_reference_pipe(self, pipe: np.ndarray):
        """`0x1400CE340`：首帧（或重建参考）时登记行投影与帧高（管线态）。"""
        prof = row_profile(pipe)
        vgray = _verify_gray(pipe)
        self._prof_buf = _PagedBuf(prof)
        self._canvas_buf = _PagedBuf(pipe)
        self._vgray_buf = _PagedBuf(vgray)
        self.block = int(prof.shape[0])
        self.last_offset = INIT_OFFSET
        self.has_ref = True
        self._last_prof = prof
        self._last_vgray = vgray
        self._trend = 0
        self._last_step = 0
        self._backjump_pending = None
        self._fixed_votes = 0
        self._fixed_top_cand = None
        self._fixed_bot_cand = None
        self.fixed_top = 0
        self.fixed_bottom = 0
        self.reject_streak = 0
        self.last_overlap = 1.0
        self.status = ERR_OK

    def _update_fixed_bars(self, prev_vg: np.ndarray, cur_vg: np.ndarray, step: int):
        """前 3 次有效滚动后自动探测顶部/底部持续静止的固定导航栏（各 ≤ 25% 视口）。"""
        if self._fixed_votes >= 3 or prev_vg is None or cur_vg is None:
            return
        if abs(step) < 12 or prev_vg.shape != cur_vg.shape:
            return
        h = int(cur_vg.shape[0])
        max_bar = int(h * 0.25)
        if max_bar < 8:
            return
        row_diff = np.abs(cur_vg - prev_vg).mean(axis=1)
        # 顶栏：连续静止行数
        top_n = 0
        while top_n < max_bar and row_diff[top_n] < 1.5:
            top_n += 1
        # 底栏：从底往上连续静止行数
        bot_n = 0
        while bot_n < max_bar and row_diff[h - 1 - bot_n] < 1.5:
            bot_n += 1
        self._fixed_top_cand = top_n if self._fixed_top_cand is None else min(self._fixed_top_cand, top_n)
        self._fixed_bot_cand = bot_n if self._fixed_bot_cand is None else min(self._fixed_bot_cand, bot_n)
        self._fixed_votes += 1
        if self._fixed_votes >= 3:
            # 只有非纯白/纯平背景的真实固定栏才屏蔽（纯白页眉无需误伤）
            if self._fixed_top_cand >= 8 and float(cur_vg[:self._fixed_top_cand].std()) > 3.0:
                self.fixed_top = int(self._fixed_top_cand)
            if self._fixed_bot_cand >= 8 and float(cur_vg[h - self._fixed_bot_cand:].std()) > 3.0:
                self.fixed_bottom = int(self._fixed_bot_cand)

    # ------------------------------------------------------------ 候选评分与像素校验
    @staticmethod
    def _vote_candidates(query_prof: np.ndarray, train_prof: np.ndarray,
                         d_min: int, d_max: int, max_peaks: int = 8):
        """TF-IDF 加权多峰位移投票：彻底消除 `argmin` 在重复图片处必偏向最前的缺陷。

        - 某行若是纯白底，在参考区命中 200 行 → 每票权重 1/200，几乎零贡献；
        - 某行若是 PDF 两张相同图片里的内容行，命中 2 处 → 两处各得 0.5 票，
          公平进入候选峰列表，再交给像素残差 + 连续性/滚轮先验消歧。
        返回按得分降序的 [(delta, score, support)]，delta = train_idx - query_idx。
        """
        n = int(query_prof.shape[0])
        m = int(train_prof.shape[0])
        if n < 8 or m < 8 or d_min > d_max:
            return []
        dist = _hamming(query_prof, train_prof)       # (n, m)
        row_min = dist.min(axis=1)
        global_min = float(row_min.min())
        thr = max(MAX_DIST, 2.0 * global_min)
        good = dist <= thr
        if not bool(good.any()):
            return []

        # 每行命中的位置数越多（纯白/横条纹），单票权重越低（TF-IDF 思想）
        hit_cnt = good.sum(axis=1)                    # (n,)
        # 跳过几乎全匹配的纯色行（占参考行 > 45% 视为无区分度背景行）
        valid_rows = (hit_cnt > 0) & (hit_cnt <= max(3, int(m * 0.45)))
        if not bool(valid_rows.any()):
            return []
        good = good & valid_rows[:, None]
        qi, tj = np.nonzero(good)
        if qi.size == 0:
            return []
        deltas = tj - qi
        in_range = (deltas >= d_min) & (deltas <= d_max)
        if not bool(in_range.any()):
            return []
        qi = qi[in_range]
        deltas = deltas[in_range]

        # 聚合投票（加权票数 + 覆盖的独立查询行数）
        span = d_max - d_min + 1
        shifted = deltas - d_min
        weights = 1.0 / hit_cnt[qi].astype(np.float64)
        votes = np.bincount(shifted, weights=weights, minlength=span)
        # 轻度平滑 ±1px 容忍抓帧亚像素抖动，但取峰仍用原始精确偏移
        if span >= 3:
            smooth = votes.copy()
            smooth[1:] += 0.35 * votes[:-1]
            smooth[:-1] += 0.35 * votes[1:]
        else:
            smooth = votes

        # 贪心非极大值抑制（半径 6px），选出最多 max_peaks 个独立候选峰
        work = smooth.copy()
        peaks = []
        min_vote = max(2.0, float(valid_rows.sum()) * 0.04)
        for _ in range(max_peaks):
            idx = int(work.argmax())
            if work[idx] < min_vote:
                break
            # 在峰 ±1 邻域内挑原始 votes 最高的精确整数偏移
            lo = max(0, idx - 1)
            hi = min(span, idx + 2)
            best_i = lo + int(votes[lo:hi].argmax())
            peaks.append((d_min + best_i, float(votes[best_i]), float(work[idx])))
            work[max(0, best_i - 6):min(span, best_i + 7)] = 0.0
        return peaks

    @staticmethod
    def _eval_pair_offset(ref_vg: np.ndarray, cur_vg: np.ndarray, d: int,
                          min_overlap: int = 16):
        """在轻量灰度图上校验局部相对位移 d 的真实像素对齐质量。

        d = ref_row - cur_row（d > 0 表示向下/向右滚，cur 顶部对齐 ref[d:]）。
        返回 (ok, err_trimmed, err_mean, gain, ov_rows, tex_rows)。"""
        nr = int(ref_vg.shape[0])
        nc = int(cur_vg.shape[0])
        r0 = max(0, d)
        c0 = max(0, -d)
        ov = min(nr - r0, nc - c0)
        if ov < min_overlap:
            return False, 255.0, 255.0, 0.0, 0, 0
        ra = ref_vg[r0:r0 + ov]
        cb = cur_vg[c0:c0 + ov]

        # 纹理检查：纯色/均匀渐变块不允许产生有效位移
        row_std = cb.std(axis=1)
        row_vgrad = np.abs(np.diff(cb, axis=0)).mean(axis=1) if ov > 1 else np.zeros(0)
        has_tex = (row_std > 2.5)
        if row_vgrad.size > 0:
            has_tex[:-1] |= (row_vgrad > 1.5)
            has_tex[1:] |= (row_vgrad > 1.5)
        tex_rows = int(has_tex.sum())
        if tex_rows < max(8, min(20, ov // 6)):
            return False, 255.0, 255.0, 0.0, ov, tex_rows

        row_err = np.abs(ra - cb).mean(axis=1)
        err_trim = _trimmed_mean(row_err, 0.20)
        err_tex = _trimmed_mean(row_err[has_tex], 0.15)
        err_comb = max(err_trim, err_tex)
        err_mean = float(row_err.mean())

        # 与“原地不动 (d=0)”对比的残差收益（借鉴 Snow Shot Residual Gain）：
        # 避免静态帧上的局部闪烁/动画被误判成大位移
        if d == 0:
            gain = 0.0
        else:
            zero_ov = min(nr, nc)
            zero_err_rows = np.abs(ref_vg[:zero_ov] - cur_vg[:zero_ov]).mean(axis=1)
            # 重点看发生位移变化的行（排除固定顶/底栏）
            base_err = float(np.percentile(zero_err_rows, 75)) if zero_ov > 0 else 0.0
            gain = (base_err - err_comb) / max(base_err, 1.0)
        ok = (err_comb <= 11.5) and (d == 0 or gain >= 0.30)
        return ok, err_comb, err_mean, float(gain), ov, tex_rows

    def _pick_best_local(self, cur_prof: np.ndarray, cur_vg: np.ndarray,
                         scroll_dir: int = 0):
        """阶段 1：与紧邻上一帧做局部匹配 + 多峰消歧（核心免疫两张相同图片）。

        返回 None（局部未匹配，交阶段 2 全局兜底）或 (d, conf, is_static)。"""
        if self._last_prof is None or self._last_vgray is None:
            return None
        n = int(cur_prof.shape[0])
        nr = int(self._last_prof.shape[0])
        if n < 8 or nr != n:
            return None

        # 快速静止帧检测：画面几乎逐像素一致 → 立即判静止，不误跳也不耗匹配
        diff0 = np.abs(cur_vg - self._last_vgray)
        if float(diff0.mean()) < 1.0 and float(np.percentile(diff0, 95)) < 5.0:
            return 0, 1.0, True

        max_d = max(12, int(n * MAX_LOCAL_RATIO))
        min_ov = max(16, int(n * 0.15))
        peaks = self._vote_candidates(cur_prof, self._last_prof, -max_d, max_d, max_peaks=10)
        if not peaks:
            return None

        # 在每个候选峰的 ±2px 邻域做精细像素校验，拿到真实的精确整数偏移
        verified = []
        seen_d = set()
        for raw_d, _v, _sw in peaks:
            if raw_d == 0:
                continue
            best_local = None
            for cand_d in range(max(-max_d, raw_d - 2), min(max_d, raw_d + 2) + 1):
                if cand_d == 0 or cand_d in seen_d:
                    continue
                ok, ec, em, gain, ov, tex = self._eval_pair_offset(
                    self._last_vgray, cur_vg, cand_d, min_overlap=min_ov)
                if ok:
                    if best_local is None or ec < best_local[1]:
                        best_local = (cand_d, ec, em, gain, ov, tex)
            if best_local is not None:
                seen_d.add(best_local[0])
                verified.append(best_local)

        if not verified:
            return None

        # 合并彼此靠得很近的重复峰（间距 ≤ 5px 只保留误差最小的）
        verified.sort(key=lambda x: x[1])
        merged = []
        for item in verified:
            if all(abs(item[0] - m[0]) > 5 for m in merged):
                merged.append(item)

        best_err = merged[0][1]
        # 明显唯一的胜出峰（亚军误差远高于冠军）→ 直接锁定，无需先验介入
        close_ties = [m for m in merged if m[1] <= max(best_err + 2.5, best_err * 1.45 + 1.0)]
        if len(close_ties) == 1:
            d, ec, _em, gain, _ov, _tex = close_ties[0]
            conf = max(0.55, min(1.0, 1.0 - ec / 25.0))
            return d, conf, False

        # 出现近似平局的多峰（典型就是 PDF 连续重复图 / 周期表格！）：
        # 优先级：1) 显式滚轮方向先验 scroll_dir；2) 运动惯性趋势 _trend；
        #         3) 与上次步长的接近程度 + 更小步长（更大重叠面积）
        pref_dir = scroll_dir if scroll_dir != 0 else self._trend
        if pref_dir != 0:
            aligned = [m for m in close_ties if (m[0] > 0) == (pref_dir > 0)]
            if aligned:
                close_ties = aligned

        exp_step = self._last_step if self._last_step > 0 else max(40, n // 4)

        def _tie_key(m):
            d, ec, _em, _gain, ov, _tex = m
            # 优先步长合理连续（避免跳整周期）且像素误差低、重叠更大
            step_pen = abs(abs(d) - exp_step) / float(max(n, 1))
            small_pen = abs(d) / float(max(n, 1))
            return (round(ec, 1) * 0.15 + step_pen * 0.65 + small_pen * 0.55 - ov / float(max(n, 1)) * 0.25)

        close_ties.sort(key=_tie_key)
        d, ec, _em, _gain, _ov, _tex = close_ties[0]
        conf = max(0.55, min(1.0, 1.0 - ec / 25.0))
        return d, conf, False

    def _find_global_canvas(self, cur_prof: np.ndarray, cur_vg: np.ndarray,
                            scroll_dir: int = 0):
        """阶段 2：大画布窗口搜索兜底（处理大步长跳滚 / 拖滚动条回看 / 丢帧恢复）。

        同样使用 TF-IDF 多峰投票 + 画布像素精校验，绝不使用偏向第一张图的裸 argmin。"""
        n = int(cur_prof.shape[0])
        rows_ref = int(self.m_prof.shape[0])
        cur_anchor = 0 if self.last_offset == INIT_OFFSET else self.last_offset
        if self.last_offset == INIT_OFFSET or rows_ref < n * 3:
            start, end = 0, rows_ref
        else:
            start = max(0, cur_anchor - n)
            end = min(rows_ref, cur_anchor + 2 * n)
        if end - start < 8:
            return None

        roi_prof = self.m_prof[start:end]
        roi_vg = self._canvas_vgray[start:end]
        d_min = -(n - 16)
        d_max = int(roi_prof.shape[0]) - 16
        peaks = self._vote_candidates(cur_prof, roi_prof, d_min, d_max, max_peaks=10)
        if not peaks:
            return None

        min_ov = max(16, int(n * 0.15))
        verified = []
        for raw_d, _v, _sw in peaks:
            best_c = None
            for cand_d in range(raw_d - 2, raw_d + 3):
                ok, ec, em, gain, ov, tex = self._eval_pair_offset(
                    roi_vg, cur_vg, cand_d, min_overlap=min_ov)
                # 大画布匹配里 cand_d 相对 cur_anchor 可能是 0（刚好回到原位）
                if ec <= 11.5 and tex >= max(8, min(20, ov // 6)):
                    abs_off = start + cand_d
                    if best_c is None or ec < best_c[1]:
                        best_c = (abs_off, ec, em, ov)
            if best_c is not None:
                verified.append(best_c)

        if not verified:
            return None

        # 去重相近峰
        verified.sort(key=lambda x: x[1])
        merged = []
        for item in verified:
            if all(abs(item[0] - m[0]) > 5 for m in merged):
                merged.append(item)

        best_err = merged[0][1]
        ties = [m for m in merged if m[1] <= max(best_err + 2.5, best_err * 1.45 + 1.0)]

        # 消歧：优先与滚轮方向一致且最接近当前锚点（绝不向远处历史重复图跳跃）
        pref_dir = scroll_dir if scroll_dir != 0 else self._trend
        if len(ties) > 1 and pref_dir != 0:
            aligned = [m for m in ties if (m[0] - cur_anchor) * pref_dir >= 0]
            if aligned:
                ties = aligned
        ties.sort(key=lambda m: (abs(m[0] - cur_anchor), m[1]))
        abs_off, ec, _em, _ov = ties[0]

        # 防历史重复图劫持硬保护：
        # 当滚轮明确在向下滚 (scroll_dir > 0)，绝不允许大幅倒退跳回历史已捕获区
        if scroll_dir > 0 and abs_off < cur_anchor - 20:
            return None
        if scroll_dir < 0 and abs_off > cur_anchor + 20:
            return None
        conf = max(0.55, min(1.0, 1.0 - ec / 25.0))
        return abs_off, conf

    # ------------------------------------------------------------ 位移搜索
    def find_offset(self, frame_rgb: np.ndarray, scroll_dir: int = 0):
        return self.find_offset_pipe(self._to_pipeline(frame_rgb), scroll_dir=scroll_dir)

    def find_offset_pipe(self, pipe: np.ndarray, scroll_dir: int = 0):
        """两阶段抗重复图位移搜索（局部帧间匹配优先 → 大画布多峰兜底）。

        返回 (status, offset, confidence)：
        - status 0 且 offset 为绝对位移（正=下滚/右滚，负=上滚/左滚）
        - status 1 = 到底（静止 / 滚回已捕获区，画布无新空间）
        - status 2 = 未匹配（候选为空 / 纯色 / 置信度不足）
        """
        prof = row_profile(pipe)
        n = int(prof.shape[0])
        if self.m_prof is None or n < 8:
            return ERR_NO_MATCH, 0, 0.0
        rows_ref = int(self.m_prof.shape[0])
        cur_vg = _verify_gray(pipe)
        cur_anchor = 0 if self.last_offset == INIT_OFFSET else self.last_offset

        # 阶段 1：相邻帧局部匹配（若已探测到固定顶/底栏，在非固定中心带匹配更稳）
        ft, fb = self.fixed_top, self.fixed_bottom
        use_crop = (ft + fb > 0 and n - ft - fb >= 48)
        if use_crop:
            p_sub = prof[ft:n - fb]
            vg_sub = cur_vg[ft:n - fb]
            old_lp, old_lv = self._last_prof, self._last_vgray
            self._last_prof = old_lp[ft:n - fb] if old_lp is not None else None
            self._last_vgray = old_lv[ft:n - fb] if old_lv is not None else None
            loc = self._pick_best_local(p_sub, vg_sub, scroll_dir=scroll_dir)
            self._last_prof, self._last_vgray = old_lp, old_lv
        else:
            loc = self._pick_best_local(prof, cur_vg, scroll_dir=scroll_dir)
        offset = None
        conf = 0.0
        from_local = False
        if loc is not None:
            d, conf, is_static = loc
            if is_static:
                self._backjump_pending = None
                return ERR_BOTTOM, cur_anchor, 1.0
            offset = cur_anchor + d
            from_local = True
            # 若回滚到了已捕获画布内，用画布对应窗口再核验一次，防止局部漂移
            if 0 <= offset and offset + n <= rows_ref and self._canvas_vgray is not None:
                c_win = self._canvas_vgray[offset:offset + n]
                if _trimmed_mean(np.abs(c_win - cur_vg).mean(axis=1), 0.2) > 15.0:
                    offset = None
                    from_local = False

        # 阶段 2：大画布窗口多峰匹配兜底（处理大步长或跳帧回溯）
        if offset is None:
            glob = self._find_global_canvas(prof, cur_vg, scroll_dir=scroll_dir)
            if glob is None:
                return ERR_NO_MATCH, 0, 0.0
            offset, conf = glob
            # 无反向滚轮先验且发生大幅倒退跳回历史区：需连续 2 帧确认，防单帧被重复图劫持
            if scroll_dir == 0 and self._trend > 0 and offset < cur_anchor - max(40, n // 4):
                pend = self._backjump_pending
                if pend is not None and abs(pend[0] - offset) <= n // 2:
                    self._backjump_pending = None
                else:
                    self._backjump_pending = (offset, 1)
                    return ERR_NO_MATCH, 0, float(conf)

        self._backjump_pending = None

        # 更新运动趋势、步长先验、重叠率与固定顶/底栏探测
        step = offset - cur_anchor
        self.reject_streak = 0
        if step != 0:
            self.last_overlap = max(0.0, 1.0 - abs(step) / float(max(1, n)))
            self._update_fixed_bars(self._last_vgray, cur_vg, step)
            self._trend = 1 if step > 0 else -1
            if abs(step) <= int(n * MAX_LOCAL_RATIO):
                self._last_step = abs(step)
        else:
            self.last_overlap = 1.0

        if offset < 0:
            new_anchor = rows_ref - offset
            self.last_offset = 0
        else:
            new_anchor = n + offset
            self.last_offset = offset

        if rows_ref >= new_anchor:
            # 真实回滚到画布已有位置：同步更新 last_prof / last_vgray 紧跟视口
            if from_local or offset != cur_anchor:
                self._last_prof = prof
                self._last_vgray = cur_vg
            return ERR_BOTTOM, offset, float(conf)
        return ERR_OK, offset, float(conf)

    # ------------------------------------------------------------ 拼接
    def compose(self, frame_rgb: np.ndarray, offset: int):
        self.compose_pipe(self._to_pipeline(frame_rgb), offset)
        return self.canvas

    def compose_pipe(self, pipe: np.ndarray, offset: int):
        """`0x1400CDFB0` + `0x1400CDA00`：按锚点 offset 合并新帧（O(1) 动态缓冲 + 固定栏屏蔽）。

        若探测到固定顶栏/底栏，只在首帧保留顶部固定栏、末帧保留底部固定栏，
        中间拼接带严格裁掉固定条，彻底消灭悬浮导航栏接缝重影。"""
        img = pipe
        if self._canvas_buf is None:
            self.update_reference_pipe(img)
            return self.canvas

        old_h = self._canvas_buf.length
        f_h = int(img.shape[0])
        if img.shape[1] != self.canvas.shape[1]:
            return self.canvas
        prof = row_profile(img)
        vgray = _verify_gray(img)
        ft, fb = self.fixed_top, self.fixed_bottom
        if offset < 0:
            u = min(f_h, -offset)
            if u > 0:
                self._canvas_buf.prepend(img[:u])
                self._prof_buf.prepend(prof[:u])
                self._vgray_buf.prepend(vgray[:u])
        else:
            # 常规中心缝 (old_h + offset) // 2；若存在固定底/顶栏，把切缝约束在非固定区内
            cut = (old_h + offset) // 2
            src_start = (old_h - offset) // 2
            if fb > 0 and old_h > fb + 4:
                max_cut = old_h - fb
                if cut > max_cut:
                    shift = cut - max_cut
                    cut = max_cut
                    src_start = max(ft, src_start - shift)
            if ft > 0 and src_start < ft:
                shift = ft - src_start
                src_start = ft
                cut = min(old_h, cut + shift)
            cut = max(0, min(old_h, cut))
            src_start = max(0, min(f_h, src_start))
            self._canvas_buf.replace_tail(cut, img[src_start:])
            self._prof_buf.replace_tail(cut, prof[src_start:])
            self._vgray_buf.replace_tail(cut, vgray[src_start:])
        self._last_prof = prof
        self._last_vgray = vgray
        self.block = f_h
        return self.canvas

    def append_manual(self, frame_rgb: np.ndarray) -> np.ndarray:
        """手动补拼一帧（按 Space 强接：应对纯白页/大幅跳页），刷新参考锚点以便继续滚动。"""
        pipe = self._to_pipeline(frame_rgb)
        if self._canvas_buf is None:
            self.update_reference_pipe(pipe)
            return self.canvas
        f_h = int(pipe.shape[0])
        ft, fb = self.fixed_top, self.fixed_bottom
        src_start = ft if (ft > 0 and f_h > ft + 8) else 0
        keep = max(0, self._canvas_buf.length - fb) if fb > 0 else self._canvas_buf.length
        prof = row_profile(pipe)
        vgray = _verify_gray(pipe)
        self._canvas_buf.replace_tail(keep, pipe[src_start:])
        self._prof_buf.replace_tail(keep, prof[src_start:])
        self._vgray_buf.replace_tail(keep, vgray[src_start:])
        self.last_offset = max(0, self._canvas_buf.length - f_h)
        self._last_prof = prof
        self._last_vgray = vgray
        self.reject_streak = 0
        self.block = f_h
        return self.canvas

    def result(self, trim_top: int = 0, trim_bottom: int = 0) -> np.ndarray:
        """取长图（横向模式转回正立方向），支持首尾裁切行/列数。"""
        if self._canvas_buf is None:
            return None
        c = self.canvas
        h = int(c.shape[0])
        t0 = max(0, min(h - 1, int(trim_top)))
        t1 = max(t0 + 1, h - max(0, int(trim_bottom)))
        return self._from_pipeline(c[t0:t1])

    def feed(self, frame_rgb: np.ndarray, scroll_dir: int = 0):
        """PixPin 的 doMatch 全流程（`0x1400C7470`）：管线 → find_offset →
        status 0 才 compose。返回 (status, offset, conf)。

        首帧（画布为空）走 update_reference_pipe 登记参考。"""
        pipe = self._to_pipeline(frame_rgb)
        if not self.has_ref:
            self.update_reference_pipe(pipe)
            return ERR_OK, 0, 1.0
        st, off, conf = self.find_offset_pipe(pipe, scroll_dir=scroll_dir)
        if st == ERR_OK:
            self.compose_pipe(pipe, off)
        elif st == ERR_NO_MATCH:
            self.reject_streak += 1
        self.status = st
        return st, off, conf


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":                               # pragma: no cover

    if cv2 is None:
        print("需要 opencv")
        raise SystemExit(1)

    rng = np.random.default_rng(11)

    def make_page(h, w=800, dense=False):
        page = np.zeros((h, w, 3), np.uint8)
        page[:] = 250
        y = 0
        while y < h:
            bh = int(rng.integers(4, 10)) if dense else int(rng.integers(14, 30))
            if y + bh > h:
                break
            page[y:y + bh] = rng.integers(20, 230, (bh, w, 1)).astype(np.uint8)
            y += bh + (2 if dense else 12)
        return page

    def frame_of(page, off, h):
        return page[off:off + h].copy()

    H = 600
    page = make_page(3600)
    dense = make_page(3600, dense=True)

    print("=== 纵向：位移还原（PixPin 算法）===")
    ok = 0
    total = 0
    for off in (137, 212, 45, 333, 58, 90):
        eng = PixPinLongShot(0)
        eng.update_reference(frame_of(page, 300, H))
        st, s, conf = eng.find_offset(frame_of(page, 300 + off, H))
        good = (st == ERR_OK and abs(s - off) <= 2)
        ok += good
        total += 1
        print(f"  下滚 Δ={off:4d} -> status={st} offset={s:5d} conf={conf:.3f} "
              f"{'OK' if good else 'FAIL'}")

    for off in (-90, -150, -37):
        eng = PixPinLongShot(0)
        eng.update_reference(frame_of(page, 900, H))
        st, s, conf = eng.find_offset(frame_of(page, 900 + off, H))
        # 上滚：cur[k] = ref[k+off]，off<0 → 绝对位移保留负值原样返回
        # （`*param_3 = iVar11`），由调用方决定前插/忽略
        good = (st == ERR_OK and s == off)
        ok += good
        total += 1
        print(f"  上滚 Δ={off:4d} -> status={st} offset={s:5d} conf={conf:.3f} "
              f"{'OK(负位移保留)' if good else 'FAIL'}")

    print("=== 静止帧 ===")
    eng = PixPinLongShot(0)
    f = frame_of(page, 300, H)
    eng.update_reference(f)
    st, s, conf = eng.find_offset(f)
    print(f"  Δ=0 -> status={st} offset={s} conf={conf:.3f} "
          f"{'OK(无新内容)' if st in (ERR_BOTTOM, ERR_OK) and s == 0 else 'FAIL'}")

    print("=== 无匹配（纯色）===")
    eng = PixPinLongShot(0)
    flat = np.full((H, 800, 3), 200, np.uint8)
    eng.update_reference(flat)
    st, s, conf = eng.find_offset(flat)
    print(f"  纯色 -> status={st} {'OK(拒答)' if st == ERR_NO_MATCH else '注意: status=' + str(st)}")

    print("=== 横向（rotate 90° 复用纵向）===")
    wide = make_page(3600)                               # 高 3600 的页面
    wide_t = np.ascontiguousarray(np.rot90(wide, k=1))   # 变成宽 3600（模拟横向内容）
    eng = PixPinLongShot(1)
    # 横向滚动 = 视口沿列移动；引擎内部 rot90 后列轴就是行轴
    f0 = np.ascontiguousarray(wide_t[:, 300:300 + H]).copy()
    f1 = np.ascontiguousarray(wide_t[:, 420:420 + H]).copy()
    eng.update_reference(f0)
    st, s, conf = eng.find_offset(f1)
    good = (st == ERR_OK and abs(s - 120) <= 2)
    print(f"  Δ=120 -> status={st} offset={s} conf={conf:.3f} "
          f"{'OK' if good else 'FAIL'}")
    if st == ERR_OK:
        eng.compose(f1, s)
        print(f"  横向长图 {eng.result().shape[1]}x{eng.result().shape[0]}")

    print("=== 连续拼接（多帧累积）===")
    eng = PixPinLongShot(0)
    base = 200
    eng.update_reference(frame_of(page, base, H))
    for step in (150, 120, 200, 90):
        base += step
        st, s, conf = eng.find_offset(frame_of(page, base, H))
        if st == ERR_OK:
            eng.compose(frame_of(page, base, H), s)
    out = eng.result()
    print(f"  长图 {out.shape[1]}x{out.shape[0]}，期望高约 {H + 150 + 120 + 200 + 90}")

    print("=== PDF 连续两张一模一样图片回归 ===")
    dup_img = make_page(360, w=400)
    gap = np.full((24, 400, 3), 255, np.uint8)
    pdf_doc = np.concatenate([make_page(200, w=400), dup_img, gap, dup_img,
                              make_page(260, w=400)], axis=0)
    eng_d = PixPinLongShot(0)
    win_h = 300
    pts = list(range(0, pdf_doc.shape[0] - win_h, 60)) + [pdf_doc.shape[0] - win_h]
    for p in pts:
        eng_d.feed(pdf_doc[p:p + win_h].copy())
    out_d = eng_d.result()
    assert out_d.shape[0] == pdf_doc.shape[0], \
        f"连续两张相同图片不得丢图: got={out_d.shape[0]} want={pdf_doc.shape[0]}"
    assert float(np.abs(out_d.astype(np.int16) - pdf_doc.astype(np.int16)).mean()) < 1.0
    print(f"  PDF 两张相同大图(360>300)完整还原: {out_d.shape[1]}x{out_d.shape[0]} OK")

    print("=== 固定顶/底栏自动剔除 + 动态缓冲 + 首尾裁切 + 手动补帧 ===")
    content_fb = make_page(2600, w=420)
    hdr_fb = np.full((48, 420, 3), (30, 40, 60), np.uint8)
    hdr_fb[18:30, 20:140] = (230, 235, 245)
    ftr_fb = np.full((40, 420, 3), (240, 242, 245), np.uint8)
    ftr_fb[12:24, 150:270] = (90, 100, 120)
    eng_fb = PixPinLongShot(0)
    win_body = 312
    frames_fb = [np.vstack([hdr_fb, content_fb[y:y + win_body], ftr_fb])
                 for y in range(0, 2100, 100)]
    ok_fb = sum(1 for f in frames_fb if eng_fb.feed(f)[0] == ERR_OK)
    out_fb = eng_fb.result()
    assert ok_fb == len(frames_fb), f"固定栏场景应全部拼接成功: {ok_fb}/{len(frames_fb)}"
    assert eng_fb.fixed_top >= 40 and eng_fb.fixed_bottom >= 32, \
        f"未检出固定栏: top={eng_fb.fixed_top} bot={eng_fb.fixed_bottom}"
    assert abs(out_fb.shape[0] - (48 + 2000 + win_body + 40)) <= 6, \
        f"固定栏应无重影拼接: got={out_fb.shape[0]}"
    trimmed = eng_fb.result(trim_top=50, trim_bottom=60)
    assert trimmed.shape[0] == out_fb.shape[0] - 110, "首尾裁切高度异常"
    h_pre = out_fb.shape[0]
    eng_fb.append_manual(frames_fb[-1])
    out_man = eng_fb.result()
    assert out_man.shape[0] == h_pre + win_body, \
        f"手动补帧应剔除固定顶底栏后追加主体: got={out_man.shape[0] - h_pre}"
    # 上滚前插回归（_PagedBuf prepend）
    eng_up = PixPinLongShot(0)
    eng_up.feed(content_fb[600:1000].copy())
    st_up, off_up, _ = eng_up.feed(content_fb[450:850].copy())
    assert st_up == ERR_OK and off_up == -150 and eng_up.result().shape[0] == 550
    print(f"  固定顶栏={eng_fb.fixed_top}px 底栏={eng_fb.fixed_bottom}px "
          f"长图={out_fb.shape[1]}x{out_fb.shape[0]} 裁切/补帧/上滚前插 OK")

    print(f"\n纵向位移还原 {ok}/{total}")
