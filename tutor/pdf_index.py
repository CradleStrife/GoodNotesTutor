"""在 Mac 上找到 GoodNotes 里的原始 PDF，并把 iPad 截图（OCR 文字）匹配到具体文档和页码。

GoodNotes 把导入的 PDF 存在它自己的数据目录里（文件名通常是 UUID，不是原文件名），
所以这里按「文件内容」而不是文件名来识别：扫描目录里所有 PDF（含 .goodnotes 包里的附件），
抽取每页文字建立 TF‑IDF 索引；截图 OCR 后取余弦相似度最高的那一页。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

try:
    import pymupdf as fitz  # PyMuPDF
except ImportError:  # 旧版本
    import fitz

STOP = {
    "the", "and", "for", "are", "with", "that", "this", "from", "can", "not", "but", "you",
    "all", "any", "has", "have", "was", "were", "its", "into", "than", "then", "which", "will",
    "pdf", "所有", "页面",
}
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages", "DerivedData",
             "Photos Library.photoslibrary"}
SF_DATALESS = 0x40000000

_EN = re.compile(r"[a-z][a-z0-9\-]{2,}|\d{2,}")
_CJK = re.compile(r"[一-鿿]+")


def tokenize(text: str) -> list[str]:
    text = text.lower()
    toks = _EN.findall(text)
    for run in _CJK.findall(text):
        if len(run) == 1:
            toks.append(run)
        else:
            toks.extend(run[i:i + 2] for i in range(len(run) - 1))
    return [t for t in toks if t not in STOP]


@dataclass
class Match:
    doc_id: str
    title: str
    page: int          # 0-based
    page_count: int
    score: float


def _safe_iterdir(p: Path):
    try:
        yield from p.iterdir()
    except (PermissionError, FileNotFoundError, NotADirectoryError):
        return


def goodnotes_roots() -> list[Path]:
    """找出 Mac 上 GoodNotes 相关的数据目录（原生 App / iPad 版 App / iCloud）。"""
    home = Path.home()
    roots: list[Path] = []
    containers = list(_safe_iterdir(home / "Library/Containers"))
    # Mac 版 GoodNotes 的容器目录名就是 bundle id（com.goodnotesapp.x），先按名字找，
    # 避免去碰其他 App 的容器（macOS 会为此弹权限框）
    roots += [d for d in containers if "goodnotes" in d.name.lower()]
    if not roots:  # 「为 iPad 设计」的 App 容器名是 UUID，只能看元数据
        for d in containers:
            meta = d / ".com.apple.containermanagerd.metadata.plist"
            try:
                if b"goodnotes" in meta.read_bytes().lower():
                    roots.append(d)
            except OSError:
                pass
    for parent in (home / "Library/Group Containers", home / "Library/Mobile Documents"):
        for d in _safe_iterdir(parent):
            if "goodnotes" in d.name.lower():
                roots.append(d)
    return roots


_HEXLIKE = re.compile(r"^[0-9A-Fa-f\-]{16,}$")


def display_title(path: Path, meta_title: str) -> str:
    """优先用文件名（课件的内部标题常是 "Slide 1" 之类）；GoodNotes 附件那种 UUID 文件名才用内部标题。"""
    stem = path.stem
    if stem and not _HEXLIKE.match(stem):
        return stem
    return meta_title or stem


def _norm_name(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"\.pdf$", "", s)
    s = re.sub(r"\s*\(\d+\)$", "", s)  # "xxx (1)" 视为同名
    return re.sub(r"[\s_\-]+", "", s)


def _sig(path: Path, size: int) -> str:
    """快速内容签名（头尾各 1MB + 大小），用于去重。"""
    h = hashlib.sha1(str(size).encode())
    with path.open("rb") as f:
        h.update(f.read(1 << 20))
        if size > 2 << 20:
            f.seek(-(1 << 20), os.SEEK_END)
            h.update(f.read(1 << 20))
    return h.hexdigest()


class PdfIndex:
    def __init__(self, roots: list[Path], cache_dir: Path, log: Callable[[str], None]):
        self.roots = roots
        self.cache_dir = cache_dir
        self.log = log
        self.docs: dict[str, dict] = {}          # doc_id -> {"path","title","pages":[text]}
        self.postings: dict[str, list[tuple[int, float]]] = {}
        self.page_keys: list[tuple[str, int]] = []
        self.page_norm: list[float] = []
        self.idf: dict[str, float] = {}
        self.ready = False
        self.status = "未建立索引"
        self.last: Match | None = None
        self.min_size = 20_000
        self.max_pages = 600          # 超过的多半是书，不是课件
        self.denied: list[str] = []   # 被 macOS 拒绝访问的目录

    # ---------- 扫描 ----------
    def _find_pdfs(self) -> list[Path]:
        found: list[Path] = []
        extract_dir = self.cache_dir / "extracted"
        self.denied = []

        def on_error(err: OSError) -> None:
            if isinstance(err, PermissionError):
                self.denied.append(str(err.filename))

        for root in self.roots:
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root, onerror=on_error, followlinks=False):
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]
                for name in filenames:
                    p = Path(dirpath) / name
                    try:
                        st = p.stat()
                        size = st.st_size
                        if size < self.min_size or size > 400_000_000:
                            continue
                        if getattr(st, "st_flags", 0) & SF_DATALESS:
                            continue  # iCloud 里还没下载到本机的文件，读它会触发下载
                        with p.open("rb") as f:
                            head = f.read(5)
                    except OSError:
                        continue
                    if head == b"%PDF-":
                        found.append(p)
                    elif head[:4] == b"PK\x03\x04" and name.lower().endswith(".goodnotes"):
                        found.extend(self._extract_from_package(p, extract_dir))
        return found

    def _extract_from_package(self, pkg: Path, out_dir: Path) -> list[Path]:
        out: list[Path] = []
        try:
            with zipfile.ZipFile(pkg) as z:
                for info in z.infolist():
                    if info.file_size < self.min_size:
                        continue
                    with z.open(info) as f:
                        if f.read(5) != b"%PDF-":
                            continue
                    key = hashlib.sha1(f"{pkg}:{info.filename}:{info.CRC}".encode()).hexdigest()[:16]
                    dest = out_dir / f"{key}.pdf"
                    if not dest.exists():
                        out_dir.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(z.read(info))
                    out.append(dest)
        except (zipfile.BadZipFile, OSError) as e:
            self.log(f"skip package {pkg.name}: {e}")
        return out

    # ---------- 建索引 ----------
    def build(self) -> None:
        self.status = "正在扫描 PDF…"
        cache_path = self.cache_dir / "pdf_cache.json"
        try:
            cache = json.loads(cache_path.read_text())
        except (OSError, json.JSONDecodeError):
            cache = {}
        new_cache: dict = {}
        docs: dict[str, dict] = {}
        seen_sigs: set[str] = set()

        for p in self._find_pdfs():
            try:
                st = p.stat()
                key = str(p)
                entry = cache.get(key)
                if not entry or entry["mtime"] != st.st_mtime or entry["size"] != st.st_size:
                    entry = self._read_pdf(p, st.st_size)
                    if entry is None:
                        continue
                    entry.update(mtime=st.st_mtime, size=st.st_size)
                new_cache[key] = entry
                if entry["sig"] in seen_sigs or not any(t.strip() for t in entry["pages"]):
                    continue
                seen_sigs.add(entry["sig"])
                docs[entry["sig"][:12]] = {"path": key, "title": display_title(p, entry["title"]),
                                           "name": _norm_name(p.name), "pages": entry["pages"]}
            except Exception as e:  # noqa: BLE001
                self.log(f"pdf index skip {p}: {e}")

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(new_cache, ensure_ascii=False))
        self._build_postings(docs)
        n_pages = len(self.page_keys)
        self.status = f"已索引 {len(docs)} 份 PDF / {n_pages} 页"
        if self.denied:
            self.log(f"macOS 拒绝读取 {len(self.denied)} 个目录，例如：{self.denied[0]}")
        self.ready = True
        self.log(self.status)

    def _read_pdf(self, path: Path, size: int) -> dict | None:
        try:
            doc = fitz.open(path)
        except Exception:  # noqa: BLE001
            return None
        with doc:
            if doc.needs_pass:
                return None
            if doc.page_count > self.max_pages:
                return None
            pages = [pg.get_text("text") for pg in doc]
            title = (doc.metadata or {}).get("title") or ""
        if not title.strip():
            first = next((ln.strip() for t in pages for ln in t.splitlines() if ln.strip()), "")
            title = first[:60] or path.stem
        return {"sig": _sig(path, size), "title": title.strip(), "pages": pages}

    def _build_postings(self, docs: dict[str, dict]) -> None:
        page_keys: list[tuple[str, int]] = []
        tfs: list[Counter] = []
        df: Counter = Counter()
        for doc_id, d in docs.items():
            for i, text in enumerate(d["pages"]):
                tf = Counter(tokenize(text))
                page_keys.append((doc_id, i))
                tfs.append(tf)
                df.update(tf.keys())
        n = max(1, len(page_keys))
        idf = {t: math.log((n + 1) / (c + 1)) + 1.0 for t, c in df.items()}
        postings: dict[str, list[tuple[int, float]]] = defaultdict(list)
        norms: list[float] = []
        for pid, tf in enumerate(tfs):
            sq = 0.0
            for t, c in tf.items():
                w = (1 + math.log(c)) * idf[t]
                postings[t].append((pid, w))
                sq += w * w
            norms.append(math.sqrt(sq) or 1.0)
        self.docs, self.page_keys, self.page_norm = docs, page_keys, norms
        self.postings, self.idf = dict(postings), idf

    # ---------- 匹配 ----------
    def match(self, ocr_lines: list[dict], ignore: Callable[[str], bool] | None = None,
              min_score: float = 0.18) -> Match | None:
        if not self.ready or not self.page_keys:
            return None
        # GoodNotes 顶部标签页上的文件名（如 SC4000_Lectures_6-12.pdf）：同内容有多份文件时优先选它
        hints = {_norm_name(m) for ln in ocr_lines if ln.get("y", 1) < 0.12
                 for m in re.findall(r"[^\s/]+\.pdf", ln.get("t", ""), re.I)}
        lines = [ln for ln in ocr_lines if ln.get("t") and not (ignore and ignore(ln["t"]))]
        if not lines:
            return None
        # 只保留字号足够大的行：主页面的字比左侧缩略图/工具栏大得多
        hs = sorted(ln["h"] for ln in lines)
        ref = hs[int(len(hs) * 0.8)] if len(hs) > 1 else hs[0]
        q: Counter = Counter()
        for ln in lines:
            if ln["h"] < 0.4 * ref:
                continue
            for t in tokenize(ln["t"]):
                if t in self.idf:
                    q[t] += ln["h"]
        if not q:
            return None
        qw = {t: v * self.idf[t] for t, v in q.items()}
        qnorm = math.sqrt(sum(v * v for v in qw.values())) or 1.0
        scores: dict[int, float] = defaultdict(float)
        for t, w in qw.items():
            for pid, pw in self.postings.get(t, ()):
                scores[pid] += w * pw
        if not scores:
            return None
        best_pid, best = -1, 0.0
        for pid, dot in scores.items():
            s = dot / (qnorm * self.page_norm[pid])
            doc_id, page = self.page_keys[pid]
            if self.last and doc_id == self.last.doc_id:
                s *= 1.08 if abs(page - self.last.page) <= 3 else 1.03  # 连续翻页更可能
            if hints and self.docs[doc_id].get("name") in hints:
                s *= 1.25
            if s > best:
                best_pid, best = pid, s
        if best < min_score:
            return None
        doc_id, page = self.page_keys[best_pid]
        d = self.docs[doc_id]
        m = Match(doc_id, d["title"], page, len(d["pages"]), round(best, 3))
        self.last = m
        return m

    def page_text(self, doc_id: str, page: int, limit: int = 1500) -> str:
        d = self.docs.get(doc_id)
        if not d or not (0 <= page < len(d["pages"])):
            return ""
        text = re.sub(r"[ \t]+", " ", d["pages"][page])
        text = re.sub(r"\n{2,}", "\n", text).strip()
        return text[:limit] + ("…" if len(text) > limit else "")
