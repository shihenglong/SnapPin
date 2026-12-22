<div align="center">

# SnapPin

**轻量、开源、现代化的 Windows 桌面截图与效率工具箱**

截图与标注 · 滚动长截图 · PP-OCRv5 取字 · 原图/划词/实时翻译 · GIF 录制 · 剪贴板历史 · 本地密码快贴

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D4?style=flat-square&logo=windows)](https://github.com/shihenglong/SnapPin/releases/latest)
[![Python](https://img.shields.io/badge/Python-3.12%20%2B%20PySide6-3776AB?style=flat-square&logo=python&logoColor=white)](#从源码运行)
[![OCR](https://img.shields.io/badge/OCR-PP--OCRv5%20Mobile%20ONNX-10B981?style=flat-square)](#文字-ocrpp-ocrv5-三段管线)
[![Offline Dict](https://img.shields.io/badge/Offline%20Dict-3.83%20MB%20(398k)-6366F1?style=flat-square)](#原文翻译多引擎--超轻离线兜底)
[![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)](LICENSE)

[立即下载](#下载与更新windows) · [界面预览](#界面预览) · [核心特性](#核心特性) · [快捷键](#快捷键) · [从源码运行](#从源码运行) · [项目结构](#目录结构) · [联系与支持](#联系与支持)

</div>

---

**SnapPin** 使用 Python + PySide6 从零实现，融合了 **PixPin 的日常截图/贴图/长截图/OCR 体验** 与 **Ditto 的剪贴板历史与密码快贴工作流**：

- **完全本地化的高精度 OCR**：内置 **PP-OCRv5 Mobile**（中/英/繁/日单模型一体化，纯本地 ONNX 推理），支持竖排文字、深色模式自动反色、二维码识别及自然段/代码/表格版面还原。
- **开箱即用的多场景翻译**：支持整图无痕替换、贴图划词即译（带独立目标语言切换）、屏幕区域实时翻译；默认免 Key 在线直连（必应 / Google / MyMemory 三级容灾），断网无缝退化到仅 **3.83 MB** 的内置离线词典（彻底告别旧版 192 MB 翻译大包）。
- **丝滑稳定的滚动长截图**：双向拼接、150ms 顺滑自动滚动、重复图片/空白页 PDF 容错、远程屏幕兼容、首尾裁切与一键贴图翻译。
- **Apple 风格双主题 UI**：浅色 / 深色 / 自动跟随系统三态切换，设置中心、截图工具栏与剪贴板历史全面重构，零第三方图标库依赖。

---

## 下载与更新（Windows）

前往 [GitHub Releases](https://github.com/shihenglong/SnapPin/releases/latest) 下载便携绿色包 **`SnapPin-x.y.z-windows-x64.zip`**（约 **102 MB**，已内置 PP-OCRv5 OCR 模型与 3.83 MB 离线词典，不再区分标准版与 300 MB 大包），解压后直接运行 `SnapPin.exe`。

- **系统要求**：Windows 10 / 11 (x64)，免安装绿色运行。
- **使用提醒**：请先将 zip **完整解压到普通文件夹**再运行 `SnapPin.exe`，不要在压缩软件内直接双击（否则 `vendor/` 内的 OCR 模型与离线词典不会一起释放）。
- **Win11 智能应用控制提示**：未签名的开源程序在开启了「智能应用控制」的 Win11 电脑上可能被系统提示「无法验证其发布者」并阻止运行。可先右键 `SnapPin.exe` → 属性 → 勾选「解除锁定」；若仍被拦截，可在 Windows 安全中心 → 应用和浏览器控制 → 智能应用控制设置中关闭，或选择从源码运行（`python main.py`）。项目正在接入开源代码签名流程，详见下方 [代码签名政策](#代码签名政策code-signing-policy)。
- **自动更新**：启动后静默检查 GitHub Releases（可在「设置 → 关于」关闭或手动检查），后台下载并校验后一键替换重启。
- **数据隔离**：所有配置、剪贴板历史、密码库与缓存均保存在 `%APPDATA%\SnapPin`，升级或替换程序目录不会丢失任何数据。

---

## 界面预览

### Apple 风格设置中心（浅色 / 深色双主题）

> 左侧 22×22 彩色圆角图标导航 + 实时搜索过滤，支持浅色 / 深色 / 自动跟随 Windows 系统外观，底部「取消 / 应用 / 确定」统一提交。

![Apple 风格双主题设置中心](docs/img/settings.png)

### 核心场景一览

| 截图与标注（全新工具栏 / 框外点击扩展选区 / 实时尺寸） | 贴图取字与划词翻译（PP-OCRv5 高亮 + 独立语言切换） |
|---|---|
| ![截图与标注](docs/img/capture.png) | ![贴图取字与划词翻译](docs/img/pin_ocr.png) |
| **整图原文翻译（段落级无痕替换 / 保留代码块）** | **剪贴板历史（342×475 精简面板 + 0.5s 文本/图片悬停预览）** |
| ![整图原文翻译](docs/img/pin_translate.png) | ![剪贴板历史与悬停预览](docs/img/clip_history.png) |
| **滚动长截图（双向实时预览 + 悬浮专用工具栏）** | **GIF 录制预览（无阻塞编码 / 水波纹点击 / 钉图播放）** |
| ![滚动长截图](docs/img/longshot.png) | ![GIF 录制预览](docs/img/gif_record.png) |

---

## 核心特性

### 1. 滚动长截图（长网页 / 文档 / PDF 拼接）

- **双向实时拼接**：向下滚动追加新内容，向上回滚自动对齐或前插头部，已捕获区域零重复、零覆盖；同时支持横向滚动拼接。
- **重复图片 / PDF 场景防失效**：遇到 PDF 中连续两张相同图片、大段纯色留白或重复卡片时，通过纹理信息量与位移一致性仲裁，避免误判到底或提前中断。
- **150ms 丝滑自动滚动**：点击工具栏 `↑ / ↓` 启动自动滚动，开启时仅将指针定位一次至选区中心并原地注入滚轮，鼠标移出选区即自动暂停、移回继续，连续无新内容后自动收尾。
- **远程屏幕与多 DPI 兼容**：抓屏路径适配远程桌面（RDP）与高分屏缩放，长截图预览窗开启 `WDA_EXCLUDEFROMCAPTURE`（压在选区上也不会被拼进长图）。
- **防误触与首尾裁切**：进入长截图后选区冻结、背景恢复实时桌面；按一次 `Esc` 提示「再按一次 Esc 退出」防误触；支持 `Alt` 拖拽或 `[` / `]` 键实时裁切首尾多余页眉页脚。
- **一键流转**：支持直接复制、保存、钉到桌面，或「钉图并翻译」直接把整张长图译成目标语言。

<details>
<summary><b>展开查看：长截图位移匹配核心算法与 PixPin 对齐细节</b></summary>

引擎实现在 `longshot_pixpin.py`：

| 维度 | 实现细节 |
|---|---|
| 行特征投影 | 灰度化 → 横向压缩至 32 px（`INTER_AREA`）→ 纵向 `GaussianBlur(1×15)` |
| 逐行匹配 | `np.bitwise_count` 逐行汉明距离最近邻，单候选阈值 `≤ max(30, 2×最小距离)` |
| 位移投票与置信度 | `Δ = trainIdx − queryIdx` 众数投票；接受判据 `(top − 2nd) / (top + 2nd) ≥ 0.5` |
| 搜索窗口 | 连续滚动窗口 `[上次位移 − block, 上次位移 + 2×block)`，首帧及重复图场景动态退化保护 |
| 抓帧与预览 | 100ms 抓帧节拍、增量写入省去全图拷贝、`cv2.resize` 实时刷新预览与视口高亮框 |

</details>

---

### 2. 文字 OCR（PP-OCRv5 三段管线）

主路径采用进程内 **检测 → 裁块 → 小字超分 → 识别** 三段管线（`ocr_engine.py` + `ocr.py`），模型会话进程内缓存复用，首次预热后毫秒级响应：

- **PP-OCRv5 Mobile 一体化模型**：单个轻量模型（20.5 MB）原生覆盖**简体中文 / 英文 / 繁体中文 / 日文**及中英混排，小字块（高 `< 24px`）自动超分放大再识别。
- **竖排文字与深色模式增强**：自动检测纵横比异常的竖排文本框并逆时针旋转识别；对深色背景/低对比度截图自动反色重试，补齐漏检文字。
- **智能版面还原**（`ocr_layout.py`）：支持按**自然段智能合并**（自动处理多栏隔离与英文行尾连字符）、**代码块保留缩进**、**表格 TSV（可直接粘贴进 Excel）**等模式复制全部文字。
- **内置二维码识别**：截图框选态按 `Q` 键或贴图右键一键扫描二维码内容并复制/打开。
- **PixPin 级选字与图内搜索**：`ocrtext_layer.py` 基于四边形插值 + 二分字符定位实现斜排/多行流式选字；鼠标移入含文字的贴图会给出轻量划词提示；贴图内按 `Ctrl+F` 可高亮搜索文字。

---

### 3. 原文翻译（多引擎 + 超轻离线兜底）

- **整图译文替换**：右键贴图或截图工具栏点「贴图并翻译」，按段落上下文批量翻译并渲染回原图——纯色背景自动取色填充，渐变/复杂图片背景自动启用 `cv2.inpaint` 无痕抹除原文笔划；译文图层同样支持直接划选复制。
- **对照阅读**：按住 `Space` 临时透视原文，松手回到译文；右键可开启「左右对照」双栏视图。
- **贴图划词即译**：在贴图上拖选任意文字弹出悬浮胶囊 `[复制] [翻译]`；译文气泡自带**独立目标语言下拉框**（仅作用于当前弹窗，不影响全局设置），译文区支持 `IBeam` 鼠标指针自由划选部分译文复制。
- **屏幕实时翻译**：截图工具栏点击实时翻译图标，框定区域后定时自动 OCR + 译文浮层覆盖（内置独立目标语言切换，适合观看外文视频、游戏界面或英文文档）。
- **多通道引擎与 3.83 MB 超轻离线词典**：
  - **在线直连（默认，免 Key 免配置）**：必应 JSON 批量通道 → Google GTX → MyMemory 三级容灾与防漏译重试；
  - **大模型接口**：支持本机 **Ollama**（自动检测 Qwen/DeepSeek 等模型）、**智谱 GLM**、**MiniMax** 及任意 **OpenAI 兼容 API**；
  - **超轻离线兜底**（`offline_dict.py`）：内置 398,902 词条压缩词典（`dict_en_zh.zdict`，仅 **3.83 MB**），纯 Python 内存查询、零外部进程，彻底替代旧版 192 MB CTranslate2 引擎；
  - **代码与样式保护**：自动保护路径、变量名、HTML/CSS 属性对与十六进制色值，并独立翻译代码注释。

---

### 4. 截图、标注与 GIF 录制

- **智能选区交互**：全屏暗化 + 窗口智能吸附 + 实时像素尺寸条；框选完成后**点击选区外部任意位置，选区自动向点击方向扩展**（点击选区内部不误动），微调边界更顺手；按 `C` 复制光标处色值。
- **完整标注工具**：矩形 / 椭圆 / 直线 / 箭头 / 画笔 / 马克笔 / 文字 / 马赛克（高斯模糊）/ 序号 / 橡皮擦，支持撤销/重做、1–10px 实时线宽滑块与最近颜色自动记忆（画完后点色板或拖滑块可立即修改刚画好的形状）。
- **无阻塞 GIF 录制**：10fps 录制（选区锁定、背景解锁），支持鼠标指针入镜与低级钩子捕获的左键水波纹；停止录制走后台线程 + 20 帧 `FASTOCTREE` 调色板采样，**停止瞬间零卡顿**，成品直接钉在桌面预览播放。

---

### 5. 剪贴板历史与本地密码快贴

- **清爽极简面板**（`Alt+V`）：342×475 紧凑浮窗，顶部一体化搜索框 + 分段筛选胶囊 `[全部 | 图片 | 常用 | 密码]` + 12px 宽易拖动滚动条。
- **图片与多行文本 0.5s 悬停预览**：鼠标停留在图片或文本/文件路径条目 **0.5 秒**后，在窗口外侧弹出鼠标穿透预览卡（多行文本最多显示 9 行、超长末行自动以 `…` 收口；密码条目严禁预览，杜绝泄露）。
- **高效键盘流**：输入即搜、`↓` 进列表、`Enter` 或单击直接粘贴并置顶、`1–9` 快捷粘贴、`Del` 删除、`Esc` 关闭；顶栏锁按钮（或双击顶栏空白）锁定连续粘贴不关窗。
- **局域网好友同步**（`clipsync.py`）：类似 Ditto「朋友」功能，填写局域网 IP/主机名与一致的共享密钥后，双方复制的文本与图片自动同步。
- **DPAPI 本地密码库**（`pwman.py` / `pwmanwin.py`）：名称/账号/密码三字段管理，密码由 Windows DPAPI 本机用户级加密；在 `Alt+V` 搜索名称直接展示可分别点击的 `[账号]` `[密码]` 胶囊，复制密码不入历史且 **30 秒后自动清空剪贴板**。

---

## 快捷键

所有热键均可在「设置 → 快捷键」自定义，且每个功能支持绑定**主/备双快捷键**（立即生效）：

| 默认快捷键 | 功能 |
|---|---|
| `Ctrl+1` | 触发截图（选区内双击 / `Enter` 复制，`Ctrl+D` 贴图，`Q` 扫码，`C` 取色） |
| `Ctrl+Alt+V` | 将当前剪贴板内容钉到桌面贴图 |
| `Alt+V` | 呼出 / 隐藏剪贴板历史与密码快贴 |
| `Alt+2` | 关闭所有贴图 |
| `Ctrl+Shift+2` | 隐藏 / 显示所有贴图 |

贴图内常用快捷操作：滚轮缩放 · `Ctrl+滚轮` 调透明度 · `Space` 按住对比原文 · `Ctrl+F` 图内搜索 · `Ctrl+C` 复制选中/全部文字。

---

## 从源码运行

```bash
git clone https://github.com/shihenglong/SnapPin.git
cd SnapPin
pip install PySide6 numpy pillow onnxruntime opencv-python-headless zxing-cpp
python main.py
```

开启调试日志（用于排查热键/OCR/长截图问题）：

```bash
SNAPPIN_DEBUG=1 python main.py > snappin.log 2>&1
```

---

## 打包发布（维护者）

[snappin.spec](snappin.spec) 已内置无用二进制裁剪（剔除未用 FFmpeg/QML/PDF/OpenGL/AVIF/多语言包，主程序约 **81 MB**）；[tools/make_release_zip.py](tools/make_release_zip.py) 按白名单自动组装 PP-OCRv5 Mobile 与 3.83 MB 离线词典，产出约 **102 MB** 的单一全能发布包：

```bash
# 1. 编译精简版单文件 exe（dist/SnapPin.exe，约 81 MB）
python -m PyInstaller --noconfirm --clean snappin.spec

# 2. 自动组装精简 dist/SnapPin 目录并生成校验通过的发布 Zip（约 102 MB）
python tools/make_release_zip.py

# 3. 刷新全部 README 预览截图（不拍真实桌面、不修改用户配置）
python tools/make_readme_shots.py

# 4. 创建 GitHub Release 并上传资产（支持断点续传）
python tools/publish_release.py --version 0.7.0 --notes docs/release_notes.md dist/SnapPin-*.zip
```

---

## 目录结构

```text
SnapPin/
├── main.py                  # 入口：单实例锁、托盘、全局热键、后台预热与静默更新检查
├── version.py               # 版本号与 GitHub Release 地址
├── config.py                # 配置持久化（%APPDATA%\SnapPin）
├── theme.py                 # 浅色/深色/自动双主题 Token、Apple 风格开关/下拉/步进器控件
├── icons.py                 # 纯手绘 SVG 线性图标与彩色导航圆角图标（零第三方资源）
├── capture.py               # 截图覆盖层、标注、重构工具栏、长截图、实时翻译与 GIF 录制
├── longshot_pixpin.py       # 滚动长截图核心拼接与重复帧容错引擎
├── pinwin.py                # 贴图窗口（取字、划词翻译弹窗、整图翻译、左右对照、Ctrl+F）
├── ocr.py                   # OCR 调度与切块去重（进程内优先，缺失时回退 RapidOCR）
├── ocr_engine.py            # PP-OCRv5 Mobile 三段管线（检测→超分→识别、竖排、反色、二维码）
├── ocr_layout.py            # OCR 版面还原（自然段合并、多栏隔离、代码缩进、表格 TSV）
├── ocrtext_layer.py         # PixPin 式文字图层（四边形插值 + 二分流式选字）
├── translate.py             # 多引擎并发翻译（必应/Google/MyMemory/Ollama/GLM/MiniMax/自定义）
├── offline_dict.py          # 3.83 MB 纯 Python 离线英汉词典兜底（398,902 词条）
├── clip.py                  # 剪贴板监听与 SQLite 全格式历史存储
├── clipwin.py               # 剪贴板历史浮窗（分段筛选、文本/图片 0.5s 悬停预览、密码快贴）
├── clipsync.py              # 局域网剪贴板好友同步
├── pwman.py / pwmanwin.py   # DPAPI 加密本地密码库与管理窗口
├── settings_ui.py           # Apple 风格双主题设置中心
├── hotkeys.py               # Windows RegisterHotKey 全局热键线程
├── updater.py               # 自动检查、下载校验与平滑重启更新器
├── tools/
│   ├── make_release_zip.py  # 精简发布包组装与三重校验脚本
│   ├── make_readme_shots.py # README 真实界面截图程序化生成脚本
│   ├── build_mini_dict.py   # 3.83 MB 压缩离线词典构建脚本
│   └── publish_release.py   # GitHub Release 发布脚本
└── vendor/plugins/
    ├── ocr/models/          # PP-OCRv5 Mobile ONNX 模型与字典
    └── translation/         # dict_en_zh.zdict（3.83 MB 离线词典）
```

---

## 已知边界

- 跨多显示器同时拉框暂未合并虚拟桌面（当前以触发截图时光标所在屏幕为主）。
- 贴图重启后自动恢复（应用重启还原此前未关闭的贴图）暂未实现。
- 内置 3.83 MB 离线翻译为词典与高频短语级兜底，长句与复杂段落建议保持默认的免 Key 在线直连，或配置 Ollama / GLM / MiniMax API。

## 代码签名政策（Code Signing Policy）

为配合公开可追溯的开源构建与代码签名申请，SnapPin 遵循以下签名政策：

- **构建来源**：所有正式发布产物均通过本仓库公开的 [GitHub Actions 工作流](.github/workflows/release.yml) 在干净的 `windows-latest` 环境中自动构建并打包，不接受手工上传未经审计的本地可执行文件。
- **审核与权限**：代码签名与正式发版权限仅限仓库维护者持有，所有进入 `main` 的变更均公开透明可审查。
- **依赖声明**：随包提供的 OCR 模型为公开的 PaddleOCR（PP-OCRv5 Mobile）ONNX 模型，离线词典由本仓库脚本构建，不包含任何闭源或恶意二进制组件。
- **致谢**：Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/) *(applying / pending approval)*.

## 联系与支持

如果在使用中遇到问题、有功能建议，或觉得 SnapPin 帮到了你想要交流 / 投喂请喝杯咖啡，欢迎提交 [GitHub Issue](https://github.com/shihenglong/SnapPin/issues) 或微信扫码联系作者（备注 `SnapPin` 通过更快）：

<p align="center">
  <img src="docs/img/wechat_qr.png" width="180" alt="微信联系二维码">
</p>

## 协议

[MIT](LICENSE)
