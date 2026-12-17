# -*- coding: utf-8 -*-
"""
AI Solver: Handles communication with Gemini API or local agy CLI to generate solutions, concepts, and hints.
Supports automatic binary discovery, multi-page chunking, parallel execution, recursive half-splitting on dense pages,
LaTeX JSON sanitization, and caching.
"""

import os
import sys
import json
import re
import shutil
import hashlib
import tempfile
import urllib.request
import urllib.error
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed

CONFIG_PATH = os.path.expanduser("~/.config/math-note-studio/config.json")
CACHE_DIR = os.path.expanduser("~/.cache/math-note-studio")

# Ensure user local bin directories are always in PATH (critical when launched from .desktop GUI)
EXTRA_PATHS = [
    os.path.expanduser("~/.local/bin"),
    os.path.expanduser("~/.gemini/bin"),
    "/usr/local/bin",
    "/usr/bin",
    "/bin"
]
current_path = os.environ.get("PATH", "")
for p in reversed(EXTRA_PATHS):
    if p not in current_path.split(os.pathsep):
        current_path = f"{p}{os.pathsep}{current_path}" if current_path else p
os.environ["PATH"] = current_path


def find_agy_binary():
    """Finds the 'agy' executable even when launched from GUI desktop environment."""
    candidates = [
        os.path.expanduser("~/.local/bin/agy"),
        os.path.expanduser("~/.gemini/bin/agy"),
        shutil.which("agy"),
        "/usr/local/bin/agy",
        "/usr/bin/agy",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise FileNotFoundError(
        "Không tìm thấy công cụ 'agy' CLI trong máy. "
        "Vui lòng bấm nút '🔑 Lấy Mã Google AI (1-Click)' để kết nối tài khoản Google của bạn."
    )


def has_local_agy():
    """Returns True if local agy CLI is installed and logged in."""
    try:
        find_agy_binary()
        auth_file = os.path.expanduser("~/.gemini/antigravity-cli/jetski_state.pbtxt")
        return os.path.exists(auth_file)
    except Exception:
        return False


def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


SYSTEM_PROMPT = """Bạn là chuyên gia giảng dạy Toán Đại học (Giải tích, Đại số tuyến tính).
Nhiệm vụ của bạn là nhận nội dung đề bài tập từ tài liệu PDF, phân tích từng câu và trả về một mảng JSON các đối tượng bài tập theo đúng định dạng sau:
[
  {
    "id": "1.1",
    "chapter": "Tên chương/phần nếu tài liệu có chia chương (VD: Chương 1: Hệ phương trình tuyến tính). Nếu không chia chương thì để chuỗi rỗng \"\"",
    "title": "Tiêu đề ngắn gọn về dạng bài (kèm mục nếu có)",
    "problem": "NGUYÊN VĂN 100% đề bài gốc từ PDF (KHÔNG được sửa đề, KHÔNG rút gọn, KHÔNG diễn giải lại), chỉ chuyển công thức/ma trận sang LaTeX chuẩn ($...$ hoặc $$...$$).",
    "concept": "<ul><li><strong>Khái niệm / Định lý / Điều kiện cốt lõi:</strong> Luôn giải thích cặn kẽ mọi khái niệm, định nghĩa, định lý, điều kiện toán học liên quan dù rất cơ bản (ví dụ: điều kiện tiếp tuyến, điều kiện khả vi, định nghĩa ma trận bậc thang, bậc thang thu gọn, biến dẫn đầu, biến tự do, tổ hợp tuyến tính, tập sinh Span, độc lập tuyến tính, ánh xạ tuyến tính đơn ánh/toàn ánh...).</li></ul>",
    "hint": "<p><strong>Định hướng cách làm:</strong> Chỉ nêu định hướng phương pháp tiếp cận tổng quát và công cụ toán học cần dùng. TUYỆT ĐỐI KHÔNG hướng dẫn từng bước tư duy (không viết Bước 1, Bước 2...), KHÔNG tính toán thay số, và KHÔNG lộ bất kỳ đáp số hay kết quả trung gian nào!</p>",
    "solution_html": "<p class=\"sol-p\">Lời giải chi tiết đầy đủ từng phép biến đổi và kết luận/đáp số cuối cùng. Dùng thẻ HTML (&lt;p class=\"sol-p\"&gt;, &lt;ul class=\"sol-list\"&gt;, &lt;li&gt;, &lt;strong&gt;) kết hợp công thức LaTeX $...$ và $$...$$.</p>",
    "num_lines": 10
  }
]

QUY TẮC BẮT BUỘC:
1. Chỉ trả về duy nhất mảng JSON hợp lệ `[ ... ]`, không thêm lời bình bên ngoài.
2. Trong chuỗi JSON, mọi dấu gạch chéo ngược của LaTeX phải được escape kép `\\\\` (ví dụ: `\\\\frac`, `\\\\begin{bmatrix}`, `\\\\rightarrow`, `\\\\mathbb{R}`).
3. Giải đầy đủ tất cả các câu có trong đoạn văn bản được giao, không bỏ sót câu nào.
4. NGUYÊN TẮC VÀNG: Mục "hint" KHÔNG hướng dẫn bước tư duy (không Bước 1, Bước 2), CHỈ định hướng cách làm tổng quát và tuyệt đối không lộ đáp án. Mục "concept" luôn giải thích đầy đủ các khái niệm dù cơ bản nhất. Toàn bộ tính toán và đáp số chi tiết đặt trong "solution_html".
5. TUYỆT ĐỐI KHÔNG ĐƯỢC SỬA ĐỀ BÀI: Trong mục "problem", phải giữ nguyên văn 100% câu chữ, số liệu, dấu, hệ số, điều kiện, yêu cầu và tất cả các ý nhỏ (a), (b), (c)... như trong đề gốc. CẤM tự ý sửa đề, thay số, rút gọn, diễn giải lại (paraphrase) hay lược bớt bất kỳ chi tiết nào. Nếu nghi ngờ đề gốc có lỗi in ấn, vẫn phải giữ nguyên văn đề gốc ở "problem" và chỉ ghi chú riêng trong "solution_html".
6. CHIA CHƯƠNG TỰ ĐỘNG: Nếu tài liệu có chia theo từng chương/phần/mục lớn (như Chương 1, Chương 2, Chapter 1, Phần I, Bài tập chương 1...), hãy điền đúng tên chương vào trường "chapter" của mọi câu thuộc chương đó; nếu tài liệu không chia chương thì để "chapter": "".
"""


def _sanitize_json_string(json_candidate):
    """Repairs common LaTeX backslash escapes and unescaped HTML attribute quotes in JSON."""
    # Fix unescaped HTML class attributes like <p class="sol-p"> -> <p class='sol-p'>
    s = re.sub(r'(<[a-zA-Z0-9]+\s+class=)"([^"\\]+)"(>)', r"\1'\2'\3", json_candidate)

    # Protect valid escaped backslashes \\ and escaped quotes \"
    dbl_bs = "@@DBL_BSLASH@@"
    esc_q = "@@ESC_QUOTE@@"
    s = s.replace("\\\\", dbl_bs)
    s = s.replace('\\"', esc_q)

    # Fix LaTeX commands starting with b, f, r, t, n that collide with JSON control escapes
    s = re.sub(
        r'\\(begin|beta|bmatrix|bar|binom|mathbb|mathbf|mathcal|mathfrak|frac|forall|'
        r'rightarrow|Rightarrow|right|rho|times|text|textbf|textit|theta|tau|to|triangle|'
        r'neq|nabla|nu|notin|natural|left|lambda|lim|ln|log|le|leq|ge|geq|alpha|approx|'
        r'cdot|cdots|cap|cup|cos|cot|csc|delta|Delta|det|dim|dots|epsilon|equiv|exists|'
        r'gamma|Gamma|hat|infty|int|in|ker|ldots|mapsto|mu|norm|omega|Omega|ominus|oplus|'
        r'otimes|partial|perp|phi|Phi|pi|Pi|pm|prime|prod|propto|psi|Psi|quad|qquad|rank|'
        r'sec|setminus|sigma|Sigma|sim|simeq|sin|span|sqrt|subset|subseteq|sum|supset|'
        r'supseteq|tan|tilde|top|ul|underline|var|vec|vdots|vee|wedge|widehat|widetilde|'
        r'xi|Xi|zeta|\{|\}|\[|\]|\(|\)|,|;|:|!|\|)',
        r'\\\\\1',
        s
    )

    # Escape any remaining single backslash not followed by valid JSON escape
    s = re.sub(r'\\(?![/\"bfnrt]|u[0-9a-fA-F]{4})', r'\\\\', s)

    s = s.replace(esc_q, '\\"')
    s = s.replace(dbl_bs, "\\\\")
    return s


def _salvage_json_objects(text):
    """
    String-aware brace scanner that salvages all complete top-level {...} JSON objects
    even if the overall JSON array was truncated at the end.
    """
    objects = []
    in_str = False
    escape = False
    depth = 0
    obj_start = -1

    for i, ch in enumerate(text):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_str:
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            if depth == 0:
                obj_start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and obj_start != -1:
                    chunk = text[obj_start : i + 1]
                    for cand in (chunk, _sanitize_json_string(chunk)):
                        try:
                            obj = json.loads(cand, strict=False)
                            if isinstance(obj, dict) and ("problem" in obj or "title" in obj):
                                objects.append(obj)
                                break
                        except Exception:
                            pass
                    obj_start = -1
    return objects


def parse_ai_json_array(raw_text, allow_salvage=False):
    """
    Robustly extracts and parses a JSON array from LLM output,
    automatically repairing unescaped LaTeX backslashes and HTML attributes.
    By default allow_salvage=False so truncated outputs are NEVER silently accepted with missing questions.
    """
    if not raw_text:
        raise ValueError("AI trả về chuỗi rỗng.")

    cleaned = re.sub(r"^```(?:json)?\s*", "", raw_text.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned.strip())

    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start != -1 and end != -1 and end > start:
        json_candidate = cleaned[start : end + 1]

        # 1. Try direct parse with strict=False
        try:
            data = json.loads(json_candidate, strict=False)
            if isinstance(data, list):
                return data
        except Exception:
            pass

        # 2. Try sanitized parse with strict=False
        try:
            s = _sanitize_json_string(json_candidate)
            data = json.loads(s, strict=False)
            if isinstance(data, list):
                return data
        except Exception:
            pass

    if allow_salvage:
        salvaged = _salvage_json_objects(cleaned[start:] if start != -1 else cleaned)
        if salvaged:
            return salvaged

    raise ValueError("JSON không hoàn chỉnh hoặc bị cắt cụt — cần tách nhỏ và giải lại.")


def _split_text_in_half(text):
    """Splits a dense chunk into two balanced halves along question boundaries or sub-item boundaries (a)/(b)."""
    # 1. Try splitting by full question markers first
    parts = re.split(r'(?=\n\s*(?:(?:Câu|Bài)\s+\d+|\d{1,3}\.\s))', text)
    if len(parts) >= 2 and not re.search(r'(?:^|\n)\s*(?:(?:Câu|Bài)\s+\d+|\d{1,3}\.\s)', parts[0]):
        parts = [parts[0] + parts[1]] + parts[2:]

    if len(parts) >= 2:
        mid = len(parts) // 2
        first_half = "".join(parts[:mid]).strip()
        second_half = "".join(parts[mid:]).strip()
        if first_half and second_half:
            return first_half, second_half

    # 2. Try splitting a single mega-question by sub-items (a), (b), (c)... while preserving its stem!
    sub_parts = re.split(r'(?=\n\s*\([a-z]\))', text)
    if len(sub_parts) >= 3:
        stem = sub_parts[0].strip()
        items_only = sub_parts[1:]
        mid = len(items_only) // 2
        first_half = (stem + "\n" + "".join(items_only[:mid])).strip()
        second_half = (stem + "\n" + "".join(items_only[mid:])).strip()
        if first_half and second_half:
            return first_half, second_half

    lines = text.splitlines()
    if len(lines) >= 6:
        mid = len(lines) // 2
        return "\n".join(lines[:mid]).strip(), "\n".join(lines[mid:]).strip()
    return None, None


def _strip_page_footer_number(page_text, page_idx):
    """Removes a standalone trailing page number line (e.g. '1', '2', 'Trang 3') at the end of a page."""
    lines = page_text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if lines:
        last = lines[-1].strip()
        if re.match(r'^(?:Trang\s*)?(\d{1,3})$', last, re.IGNORECASE):
            m = re.search(r'(\d{1,3})', last)
            if m and abs(int(m.group(1)) - page_idx) <= 2:
                lines.pop()
    return "\n".join(lines).strip()


def _inject_chapter_markers(text):
    """Replaces chapter/section headings inline with @@CHAPTER::Name@@ markers so stitching preserves exact boundaries."""
    # 1. Explicit Chương / Chapter / Phần / Part headings
    def repl_explicit(m):
        name = re.sub(r'\s+', ' ', m.group(1)).strip()
        return f"\n@@CHAPTER::{name}@@\n"

    text = re.sub(
        r'(?:^|\n)\s*((?:CHƯƠNG|Chương|CHAPTER|Chapter|PHẦN|Phần|PART|Part)\s+[0-9IVXivx]+(?:\s*[:.\-–—]\s*[^\n]*)?)\s*(?=\n|$)',
        repl_explicit,
        text
    )

    # 2. LaTeX section style from pdftotext: standalone number on one line, clean Vietnamese/English title on next line
    def repl_latex_sec(m):
        num, title = m.group(1), m.group(2).strip()
        if re.match(r'^(?:Câu|Bài|Ví dụ|Chú ý|Gợi ý|Hướng dẫn|\([a-z]\))', title, re.IGNORECASE):
            return m.group(0)
        if re.search(r'[→=⇒≤≥\[\]\{\}\(\):]|^[A-Z]\d', title):
            return m.group(0)
        if len(title.split()) < 2:
            return m.group(0)
        return f"\n@@CHAPTER::Mục {num}: {title}@@\n"

    text = re.sub(
        r'(?:^|\n)\s*(\d{1,2})\s*\n+\s*([A-ZÀÁÂÃÈÉÊÌÍÒÓÔÕÙÚĂĐĨŨƠƯẠ-Ỹ][^\n]{4,85})\s*(?=\n|$)',
        repl_latex_sec,
        text
    )
    return text


def detect_chapter_heading(text):
    """Detects a chapter/section heading in a page of text."""
    marked = _inject_chapter_markers(text)
    found = re.findall(r'@@CHAPTER::([^@\n]+)@@', marked)
    return found[-1].strip() if found else ""


def parse_document_into_questions(pdf_text):
    """
    Stitches all PDF pages into a continuous document (stripping page numbers),
    preserves chapter/section boundaries, and splits strictly along complete question boundaries
    so NO question is ever torn apart across pages or reordered.
    Returns list of dicts: [{"q_id": str, "chapter": str, "text": str}, ...]
    """
    raw_pages = [p for p in pdf_text.split("\f") if p.strip()]
    if not raw_pages:
        raw_pages = [pdf_text]

    cleaned_pages = [_strip_page_footer_number(p, idx) for idx, p in enumerate(raw_pages, start=1)]
    full_text = "\n".join(cleaned_pages)

    # Normalize broken markers like "Câu\n6." -> "Câu 6."
    full_text = re.sub(r'(?:^|\n)\s*(Câu|Bài)\s*\n+\s*(\d+[\.:]?)', r'\n\1 \2', full_text)
    full_text = _inject_chapter_markers(full_text)

    # Decide numbering scheme: explicit "Câu N" / "Bài N" vs numbered "N. "
    explicit_matches = re.findall(r'(?:^|\n)\s*(?:Câu|Bài)\s+\d+', full_text)
    use_explicit = len(explicit_matches) >= 2

    questions = []
    current_chapter = ""
    current_q_id = None
    current_lines = []
    last_num = 0
    chapter_changed_since_last_q = False

    def flush_q():
        nonlocal current_q_id, current_lines
        if current_q_id is not None and current_lines:
            q_text = "\n".join(current_lines).strip()
            if q_text:
                questions.append({
                    "q_id": current_q_id,
                    "chapter": current_chapter,
                    "text": q_text
                })
        current_q_id = None
        current_lines = []

    for line in full_text.splitlines():
        chap_m = re.match(r'^\s*@@CHAPTER::(.+)@@\s*$', line)
        if chap_m:
            flush_q()
            current_chapter = chap_m.group(1).strip()
            chapter_changed_since_last_q = True
            last_num = 0
            continue

        if use_explicit:
            qm = re.match(r'^\s*(?:Câu|Bài)\s+(\d+[a-z]?)(?:[\.:]|\s|$)', line)
            if qm:
                flush_q()
                current_q_id = qm.group(1)
                current_lines = [line]
                chapter_changed_since_last_q = False
                continue
        else:
            qm = re.match(r'^\s*(\d{1,3})\.\s+(.*)$', line)
            if qm:
                num = int(qm.group(1))
                rest = qm.group(2).strip()
                # Validate monotonic question number (or restart at 1 on new chapter)
                is_valid_seq = (
                    (last_num == 0 and num in (1, 2))
                    or (last_num < num <= last_num + 4)
                    or (chapter_changed_since_last_q and num == 1)
                )
                if is_valid_seq and rest:
                    flush_q()
                    current_q_id = str(num)
                    last_num = num
                    current_lines = [line]
                    chapter_changed_since_last_q = False
                    continue

        if current_q_id is not None:
            current_lines.append(line)

    flush_q()
    return questions


def _split_mega_question(q_rec, max_chars=950, max_subitems=10):
    """
    If a single complete question is long (> max_chars) OR has many sub-parts (e.g., 11. (a)-(z), > max_subitems),
    splits its sub-items cleanly into balanced sub-batches while ALWAYS keeping the
    original question stem at the top of each sub-batch and marking merge_key for re-assembly.
    """
    text = q_rec["text"]
    sub_parts = re.split(r'(?=\n\s*\([a-z]\))', text)
    if len(text) <= max_chars and (len(sub_parts) - 1) <= max_subitems:
        return [{
            "q_id": q_rec["q_id"],
            "chapter": q_rec["chapter"],
            "text": text,
            "merge_key": None,
            "part_label": ""
        }]

    if len(sub_parts) < 3:
        return [{
            "q_id": q_rec["q_id"],
            "chapter": q_rec["chapter"],
            "text": text,
            "merge_key": None,
            "part_label": ""
        }]

    stem = sub_parts[0].strip()
    items_only = sub_parts[1:]
    batches = []
    cur = []
    cur_len = len(stem)

    for sub in items_only:
        if cur and (cur_len + len(sub) > max_chars or len(cur) >= max_subitems):
            batches.append(cur)
            cur = [sub]
            cur_len = len(stem) + len(sub)
        else:
            cur.append(sub)
            cur_len += len(sub)
    if cur:
        batches.append(cur)

    if len(batches) <= 1:
        return [{
            "q_id": q_rec["q_id"],
            "chapter": q_rec["chapter"],
            "text": text,
            "merge_key": None,
            "part_label": ""
        }]

    merge_key = f"{q_rec['chapter']}||{q_rec['q_id']}"
    result = []
    for idx, b_items in enumerate(batches, start=1):
        b_text = (stem + "\n" + "".join(b_items)).strip()
        result.append({
            "q_id": q_rec["q_id"],
            "chapter": q_rec["chapter"],
            "text": b_text,
            "merge_key": merge_key,
            "part_label": f"phần {idx}/{len(batches)}"
        })
    return result


def split_pdf_text_into_chunks(pdf_text, max_chars=950, max_pages=1):
    """
    Parses the full PDF into complete cross-page stitched questions,
    splits mega-questions with stem preservation for later merging,
    and packs normal questions into compact batches of 1-3 complete questions.
    """
    questions = parse_document_into_questions(pdf_text)

    if not questions:
        # Fallback to page-based splitting if document has no recognizable question numbering
        raw_pages = [p.strip() for p in pdf_text.split("\f") if p.strip()] or [pdf_text.strip()]
        chunks = []
        active_chap = ""
        for idx, p in enumerate(raw_pages, start=1):
            c = detect_chapter_heading(p)
            if c:
                active_chap = c
            chunks.append({
                "index": idx,
                "page_range": f"Trang {idx}",
                "chapter_hint": active_chap,
                "expected_ids": [],
                "questions": [],
                "merge_key": None,
                "text": p
            })
        return chunks

    chunks = []
    cur_qs = []
    cur_len = 0
    cur_chap = ""

    def flush_batch():
        nonlocal cur_qs, cur_len
        if not cur_qs:
            return
        ids = [q["q_id"] for q in cur_qs]
        label = f"Câu {ids[0]}" if len(ids) == 1 else f"Câu {ids[0]}–{ids[-1]}"
        chunks.append({
            "index": len(chunks) + 1,
            "page_range": label,
            "chapter_hint": cur_chap,
            "expected_ids": ids,
            "questions": list(cur_qs),
            "merge_key": None,
            "text": "\n\n".join(q["text"] for q in cur_qs)
        })
        cur_qs = []
        cur_len = 0

    for q in questions:
        expanded = _split_mega_question(q, max_chars=max_chars)
        if len(expanded) > 1:
            flush_batch()
            for part in expanded:
                chunks.append({
                    "index": len(chunks) + 1,
                    "page_range": f"Câu {part['q_id']} ({part['part_label']})",
                    "chapter_hint": part["chapter"],
                    "expected_ids": [part["q_id"]],
                    "questions": [part],
                    "merge_key": part["merge_key"],
                    "text": part["text"]
                })
            continue

        q_item = expanded[0]
        q_len = len(q_item["text"])
        need_flush = cur_qs and (
            q_item["chapter"] != cur_chap
            or cur_len + q_len > max_chars
            or len(cur_qs) >= 3
        )
        if need_flush:
            flush_batch()

        if not cur_qs:
            cur_chap = q_item["chapter"]
        cur_qs.append(q_item)
        cur_len += q_len

    flush_batch()
    return chunks


def _merge_split_cards(cards):
    """
    Merges consecutive cards that belong to the same mega-question (_merge_key)
    back into a single unified, complete question card in exact original order.
    """
    merged = []
    for c in cards:
        mkey = c.pop("_merge_key", None)
        if mkey and merged and merged[-1].get("_last_mkey") == mkey:
            prev = merged[-1]
            # Append sub-items of problem (avoid repeating identical leading sentence if possible)
            new_prob = (c.get("problem") or "").strip()
            prev_prob = (prev.get("problem") or "").strip()
            # If new_prob starts with the same first sentence as prev_prob, strip duplicate stem
            first_nl = prev_prob.find("\n")
            first_br = prev_prob.find("<br>")
            cut = min([x for x in (first_nl, first_br) if x > 10], default=-1)
            if cut != -1:
                stem_prefix = prev_prob[:cut].strip()
                if new_prob.startswith(stem_prefix):
                    new_prob = new_prob[len(stem_prefix):].lstrip(" \n").removeprefix("<br>").strip()
            if new_prob:
                prev["problem"] = prev_prob + "<br>" + new_prob

            new_sol = (c.get("solution_html") or "").strip()
            if new_sol:
                prev["solution_html"] = (prev.get("solution_html") or "") + "\n" + new_sol

            prev["num_lines"] = min(18, max(prev.get("num_lines", 10), c.get("num_lines", 10)) + 2)
        else:
            c_copy = dict(c)
            if mkey:
                c_copy["_last_mkey"] = mkey
            merged.append(c_copy)

    for m in merged:
        m.pop("_last_mkey", None)
    return merged


class AISolver:
    @staticmethod
    def verify_gemini_key(api_key):
        """
        Quickly verifies a user's Google Gemini API key against Google AI Studio endpoint.
        Returns (is_valid: bool, message: str).
        """
        api_key = (api_key or "").strip()
        if not api_key:
            return False, "Vui lòng nhập hoặc dán mã Google Gemini API Key."
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
        try:
            req = urllib.request.Request(url, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if "models" in data:
                    return True, "✅ Mã Google AI hợp lệ! Tài khoản của bạn đã sẵn sàng sử dụng."
                return False, "Phản hồi không hợp lệ từ Google AI."
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403):
                return False, "❌ Mã API Key không chính xác hoặc đã bị thu hồi. Vui lòng kiểm tra lại."
            return False, f"Lỗi máy chủ Google AI (HTTP {e.code})."
        except Exception as e:
            return False, f"Không thể kết nối mạng tới Google AI: {e}"

    PIPELINE_VERSION = "v2_question_stitch"
    _cached_agy_model = None

    @staticmethod
    def resolve_agy_model(agy_bin):
        """
        Dynamically queries `agy models` once per session to pick the best available
        non-Argon Medium model (preferring Flash -> Carbon -> Hydrogen -> Neon),
        so CLI model renames never break the app.
        """
        if AISolver._cached_agy_model:
            return AISolver._cached_agy_model

        available_ids = []
        try:
            res = subprocess.run(
                [agy_bin, "models"],
                capture_output=True,
                text=True,
                timeout=30
            )
            out = (res.stdout or "") + "\n" + (res.stderr or "")
            # Strip ANSI escape codes & spinner lines
            clean = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]|\r', '\n', out)
            for line in clean.splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = line.split()
                if len(parts) >= 2 and re.match(r'^[a-z0-9][a-z0-9\-_.]+$', parts[0]):
                    mid = parts[0]
                    if mid not in available_ids:
                        available_ids.append(mid)
        except Exception:
            pass

        # Strictly exclude Argon, Carbon, Neon, Orchestrator to protect heavy quotas; only use lightweight Hydrogen / Flash
        candidates = [
            m for m in available_ids
            if not any(b in m.lower() for b in ("argon", "carbon", "neon", "orchestrator", "opus", "sonnet"))
        ]

        preferred_order = [
            lambda m: m == "gemini-4-hydrogen-medium",
            lambda m: "hydrogen" in m and m.endswith("-medium"),
            lambda m: "flash" in m and m.endswith("-medium"),
            lambda m: "hydrogen" in m,
            lambda m: "flash" in m,
        ]

        chosen = None
        for pred in preferred_order:
            for m in candidates:
                if pred(m):
                    chosen = m
                    break
            if chosen:
                break

        if not chosen:
            chosen = candidates[0] if candidates else "gemini-4-hydrogen-medium"

        AISolver._cached_agy_model = chosen
        return chosen

    @staticmethod
    def _get_cache_path(prefix, content_str):
        os.makedirs(CACHE_DIR, exist_ok=True)
        h = hashlib.md5((AISolver.PIPELINE_VERSION + "\n" + SYSTEM_PROMPT + "\n" + content_str).encode("utf-8")).hexdigest()
        return os.path.join(CACHE_DIR, f"{prefix}_{h}.json")

    @staticmethod
    def _is_fallback_card(card):
        return isinstance(card, dict) and (
            bool(card.get("_is_fallback"))
            or "Không thể giải tự động phần này" in (card.get("solution_html") or "")
        )

    @staticmethod
    def _has_fallback_card(items):
        return not items or any(AISolver._is_fallback_card(c) for c in items)

    @staticmethod
    def _normalize_chunk_items(items, chunk_info):
        """Enforces exact original question IDs, chapter tags, and merge_key metadata."""
        expected_ids = chunk_info.get("expected_ids") or []
        chapter_hint = chunk_info.get("chapter_hint", "")
        merge_key = chunk_info.get("merge_key")

        # If a single mega-question sub-batch produced multiple cards accidentally, merge them into 1 card
        if len(expected_ids) == 1 and len(items) > 1:
            base = dict(items[0])
            base["problem"] = "<br>".join((it.get("problem") or "").strip() for it in items if it.get("problem"))
            base["solution_html"] = "\n".join((it.get("solution_html") or "").strip() for it in items if it.get("solution_html"))
            items = [base]

        if expected_ids and len(items) == len(expected_ids):
            for it, qid in zip(items, expected_ids):
                it["id"] = str(qid)

        for it in items:
            if chapter_hint and not it.get("chapter"):
                it["chapter"] = chapter_hint
            if merge_key:
                it["_merge_key"] = merge_key
        return items

    @staticmethod
    def _split_chunk_info_in_half(chunk_info):
        """Splits a chunk_info cleanly into two sub-chunks by question list (preferred) or text half."""
        qs = chunk_info.get("questions") or []
        chapter_hint = chunk_info.get("chapter_hint", "")
        if len(qs) >= 2:
            mid = len(qs) // 2
            q1, q2 = qs[:mid], qs[mid:]
            ids1, ids2 = [q["q_id"] for q in q1], [q["q_id"] for q in q2]
            lbl1 = f"Câu {ids1[0]}" if len(ids1) == 1 else f"Câu {ids1[0]}–{ids1[-1]}"
            lbl2 = f"Câu {ids2[0]}" if len(ids2) == 1 else f"Câu {ids2[0]}–{ids2[-1]}"
            c1 = {
                "index": chunk_info["index"], "page_range": lbl1,
                "chapter_hint": q1[0].get("chapter", chapter_hint),
                "expected_ids": ids1, "questions": q1, "merge_key": None,
                "text": "\n\n".join(q["text"] for q in q1)
            }
            c2 = {
                "index": chunk_info["index"], "page_range": lbl2,
                "chapter_hint": q2[0].get("chapter", chapter_hint),
                "expected_ids": ids2, "questions": q2, "merge_key": None,
                "text": "\n\n".join(q["text"] for q in q2)
            }
            return c1, c2

        h1, h2 = _split_text_in_half(chunk_info["text"])
        if h1 and h2:
            exp_ids = chunk_info.get("expected_ids") or []
            mkey = chunk_info.get("merge_key") or (f"{chapter_hint}||{exp_ids[0]}" if len(exp_ids) == 1 else None)
            c1 = {
                "index": chunk_info["index"], "page_range": f"{chunk_info['page_range']} (nửa đầu)",
                "chapter_hint": chapter_hint, "expected_ids": exp_ids if len(exp_ids) == 1 else [],
                "questions": [], "merge_key": mkey, "text": h1
            }
            c2 = {
                "index": chunk_info["index"], "page_range": f"{chunk_info['page_range']} (nửa sau)",
                "chapter_hint": chapter_hint, "expected_ids": exp_ids if len(exp_ids) == 1 else [],
                "questions": [], "merge_key": mkey, "text": h2
            }
            return c1, c2
        return None, None

    @staticmethod
    def _solve_single_chunk_gemini(chunk_info, api_key, model="gemini-2.5-flash", depth=0):
        chunk_text = chunk_info["text"]
        chapter_hint = chunk_info.get("chapter_hint", "")
        expected_ids = chunk_info.get("expected_ids") or []
        expected_count = len(expected_ids)

        for prefix in ("gemini_chunk", "agy_chunk"):
            cache_file = AISolver._get_cache_path(prefix, chunk_text)
            if os.path.exists(cache_file):
                try:
                    with open(cache_file, "r", encoding="utf-8") as f:
                        cached = json.load(f)
                        if cached and len(cached) >= expected_count and not AISolver._has_fallback_card(cached):
                            return AISolver._normalize_chunk_items(cached, chunk_info)
                except Exception:
                    pass

        cache_file = AISolver._get_cache_path("gemini_chunk", chunk_text)
        chap_line = f"\n- Chương hiện tại được phát hiện: \"{chapter_hint}\"." if chapter_hint else ""
        ids_line = f"\n- BẮT BUỘC trả về ĐÚNG {expected_count} đối tượng JSON theo đúng thứ tự các câu: {', '.join(expected_ids)} (KHÔNG được bỏ sót câu nào, KHÔNG tách 1 câu thành nhiều đối tượng)." if expected_ids else ""
        extra_rule = (
            "\nLƯU Ý QUAN TRỌNG:\n"
            "- TUYỆT ĐỐI KHÔNG ĐƯỢC SỬA ĐỀ BÀI: Giữ nguyên văn 100% câu chữ, số liệu, dấu và các ý nhỏ (a), (b), (c)... của đề gốc trong trường 'problem'.\n"
            "- Gộp các ý nhỏ (a), (b), (c)... của cùng một Câu vào chung 1 đối tượng JSON của Câu đó. Dùng dấu nháy đơn cho thuộc tính HTML (ví dụ class='sol-p')."
            f"{ids_line}{chap_line}"
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": f"{SYSTEM_PROMPT}{extra_rule}\n\nNội dung đề bài tập cần giải quyết:\n\n{chunk_text}"}
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json"
            }
        }
        data = json.dumps(payload).encode("utf-8")

        models_to_try = [model, "gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]
        seen = set()
        ordered_models = [m for m in models_to_try if m and not (m in seen or seen.add(m))]

        last_err = None
        for m in ordered_models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"
            try:
                req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=180) as resp:
                    res_json = json.loads(resp.read().decode("utf-8"))
                    text = res_json["candidates"][0]["content"]["parts"][0]["text"]
                    items = parse_ai_json_array(text, allow_salvage=False)
                    if expected_count > 0 and len(items) < expected_count:
                        last_err = f"Thiếu câu: yêu cầu {expected_count} ({expected_ids}), AI chỉ trả về {len(items)}"
                        continue
                    items = AISolver._normalize_chunk_items(items, chunk_info)
                    with open(cache_file, "w", encoding="utf-8") as f:
                        json.dump(items, f, ensure_ascii=False, indent=2)
                    return items
            except Exception as e:
                last_err = e

        if depth < 3:
            c1, c2 = AISolver._split_chunk_info_in_half(chunk_info)
            if c1 and c2:
                items = (
                    AISolver._solve_single_chunk_gemini(c1, api_key, model, depth + 1)
                    + AISolver._solve_single_chunk_gemini(c2, api_key, model, depth + 1)
                )
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(items, f, ensure_ascii=False, indent=2)
                return items
        raise RuntimeError(f"Lỗi khi giải {chunk_info['page_range']} qua Gemini API: {last_err}")

    @staticmethod
    def solve_via_gemini_api(pdf_text, api_key, model="gemini-2.5-flash", progress_callback=None):
        full_cache = AISolver._get_cache_path("full_doc", pdf_text)
        if os.path.exists(full_cache):
            try:
                with open(full_cache, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                    if cached and not AISolver._has_fallback_card(cached):
                        if progress_callback:
                            progress_callback(68, f"Đã tải nhanh {len(cached)} bài tập từ bộ nhớ đệm AI.")
                        return cached
            except Exception:
                pass

        chunks = split_pdf_text_into_chunks(pdf_text, max_chars=1200)
        total = len(chunks)
        results_by_idx = {}

        with ThreadPoolExecutor(max_workers=min(4, total)) as executor:
            future_map = {
                executor.submit(AISolver._solve_single_chunk_gemini, c, api_key, model, 0): c
                for c in chunks
            }
            done_count = 0
            for fut in as_completed(future_map):
                c = future_map[fut]
                items = fut.result()
                results_by_idx[c["index"]] = items
                done_count += 1
                if progress_callback:
                    pct = 30 + int(38 * done_count / total)
                    progress_callback(
                        pct,
                        f"AI đã giải xong phần {done_count}/{total} ({c['page_range']}, +{len(items)} bài)..."
                    )

        all_cards = []
        for idx in sorted(results_by_idx.keys()):
            all_cards.extend(results_by_idx[idx])
        all_cards = _merge_split_cards(all_cards)

        if all_cards:
            with open(full_cache, "w", encoding="utf-8") as f:
                json.dump(all_cards, f, ensure_ascii=False, indent=2)

        return all_cards

    @staticmethod
    def _prepare_isolated_agy_env():
        """
        Prepares an isolated HOME directory for background agy calls so they never
        pollute the user's real ~/.gemini/antigravity-cli chat history.
        """
        real_home = os.path.expanduser("~")
        iso_home = os.path.join(CACHE_DIR, "isolated_home")
        iso_workdir = os.path.join(iso_home, "workdir")
        iso_agy_dir = os.path.join(iso_home, ".gemini", "antigravity-cli")
        real_agy_dir = os.path.join(real_home, ".gemini", "antigravity-cli")

        os.makedirs(iso_workdir, exist_ok=True)
        os.makedirs(iso_agy_dir, exist_ok=True)

        for item in ["jetski_state.pbtxt", "settings.json", "installation_id", "builtin"]:
            src = os.path.join(real_agy_dir, item)
            dst = os.path.join(iso_agy_dir, item)
            if os.path.exists(src) and not os.path.exists(dst):
                try:
                    os.symlink(src, dst)
                except Exception:
                    pass

        env = os.environ.copy()
        env["HOME"] = iso_home
        return env, iso_workdir

    @staticmethod
    def cleanup_agy_temp_conversations():
        """
        Cleans up any automated MathNote Studio conversations from both the isolated
        and real ~/.gemini/antigravity-cli directories so /resume stays 100% clean.
        """
        import sqlite3
        real_home = os.path.expanduser("~")
        iso_home = os.path.join(CACHE_DIR, "isolated_home")

        for home_root in [iso_home, real_home]:
            base = os.path.join(home_root, ".gemini", "antigravity-cli")
            db_path = os.path.join(base, "conversation_summaries.db")
            if not os.path.exists(db_path):
                continue
            try:
                conn = sqlite3.connect(db_path)
                cur = conn.cursor()
                cur.execute("""
                    SELECT conversation_id FROM conversation_summaries
                    WHERE preview LIKE "Bạn là chuyên gia giảng dạy Toán%"
                       OR preview LIKE "Trả về đúng chuỗi JSON:%"
                """)
                cids = set(r[0] for r in cur.fetchall())
                if not cids:
                    conn.close()
                    continue

                for cid in cids:
                    cur.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", (cid,))
                    cur.execute("DELETE FROM conversations_fts WHERE conversation_id = ?", (cid,))
                conn.commit()
                conn.close()

                meta_path = os.path.join(base, "cache", "conversation_metadata.json")
                if os.path.exists(meta_path):
                    with open(meta_path, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                    if "conversations" in meta and isinstance(meta["conversations"], dict):
                        for cid in cids:
                            meta["conversations"].pop(cid, None)
                    with open(meta_path, "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False, indent=2)

                pb_path = os.path.join(base, "jetbox_summaries_proto.pb")
                if os.path.exists(pb_path):
                    raw = open(pb_path, "rb").read()
                    pos = 0
                    kept_chunks = []
                    while pos < len(raw):
                        start_pos = pos
                        pos += 1
                        shift = 0
                        length = 0
                        while True:
                            b = raw[pos]
                            pos += 1
                            length |= (b & 0x7f) << shift
                            if not (b & 0x80):
                                break
                            shift += 7
                        payload = raw[pos:pos+length]
                        pos += length
                        cid = payload[2:38].decode("ascii", errors="ignore")
                        if cid not in cids:
                            kept_chunks.append(raw[start_pos:pos])
                    with open(pb_path, "wb") as f:
                        f.write(b"".join(kept_chunks))

                for cid in cids:
                    for p in [
                        os.path.join(base, "conversations", f"{cid}.db"),
                        os.path.join(base, "presence", f"{cid}.lock"),
                        os.path.join(base, "annotations", f"{cid}.pbtxt"),
                        os.path.join(base, "annotations", f"{cid}.pb"),
                    ]:
                        if os.path.exists(p):
                            os.remove(p)
                    bdir = os.path.join(base, "brain", cid)
                    if os.path.isdir(bdir):
                        shutil.rmtree(bdir, ignore_errors=True)
            except Exception:
                pass

    @staticmethod
    def _solve_single_chunk_agy(agy_bin, chunk_info, depth=0):
        chunk_text = chunk_info["text"]
        chapter_hint = chunk_info.get("chapter_hint", "")
        expected_ids = chunk_info.get("expected_ids") or []
        expected_count = len(expected_ids)

        cache_file = AISolver._get_cache_path("agy_chunk", chunk_text)
        if os.path.exists(cache_file):
            try:
                with open(cache_file, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                    if cached and len(cached) >= expected_count and not AISolver._has_fallback_card(cached):
                        return AISolver._normalize_chunk_items(cached, chunk_info)
            except Exception:
                pass

        chap_line = f"\n- Chương hiện tại được phát hiện: \"{chapter_hint}\". Nếu trong đoạn có tiêu đề chương mới hãy cập nhật trường \"chapter\" tương ứng." if chapter_hint else ""
        ids_line = (
            f"\n- BẮT BUỘC trả về ĐÚNG {expected_count} đối tượng JSON theo ĐÚNG THỨ TỰ các câu sau: {', '.join(expected_ids)} "
            f"(TUYỆT ĐỐI KHÔNG bỏ sót câu nào, KHÔNG tách 1 câu thành nhiều đối tượng)."
            if expected_ids else ""
        )

        # Tier 1: Tool-verified mode (allows 1 Python verification script, bans search_web)
        rule_tier1 = (
            "LƯU Ý VỀ ĐỘ CHÍNH XÁC, NGUYÊN VĂN ĐỀ BÀI VÀ TỐC ĐỘ KHI DÙNG TOOL:\n"
            "- TUYỆT ĐỐI KHÔNG ĐƯỢC SỬA ĐỀ BÀI: Giữ nguyên văn 100% câu chữ, số liệu, dấu, điều kiện và các ý nhỏ (a), (b), (c)... của đề gốc trong trường 'problem'.\n"
            "- TUYỆT ĐỐI CẤM GỌI `search_web` (KHÔNG tìm kiếm web dưới mọi hình thức).\n"
            "- Bạn ĐƯỢC PHÉP dùng `run_command` chạy Python (thư viện chuẩn `math`, `fractions` hoặc `numpy`; không dùng `sympy`) tối đa 1 lần duy nhất để kiểm chứng kết quả, sau đó trả về ngay mảng JSON `[...]`.\n"
            "- Gộp các ý nhỏ (a), (b), (c)... của cùng một Câu vào chung 1 đối tượng JSON duy nhất của Câu đó. Dùng dấu nháy đơn cho thuộc tính HTML (ví dụ class='sol-p')."
            f"{ids_line}{chap_line}"
        )
        # Tier 2: Fast direct-solve fallback (strictly NO tools, guaranteed fast completion if Tier 1 times out)
        rule_tier2 = (
            "CHẾ ĐỘ GIẢI NHANH TRỰC TIẾP (KHÔNG DÙNG TOOL):\n"
            "- TUYỆT ĐỐI KHÔNG gọi bất kỳ công cụ/tool nào (KHÔNG `search_web`, KHÔNG `run_command`, KHÔNG `read_file`, KHÔNG `write_file`).\n"
            "- Tự giải trực tiếp bằng kiến thức toán học và trả về ngay mảng JSON `[...]` trong ĐÚNG 1 LƯỢT DUY NHẤT.\n"
            "- TUYỆT ĐỐI KHÔNG ĐƯỢC SỬA ĐỀ BÀI: Giữ nguyên văn 100% đề gốc trong 'problem'.\n"
            "- Gộp các ý nhỏ (a), (b), (c)... của cùng một Câu vào chung 1 đối tượng JSON. Dùng dấu nháy đơn cho thuộc tính HTML (class='sol-p')."
            f"{ids_line}{chap_line}"
        )

        # Dynamically resolve available non-Argon Medium model (never fall back to Argon)
        model_id = AISolver.resolve_agy_model(agy_bin)
        tiers = [
            ("tool_verified", rule_tier1, 115),
            ("fast_direct", rule_tier2, 115),
        ]
        last_err = None

        real_home = os.path.expanduser("~")
        real_agy_dir = os.path.join(real_home, ".gemini", "antigravity-cli")

        for tier_name, rule_text, timeout_sec in tiers:
            prompt = (
                f"{SYSTEM_PROMPT}\n{rule_text}\n\n"
                f"Hãy phân tích và giải toàn bộ các câu bài tập trong phần tài liệu sau "
                f"({chunk_info['page_range']}) và CHỈ trả về mảng JSON `[...]`:\n\n"
                f"{chunk_text}"
            )
            with tempfile.TemporaryDirectory(prefix="agy_worker_") as iso_home:
                iso_workdir = os.path.join(iso_home, "workdir")
                iso_agy_dir = os.path.join(iso_home, ".gemini", "antigravity-cli")
                os.makedirs(iso_workdir, exist_ok=True)
                os.makedirs(iso_agy_dir, exist_ok=True)

                for item in ["jetski_state.pbtxt", "settings.json", "installation_id", "builtin"]:
                    src = os.path.join(real_agy_dir, item)
                    dst = os.path.join(iso_agy_dir, item)
                    if os.path.exists(src) and not os.path.exists(dst):
                        try:
                            os.symlink(src, dst)
                        except Exception:
                            pass

                iso_env = os.environ.copy()
                iso_env["HOME"] = iso_home

                # Do NOT pass --effort when model_id already encodes effort suffix (-low/-medium/-high/-xhigh)
                cmd = [
                    agy_bin,
                    "--disable-slash-commands",
                    "--dangerously-skip-permissions",
                    "--model", model_id,
                    "-p", prompt,
                    "--print-timeout", f"{timeout_sec}s"
                ]

                try:
                    res = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=timeout_sec + 15,
                        cwd=iso_workdir,
                        env=iso_env
                    )
                    out = (res.stdout or "").strip()
                    if not out and res.stderr:
                        last_err = res.stderr.strip()
                        continue
                    # Strict JSON parse (NEVER silently drop truncated questions!)
                    items = parse_ai_json_array(out, allow_salvage=False)
                    if expected_count > 0 and len(items) < expected_count:
                        last_err = f"Thiếu câu: yêu cầu {expected_count} ({expected_ids}), AI chỉ trả về {len(items)}"
                        continue
                    if items is not None and (len(items) > 0 or depth > 0):
                        items = AISolver._normalize_chunk_items(items, chunk_info)
                        with open(cache_file, "w", encoding="utf-8") as f:
                            json.dump(items, f, ensure_ascii=False, indent=2)
                        return items
                except Exception as e:
                    last_err = str(e)

        # Tier 3: If failed or missing questions, split cleanly by question boundaries (or sub-items) and solve each!
        if depth < 3:
            c1, c2 = AISolver._split_chunk_info_in_half(chunk_info)
            if c1 and c2:
                items = (
                    AISolver._solve_single_chunk_agy(agy_bin, c1, depth + 1)
                    + AISolver._solve_single_chunk_agy(agy_bin, c2, depth + 1)
                )
                if items:
                    if not AISolver._has_fallback_card(items):
                        with open(cache_file, "w", encoding="utf-8") as f:
                            json.dump(items, f, ensure_ascii=False, indent=2)
                    return items

        # Zero-Crash Graceful Fallback: never abort the entire PDF export because of 1 stubborn sub-chunk
        safe_prob = chunk_text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")
        fb_id = expected_ids[0] if len(expected_ids) == 1 else str(chunk_info["page_range"])
        fb = {
            "id": fb_id,
            "chapter": chapter_hint,
            "title": f"{chunk_info['page_range']} (Cần kiểm tra lại)",
            "problem": safe_prob,
            "concept": "<ul><li><strong>Lưu ý:</strong> Phần này vượt quá thời gian xử lý tự động nên hệ thống giữ nguyên đề gốc để không làm gián đoạn việc xuất PDF.</li></ul>",
            "hint": "<p><strong>Định hướng cách làm:</strong> Xem trực tiếp đề gốc phía trên và đối chiếu lý thuyết chương tương ứng.</p>",
            "solution_html": f"<p class='sol-p'>⚠️ Không thể giải tự động phần này sau nhiều lượt thử ({last_err}). Vui lòng chạy lại riêng phần này nếu cần.</p>",
            "num_lines": 10,
            "_is_fallback": True,
            "_last_err": str(last_err)
        }
        if chunk_info.get("merge_key"):
            fb["_merge_key"] = chunk_info["merge_key"]
        return [fb]

    @staticmethod
    def solve_via_agy_cli(pdf_text, progress_callback=None):
        agy_bin = find_agy_binary()
        model_id = AISolver.resolve_agy_model(agy_bin)

        full_cache = AISolver._get_cache_path("full_doc", pdf_text)
        if os.path.exists(full_cache):
            try:
                with open(full_cache, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                    # Ignore stale cache if it contains fallback error cards
                    if cached and not AISolver._has_fallback_card(cached):
                        if progress_callback:
                            progress_callback(68, f"Đã tải nhanh {len(cached)} bài tập từ bộ nhớ đệm AI.")
                        return cached
            except Exception:
                pass

        chunks = split_pdf_text_into_chunks(pdf_text, max_chars=950)
        total = len(chunks)
        if progress_callback:
            progress_callback(
                30,
                f"Đã chọn model [{model_id}] • Ghép trang và chia tài liệu thành {total} gói câu hoàn chỉnh..."
            )

        results_by_idx = {}
        with ThreadPoolExecutor(max_workers=min(4, total)) as executor:
            future_map = {
                executor.submit(AISolver._solve_single_chunk_agy, agy_bin, c): c
                for c in chunks
            }
            done_count = 0
            for fut in as_completed(future_map):
                c = future_map[fut]
                items = fut.result()
                results_by_idx[c["index"]] = items
                done_count += 1
                if progress_callback:
                    pct = 30 + int(38 * done_count / total)
                    progress_callback(
                        pct,
                        f"AI đã giải xong phần {done_count}/{total} ({c['page_range']}, +{len(items)} bài)..."
                    )

        all_cards = []
        for idx in sorted(results_by_idx.keys()):
            all_cards.extend(results_by_idx[idx])
        all_cards = _merge_split_cards(all_cards)

        if not all_cards:
            raise RuntimeError("Không tìm thấy dữ liệu bài tập hợp lệ từ kết quả AI CLI.")

        fallback_cards = [c for c in all_cards if AISolver._is_fallback_card(c)]
        if len(fallback_cards) == len(all_cards):
            sample_err = fallback_cards[0].get("_last_err", "Lỗi không xác định")
            raise RuntimeError(f"AI CLI ({model_id}) không giải được phần nào: {sample_err}")

        has_any_fallback = len(fallback_cards) > 0
        for c in all_cards:
            c.pop("_is_fallback", None)
            c.pop("_last_err", None)

        # Only cache full_doc when 100% of cards succeeded cleanly
        if not has_any_fallback:
            with open(full_cache, "w", encoding="utf-8") as f:
                json.dump(all_cards, f, ensure_ascii=False, indent=2)

        return all_cards
