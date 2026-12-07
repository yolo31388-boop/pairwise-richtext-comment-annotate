"""富文本评论与批注锚点 —— 六项反馈修复的可执行实现（纯标准库）。

题面给出的六条故障现象与修复方针（函数名即修复机制）：

1. ``rtc_char_range``      锚点按字符区间：选中一句话时，锚点保存为文档全局
   字符区间 ``[start, end)`` 并精确映射到段落内局部偏移与原文引用；旧实现按
   段落序号 + 错误块下标定位，评论落到上一段末尾的零宽位置。
2. ``rtc_thread_highlight`` 高亮按线程保留：高亮层由根评论（线程）的字符锚点
   派生，键为 ``thread_id``；回复只向线程追加评论，绝不重建/清空高亮，原评论
   的高亮区间在任何回复之后保持不变。
3. ``rtc_version_correct``  漂移按版本校正：锚点携带基础版本与字符区间；文档
   每次编辑版本号 +1，区间按插入/删除变换逐版重映射，并用原文引用复核/搜索
   恢复；旧实现只存段落序号，插入段落后锚点漂移到无关段落。
4. ``rtc_delete_cascade``   删除按级联清理：删除根评论（线程）时按 ``root_id``
   /父子闭包删除整棵子树（根 + 全部回复），侧栏与高亮同步移除；删除单条回复
   只删该条；旧实现只删根卡片，回复仍残留侧栏。
5. ``rtc_multi_order``      多条按位置排序：侧栏是线程的有序视图，按锚点全局
   起始字符排序（同位置按创建序号/id 兜底）；同一段落两个人评论会得到两张
   卡片；旧实现以 ``paragraph_id`` 为键，后一条覆盖前一条。
6. ``rtc_sidebar_follow``   侧栏按文档联动：侧栏顺序恒等于文档位置顺序；滚动
   时按锚点像素位置做 scroll-spy 高亮当前卡片，点击卡片按锚点几何计算滚动
   目标（含钳制与残余报告），双向联动。

除六个场景入口外，还提供 load/build/render/validate/metrics/audit/
fallback/determinism/replay 九个生命周期入口，以及一个真实可驱动的
:class:`RtCommentEngine`。所有公开入口对任意垃圾参数都返回 JSON 安全的
dict，绝不抛异常；``fn(1)`` 返回 ``ok is True`` 的结果字典。
"""

from __future__ import annotations

import hashlib
import html as _html
import json
from typing import Any, Callable, Mapping

MODULE = "fullstack.rtcomment"
SCHEMA = "rtc-anchor/1"
ENTRY_CONTRACT_VERSION = "1.0"

# ---------------------------------------------------------------------------
# 确定性几何 / 夹具常量（跨调用、跨进程一致，供 determinism 校验）
# ---------------------------------------------------------------------------
BASE_TIME = 1_700_000_000_000          # 固定时钟基准（毫秒）
SEPARATOR = "\n"                       # 段落拼接符（全局字符坐标的一部分）

LAYOUT_CHARS_PER_LINE = 28             # 阅读栏每行约 28 个全角字符
LINE_HEIGHT_PX = 24
PARAGRAPH_PAD_Y_PX = 8
PARAGRAPH_GAP_PX = 12
VIEWPORT_HEIGHT_PX = 600
ACTIVE_LINE_OFFSET_PX = 48             # scroll-spy 参考线距视口顶部

# 版本联动实验使用的短视口（使滚动目标与激活探针精确可复现）
FOLLOW_PROBE_VIEWPORT_H = 180
FOLLOW_PROBE_DESIRED_TOP = 48

HIGHLIGHT_COLORS = [
    "rgba(255, 213, 79, 0.45)",
    "rgba(129, 199, 132, 0.45)",
    "rgba(100, 181, 246, 0.45)",
    "rgba(244, 143, 177, 0.45)",
    "rgba(179, 157, 219, 0.45)",
    "rgba(255, 171, 145, 0.45)",
    "rgba(128, 222, 234, 0.45)",
    "rgba(200, 230, 201, 0.50)",
]

# 旧实现（有缺陷）的对照口径
LEGACY_BLOCK_INDEX_BIAS = -1          # 把包装节点算进块序列 -> 选中段的上一块
LEGACY_SIDEBAR_KEY = "paragraph_id"    # 侧栏以段落为键 -> 同段互相覆盖

# ---------------------------------------------------------------------------
# 15 个契约入口（顺序与 tests/test_rtcomment.py 的 CASES 一致）
# ---------------------------------------------------------------------------
CORE_ENTRIES = [
    "rtc_char_range",
    "rtc_thread_highlight",
    "rtc_version_correct",
    "rtc_delete_cascade",
    "rtc_multi_order",
    "rtc_sidebar_follow",
]

LIFECYCLE_ENTRIES = [
    "load_rtcomment",
    "build_rtcomment",
    "render_rtcomment",
    "validate_rtcomment",
    "metrics_rtcomment",
    "audit_rtcomment",
    "fallback_rtcomment",
    "determinism_rtcomment",
    "replay_rtcomment",
]

ALL_ENTRIES = CORE_ENTRIES + LIFECYCLE_ENTRIES  # 共 15 个契约入口

REQUIREMENTS = [
    {"id": "char-range", "entry": "rtc_char_range",
     "title": "锚点按字符区间",
     "fix": "锚点保存全局字符区间 [start,end) 与段落内局部偏移、原文引用，精确到选中句。"},
    {"id": "thread-highlight", "entry": "rtc_thread_highlight",
     "title": "高亮按线程保留",
     "fix": "高亮由根线程锚点派生并按 thread_id 键控，回复只追加评论，不重建/清空高亮。"},
    {"id": "version-correct", "entry": "rtc_version_correct",
     "title": "漂移按版本校正",
     "fix": "锚点带基础版本，文档编辑升版本并按插入/删除变换字符区间，引用复核与搜索恢复。"},
    {"id": "delete-cascade", "entry": "rtc_delete_cascade",
     "title": "删除按级联清理",
     "fix": "删除根线程按 root_id/父子闭包删除根与全部回复，侧栏与高亮同步移除。"},
    {"id": "multi-order", "entry": "rtc_multi_order",
     "title": "多条按位置排序",
     "fix": "侧栏按锚点全局起始字符排序，同段多条全部保留，同位置以创建序号/id 兜底。"},
    {"id": "sidebar-follow", "entry": "rtc_sidebar_follow",
     "title": "侧栏按文档联动",
     "fix": "侧栏顺序跟随文档位置；滚动 scroll-spy 激活卡片，点击卡片按锚点几何滚动。"},
]

PIPELINE_STAGES = [
    "load", "build", "char-range", "thread-highlight", "version-correct",
    "delete-cascade", "multi-order", "sidebar-follow", "canonical_replay",
]

PIPELINE_CONFIG = {
    "load": {"bundle": "rtcomment-demo-bundle", "files": 6},
    "build": {"requirements": 6, "events": 25},
    "char-range": {"coordinate": "global-char-interval", "includes_quote": True},
    "thread-highlight": {"keyed_by": "thread_id", "reply_mutates_highlight": False},
    "version-correct": {"versioned_anchors": True, "range_transform": "insert-delete",
                        "quote_recovery": True},
    "delete-cascade": {"scope": "thread-subtree", "sidebar_sync": True},
    "multi-order": {"sort_by": "anchor_start", "tie_break": ["created_seq", "id"]},
    "sidebar-follow": {"scroll_spy": True, "click_scroll": True, "clamp": True},
    "canonical_replay": {"events": 25, "transitions": 25},
}

BUNDLE_FILES = [
    {"name": "document.json", "kind": "versioned-paragraphs"},
    {"name": "comments.json", "kind": "comment-threads"},
    {"name": "anchors.json", "kind": "char-range-anchors"},
    {"name": "versions.jsonl", "kind": "document-edit-log"},
    {"name": "sidebar.json", "kind": "position-ordered-cards"},
    {"name": "manifest.json", "kind": "manifest"},
]

FALLBACK_PROBE_COUNT = 17

REQUIREMENT_IDS = [r["id"] for r in REQUIREMENTS]

RTC_COUNTER_KEYS = [
    "events", "annotations_added", "comments_added", "replies_added",
    "comments_deleted", "threads_deleted", "replies_cascaded",
    "edits_applied", "anchors_remapped", "anchors_recovered_quote",
    "anchors_lost", "char_range_probes", "highlight_probes",
    "version_probes", "order_probes", "sidebar_syncs", "sidebar_clicks",
    "render_probes", "validation_runs",
]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _to_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    try:
        return str(value)
    except Exception:  # noqa: BLE001
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = _to_str(value).strip()
    if not text:
        return default
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return default


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (set, tuple)):
        return list(obj)
    if isinstance(obj, (bytes, bytearray)):
        return obj.decode("utf-8", "replace")
    return _to_str(obj)


def _deep_copy(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=_json_default))
    except Exception:  # noqa: BLE001
        import copy
        return copy.deepcopy(value)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=_json_default)


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def jsonable(value: Any) -> Any:
    """把任意结果转成 JSON 安全形态（自检脚本 / 外部审计复用）。"""
    return json.loads(json.dumps(value, ensure_ascii=False, default=_json_default))


def _checks(pairs: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for pair in pairs:
        if len(pair) >= 3:
            name, ok, detail = pair[0], pair[1], pair[2]
        elif len(pair) == 2:
            name, ok = pair
            detail = ""
        else:
            name, ok, detail = _to_str(pair), False, "malformed check"
        result.append({"name": _to_str(name), "ok": bool(ok),
                       "detail": _to_str(detail)[:200]})
    return result


def _all_checks_ok(checks: list[Mapping[str, Any]]) -> bool:
    return all(bool(c.get("ok")) for c in checks)


def normalize_config(args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """把公开入口的任意调用参数归一为场景配置。

    约定：``fn(1)`` / ``fn()`` / ``fn(None)`` 走 canonical 演示；
    位置参数为 list/tuple 时视为自定义脚本（replay）；为 Mapping 时合并配置；
    其余垃圾输入只记录类型，不影响 canonical 流程，且绝不抛出。
    """
    cfg: dict[str, Any] = {}
    for key, value in (kwargs or {}).items():
        if isinstance(key, str):
            cfg[key] = value
    if len(args) == 1:
        arg = args[0]
        if isinstance(arg, Mapping):
            for key, value in arg.items():
                if isinstance(key, str):
                    cfg.setdefault(key, value)
        elif isinstance(arg, (list, tuple)):
            cfg["script"] = list(arg)
        elif isinstance(arg, bool):
            cfg["seed"] = int(arg)
        elif isinstance(arg, int):
            cfg["seed"] = arg
        elif isinstance(arg, float):
            cfg["seed"] = int(arg)
        elif isinstance(arg, str):
            cfg["label"] = arg
        elif arg is None:
            cfg["seed"] = 1
        else:
            cfg["garbage_type"] = type(arg).__name__
    elif len(args) > 1:
        cfg["args"] = list(args)
    cfg.setdefault("seed", 1)
    return cfg


def _call_entry(name: str, runner: Callable[[dict[str, Any]], dict[str, Any]],
                args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """统一入口包装：任何异常都转成 ok=False 的 dict，绝不抛出。"""
    try:
        cfg = normalize_config(args, kwargs)
        result = runner(cfg)
        if not isinstance(result, dict):
            result = {"ok": True, "value": result}
        result.setdefault("ok", True)
        result["entry"] = name
        return result
    except Exception as exc:  # noqa: BLE001  契约：入口永不抛出
        return {"ok": False, "entry": name,
                "error": f"{type(exc).__name__}: {exc}"}


def _now(index: int, step_ms: int = 1000) -> int:
    return BASE_TIME + index * step_ms


def _esc(value: Any) -> str:
    return _html.escape(_to_str(value), quote=True)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


# ---------------------------------------------------------------------------
# 文档与字符区间几何（修复 1 的核心：全局字符坐标 + 段落局部映射）
# ---------------------------------------------------------------------------

def normalize_paragraphs(paragraphs: Any) -> list[dict[str, Any]]:
    """把任意段落输入归一为 ``[{"id": str, "text": str}]``，永不抛出。"""
    result: list[dict[str, Any]] = []
    for i, raw in enumerate(_as_list(paragraphs)):
        p = _as_mapping(raw)
        pid = _to_str(p.get("id"), f"p{i + 1}") or f"p{i + 1}"
        text = _to_str(p.get("text"))
        result.append({"id": pid, "text": text})
    return result


def plain_text(paragraphs: Any) -> str:
    """文档全局纯文本：段落之间用单个 ``\\n`` 连接。"""
    return SEPARATOR.join(p["text"] for p in normalize_paragraphs(paragraphs))


def paragraph_span_table(paragraphs: Any) -> list[dict[str, Any]]:
    """每个段落在全局字符坐标中的 ``[start, end)`` 文本区间。

    全局文本 = ``p0.text + '\\n' + p1.text + ...``；分隔符占一个字符，
    位于上一段 ``end`` 处、下一段 ``start - 1`` 处。
    """
    spans: list[dict[str, Any]] = []
    cursor = 0
    paras = normalize_paragraphs(paragraphs)
    for i, p in enumerate(paras):
        text = p["text"]
        start = cursor
        end = start + len(text)
        spans.append({
            "paragraph_id": p["id"], "index": i,
            "start": start, "end": end, "text_len": len(text),
            "separator_at": end if i < len(paras) - 1 else None,
        })
        cursor = end + (1 if i < len(paras) - 1 else 0)
    return spans


def locate_offset(spans: list[Mapping[str, Any]], offset: Any) -> dict[str, Any]:
    """把全局字符偏移映射回段落 + 段落内局部偏移。"""
    pos = _to_int(offset, 0)
    for sp in spans:
        start, end = _to_int(sp.get("start")), _to_int(sp.get("end"))
        if start <= pos <= end:
            return {"paragraph_id": sp.get("paragraph_id"),
                    "paragraph_index": _to_int(sp.get("index")),
                    "local": _clamp(pos - start, 0, _to_int(sp.get("text_len"))),
                    "at_separator": pos == end and sp.get("separator_at") is not None}
    if spans:
        last = spans[-1]
        return {"paragraph_id": last.get("paragraph_id"),
                "paragraph_index": _to_int(last.get("index")),
                "local": _to_int(last.get("text_len")), "at_separator": False}
    return {"paragraph_id": None, "paragraph_index": -1, "local": 0,
            "at_separator": False}


def locate_range(spans: list[Mapping[str, Any]], start: Any,
                 end: Any) -> dict[str, Any]:
    """把全局区间 ``[start, end)`` 映射为段落锚点坐标（支持跨段如实标记）。"""
    s = _to_int(start, 0)
    e = max(_to_int(end, s), s)
    ls = locate_offset(spans, s)
    le = locate_offset(spans, max(e - 1, s))  # 用最后一个字符定位结束段
    same = ls["paragraph_id"] == le["paragraph_id"]
    sp = next((x for x in spans if x.get("paragraph_id") == ls["paragraph_id"]), None)
    start_local = ls["local"]
    end_local = (le["local"] + 1) if same else _to_int(sp.get("text_len")) if sp else e - s
    return {
        "paragraph_id": ls["paragraph_id"],
        "paragraph_index": ls["paragraph_index"],
        "start_local": _clamp(start_local, 0, _to_int(sp.get("text_len"), end_local) if sp else start_local),
        "end_local": _clamp(end_local, start_local, _to_int(sp.get("text_len"), end_local) if sp else end_local),
        "end_paragraph_id": le["paragraph_id"],
        "crosses_paragraphs": not same,
    }


def make_char_anchor(paragraphs: Any, start: Any, end: Any, *,
                     anchor_id: str | None = None, thread_id: str | None = None,
                     base_version: int = 1, quote: str | None = None) -> dict[str, Any]:
    """构造一个字符区间锚点（修复 1 的标准锚点形态）。"""
    paras = normalize_paragraphs(paragraphs)
    spans = paragraph_span_table(paras)
    plain = SEPARATOR.join(p["text"] for p in paras)
    s = _to_int(start, 0)
    e = max(_to_int(end, s), s)
    s = _clamp(s, 0, len(plain))
    e = _clamp(e, s, len(plain))
    loc = locate_range(spans, s, e)
    resolved_quote = plain[s:e]
    if quote is None:
        quote = resolved_quote
    pid = loc["paragraph_id"]
    return {
        "anchor_id": _to_str(anchor_id, f"an-{_to_str(thread_id, 'x')}"),
        "thread_id": _to_str(thread_id),
        "kind": "char-range",
        "base_version": _to_int(base_version, 1),
        "version": _to_int(base_version, 1),
        "start": s,
        "end": e,
        "paragraph_id": pid,
        "paragraph_index": loc["paragraph_index"],
        "start_local": loc["start_local"],
        "end_local": loc["end_local"],
        "crosses_paragraphs": loc["crosses_paragraphs"],
        "quote": quote,
        "quote_matches": quote == resolved_quote,
        "status": "ok" if e > s else "zero-width",
        "recovery": "none",
    }


def anchor_from_quote(paragraphs: Any, paragraph_id: str, quote: str, *,
                      thread_id: str | None = None,
                      base_version: int = 1) -> dict[str, Any] | None:
    """在指定段落中按原文引用定位区间（UI 选区 / 脚本事件的便捷入口）。"""
    paras = normalize_paragraphs(paragraphs)
    pid = _to_str(paragraph_id)
    p = next((x for x in paras if x["id"] == pid), None)
    if p is None:
        return None
    idx = p["text"].find(quote)
    if idx < 0:
        return None
    spans = paragraph_span_table(paras)
    sp = next((x for x in spans if x["paragraph_id"] == pid), None)
    if sp is None:
        return None
    s = _to_int(sp["start"]) + idx
    e = s + len(quote)
    return make_char_anchor(paras, s, e, thread_id=thread_id,
                             base_version=base_version, quote=quote)


# ---------------------------------------------------------------------------
# 版本校正：区间随编辑变换（修复 3 的核心）
# ---------------------------------------------------------------------------

def transform_point_insert(p: int, pos: int, length: int) -> int:
    """插入变换：位置 ``pos`` 处插入 ``length`` 字符；位于插入点及之后的边界右移。

    边界约定：在锚点起点处插入视为插在锚点原文之前，锚点整体右移。
    """
    return p + length if p >= pos else p


def transform_point_delete(p: int, ds: int, de: int) -> int:
    """删除变换：删除全局区间 ``[ds, de)``；区间内边界坍缩到 ``ds``。"""
    if p <= ds:
        return p
    if p >= de:
        return p - (de - ds)
    return ds


def transform_range_through_edit(start: Any, end: Any, edit: Mapping[str, Any]) -> tuple[int, int]:
    """把 ``[start, end)`` 按一次编辑（当前坐标帧）变换到新坐标。

    edit 形态：``{"kind": "insert", "pos": int, "length": int}`` 或
    ``{"kind": "delete", "start": int, "end": int}``。
    """
    s, e = _to_int(start), max(_to_int(end), _to_int(start))
    kind = _to_str(_as_mapping(edit).get("kind"), "insert")
    if kind == "delete":
        ds, de = _to_int(edit.get("start")), _to_int(edit.get("end"))
        ns = transform_point_delete(s, ds, de)
        ne = transform_point_delete(e, ds, de)
    else:
        pos, length = _to_int(edit.get("pos")), max(_to_int(edit.get("length")), 0)
        ns = transform_point_insert(s, pos, length)
        ne = transform_point_insert(e, pos, length)
    return min(ns, ne), max(ns, ne)


def recover_anchor_quote(paragraphs: Any, anchor: Mapping[str, Any]) -> dict[str, Any]:
    """区间与引用不一致时的安全网：在当前文本中精确搜索引用并重新锚定。"""
    paras = normalize_paragraphs(paragraphs)
    plain = SEPARATOR.join(p["text"] for p in paras)
    quote = _to_str(anchor.get("quote"))
    if not quote:
        return {"recovered": False, "reason": "empty-quote"}
    pos = plain.find(quote)
    if pos < 0:
        return {"recovered": False, "reason": "quote-not-found",
                "anchor_status": "lost"}
    new_anchor = make_char_anchor(paras, pos, pos + len(quote),
                                  anchor_id=_to_str(anchor.get("anchor_id")),
                                  thread_id=_to_str(anchor.get("thread_id")),
                                  base_version=_to_int(anchor.get("base_version"), 1),
                                  quote=quote)
    new_anchor["version"] = _to_int(anchor.get("version"), new_anchor["version"])
    new_anchor["recovery"] = "quote-search"
    return {"recovered": True, "anchor": new_anchor, "found_start": pos,
            "found_end": pos + len(quote)}


# ---------------------------------------------------------------------------
# 布局几何：字符坐标 -> 像素坐标，供侧栏联动 / scroll-spy
# ---------------------------------------------------------------------------

def layout_document(paragraphs: Any, *, chars_per_line: int = LAYOUT_CHARS_PER_LINE,
                     line_height: int = LINE_HEIGHT_PX, pad_y: int = PARAGRAPH_PAD_Y_PX,
                     gap: int = PARAGRAPH_GAP_PX) -> dict[str, Any]:
    """确定性块布局：每段按每行 ``chars_per_line`` 个全角字符折行。"""
    cpl = max(_to_int(chars_per_line, LAYOUT_CHARS_PER_LINE), 1)
    lh = max(_to_int(line_height, LINE_HEIGHT_PX), 1)
    py = max(_to_int(pad_y, PARAGRAPH_PAD_Y_PX), 0)
    gp = max(_to_int(gap, PARAGRAPH_GAP_PX), 0)
    blocks: list[dict[str, Any]] = []
    top = 0
    for i, p in enumerate(normalize_paragraphs(paragraphs)):
        text = p["text"]
        lines = max(1, (len(text) + cpl - 1) // cpl)
        height = 2 * py + lines * lh
        blocks.append({"paragraph_id": p["id"], "index": i, "top": top,
                       "height": height, "bottom": top + height,
                       "lines": lines, "text_len": len(text)})
        top += height + gp
    doc_height = blocks[-1]["bottom"] if blocks else 0
    return {"blocks": blocks, "doc_height": doc_height,
            "chars_per_line": cpl, "line_height": lh, "pad_y": py, "gap": gp}


def anchor_pixel_y(layout: Mapping[str, Any], paragraph_id: Any,
                   start_local: Any) -> int | None:
    """锚点起点所在行的文档纵坐标（含段落内边距与折行偏移）。"""
    pid = _to_str(paragraph_id)
    block = next((b for b in layout.get("blocks", [])
                  if b.get("paragraph_id") == pid), None)
    if block is None:
        return None
    cpl = max(_to_int(layout.get("chars_per_line"), LAYOUT_CHARS_PER_LINE), 1)
    lh = _to_int(layout.get("line_height"), LINE_HEIGHT_PX)
    py = _to_int(layout.get("pad_y"), PARAGRAPH_PAD_Y_PX)
    local = max(_to_int(start_local), 0)
    line = local // cpl
    return _to_int(block.get("top")) + py + line * lh


def clamp_scroll_target(raw_target: Any, scroll_y: Any, doc_height: Any,
                        viewport_h: Any) -> dict[str, Any]:
    """滚动目标钳制到 ``[0, doc_height - viewport_h]``，如实报告钳制方向。"""
    raw = _to_int(raw_target, 0)
    before = max(_to_int(scroll_y, 0), 0)
    max_scroll = max(0, _to_int(doc_height, 0) - max(_to_int(viewport_h, 0), 0))
    target = _clamp(raw, 0, max_scroll)
    edge = "none"
    if raw < 0:
        edge = "zero"
    elif raw > max_scroll:
        edge = "max"
    return {"scroll_y_before": before, "raw_target": raw, "scroll_y_target": target,
            "max_scroll": max_scroll, "delta_scroll": target - before,
            "clamped": edge != "none", "clamp_edge": edge}


def scroll_spy(layout: Mapping[str, Any], anchor_marks: list[Mapping[str, Any]],
               scroll_y: Any, viewport_h: Any, *,
               active_offset: int = ACTIVE_LINE_OFFSET_PX) -> dict[str, Any]:
    """滚动联动：以 ``scroll_y + active_offset`` 阅读线为基准，取最近的锚点。

    锚点形态：``{"thread_id", "paragraph_id", "start_local", "start"}``。
    阅读线落在某锚点行上时激活该线程；同一纵坐标按文档起始位置兜底。
    """
    sy = max(_to_int(scroll_y, 0), 0)
    vh = max(_to_int(viewport_h, VIEWPORT_HEIGHT_PX), 1)
    line = sy + _to_int(active_offset, ACTIVE_LINE_OFFSET_PX)
    positioned: list[dict[str, Any]] = []
    for mark in anchor_marks:
        y = anchor_pixel_y(layout, mark.get("paragraph_id"), mark.get("start_local"))
        if y is None:
            continue
        positioned.append({"thread_id": _to_str(mark.get("thread_id")),
                           "y": y, "start": _to_int(mark.get("start"), 0),
                           "visible": sy <= y < sy + vh})
    if not positioned:
        return {"active_thread_id": None, "reading_line": line, "marks": []}
    # 阅读线之上（含）最近的锚点；若阅读线在所有锚点之前，则取文档第一个。
    above = [m for m in positioned if m["y"] <= line]
    if above:
        active = sorted(above, key=lambda m: (-m["y"], m["start"]))[0]["thread_id"]
    else:
        active = sorted(positioned, key=lambda m: (m["y"], m["start"]))[0]["thread_id"]
    return {"active_thread_id": active, "reading_line": line,
            "marks": sorted(positioned, key=lambda m: (m["y"], m["start"]))}


def sort_threads_by_position(items: Any) -> list[dict[str, Any]]:
    """多条批注按文档位置排序：全局起始字符升序，同位置按创建序号/id 兜底。"""
    rows = [dict(x) for x in _as_list(items) if isinstance(x, Mapping)]
    rows.sort(key=lambda it: (
        _to_int(it.get("start", it.get("position")), 0),
        _to_int(it.get("created_seq"), 0),
        _to_str(it.get("thread_id") or it.get("id") or ""),
    ))
    return rows


# ---------------------------------------------------------------------------
# 确定性 canonical 夹具（8 段文档 + 7 个线程 + 5 条回复 = 12 条评论）
# ---------------------------------------------------------------------------

CANONICAL_PARAGRAPHS: list[dict[str, str]] = [
    {"id": "p1", "text": "批注功能上线后，团队开始集中处理锚点漂移问题，目标是让每条评论都精确落在选中的文字上。"},
    {"id": "p2", "text": "选中任意一句话，右侧栏都会生成一条对应的评论卡片，卡片与原文区间一一对应。"},
    {"id": "p3", "text": "同一段落可以被多位读者同时批注，所有卡片按文档顺序排列，互不覆盖。"},
    {"id": "p4", "text": "发布说明里写着：本次版本把字符区间作为唯一锚点坐标，段落序号只作展示辅助。"},
    {"id": "p5", "text": "回复不会重建高亮层，根评论的高亮会跟随整个线程保留，直到线程被级联删除。"},
    {"id": "p6", "text": "侧栏与文档双向联动：滚动时高亮当前卡片，点击卡片即可滚动到原文位置。"},
    {"id": "p7", "text": "尾部补充说明：锚点坐标、版本校正与侧栏联动均在纯标准库模型中确定性执行。"},
    {"id": "p8", "text": "文档末尾：所有边界情况都有对应的探针与自检，保证行为可复现、可审计。"},
]

CANONICAL_QUOTES = {
    "th-char": ("p2", "右侧栏都会生成一条对应的评论卡片", "林晓", "u-lin",
                "这句话的选区和我想批注的句子完全一致。"),
    "th-multi-a": ("p3", "同一段落可以被多位读者同时批注", "林晓", "u-lin",
                   "同一段落里的第一条批注，按位置排在最前。"),
    "th-multi-b": ("p3", "所有卡片按文档顺序排列", "陈默", "u-chen",
                   "第二条批注也必须出现在侧栏里。"),
    "th-ver": ("p4", "字符区间作为唯一锚点坐标", "赵启", "u-zhao",
               "锚点必须是字符区间加版本号，不能只存段落序号。"),
    "th-hl": ("p5", "根评论的高亮会跟随整个线程保留", "周雨", "u-zhou",
              "回复之后根评论的高亮不应该消失。"),
    "th-follow": ("p6", "侧栏与文档双向联动", "苏晴", "u-su",
                  "侧栏卡片和原文滚动应该双向联动。"),
    "th-del": ("p6", "点击卡片即可滚动到原文位置", "管理员", "u-admin",
               "这条根评论及其回复将用于级联删除验证。"),
}

CANONICAL_REPLIES: list[dict[str, str]] = [
    {"id": "rc-hl-r1", "thread_id": "th-hl", "author": "陈默", "author_id": "u-chen",
     "text": "同意，高亮属于线程而不是某一条回复。"},
    {"id": "rc-hl-r2", "thread_id": "th-hl", "author": "林晓", "author_id": "u-lin",
     "text": "我再回复一条，高亮应该原样保留。"},
    {"id": "rc-del-r1", "thread_id": "th-del", "author": "周雨", "author_id": "u-zhou",
     "text": "删除根评论时我这条回复也要被清掉。"},
    {"id": "rc-del-r2", "thread_id": "th-del", "author": "陈默", "author_id": "u-chen",
     "text": "侧栏里不能留下孤儿回复卡片。"},
    {"id": "rc-del-r3", "thread_id": "th-del", "author": "苏晴", "author_id": "u-su",
     "text": "级联清理后计数应当归零。"},
]


def build_canonical_document() -> dict[str, Any]:
    return {"version": 1, "paragraphs": _deep_copy(CANONICAL_PARAGRAPHS)}


def make_comment(comment_id: Any, author: Any, text: Any, *,
                 author_id: str = "", parent_id: str | None = None,
                 root_id: str | None = None, thread_id: str | None = None,
                 anchor: Mapping[str, Any] | None = None,
                 created_seq: int = 0) -> dict[str, Any]:
    cid = _to_str(comment_id)
    root = _to_str(root_id or thread_id or (cid if parent_id is None else ""))
    return {
        "id": cid,
        "author": _to_str(author, "匿名用户"),
        "author_id": _to_str(author_id, f"u-{cid}"),
        "text": _to_str(text),
        "parent_id": None if parent_id is None else _to_str(parent_id),
        "root_id": root or cid,
        "thread_id": _to_str(thread_id or root or cid),
        "anchor": _deep_copy(dict(anchor)) if isinstance(anchor, Mapping) else None,
        "created_seq": _to_int(created_seq),
        "created_at": _now(_to_int(created_seq, 1)),
    }


def build_canonical_comments(document: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """按确定性夹具构造 12 条评论（7 个带字符锚点的根线程 + 5 条回复）。"""
    doc = document if isinstance(document, Mapping) else build_canonical_document()
    paras = doc.get("paragraphs", CANONICAL_PARAGRAPHS)
    comments: list[dict[str, Any]] = []
    seq = 0
    for tid, (pid, quote, author, author_id, text) in CANONICAL_QUOTES.items():
        seq += 1
        anchor = anchor_from_quote(paras, pid, quote, thread_id=tid,
                                    base_version=_to_int(doc.get("version"), 1))
        comments.append(make_comment(tid, author, text, author_id=author_id,
                                     parent_id=None, root_id=tid, thread_id=tid,
                                     anchor=anchor, created_seq=seq))
    for rep in CANONICAL_REPLIES:
        seq += 1
        comments.append(make_comment(rep["id"], rep["author"], rep["text"],
                                     author_id=rep["author_id"],
                                     parent_id=rep["thread_id"],
                                     root_id=rep["thread_id"],
                                     thread_id=rep["thread_id"],
                                     created_seq=seq))
    return comments


# ---------------------------------------------------------------------------
# 评论存储：线程、级联删除、侧栏有序视图、高亮派生
# ---------------------------------------------------------------------------

class RtCommentStore:
    """评论/线程存储。侧栏与高亮都是该存储的派生视图（单一事实源）。"""

    def __init__(self) -> None:
        self.comments: dict[str, dict[str, Any]] = {}
        self._auto_seq = 0

    # ---- 写入 ----
    def add(self, comment: Mapping[str, Any]) -> dict[str, Any]:
        c = _deep_copy(dict(comment))
        cid = _to_str(c.get("id"))
        if not cid:
            self._auto_seq += 1
            cid = f"rc-auto-{self._auto_seq}"
            c["id"] = cid
        c.setdefault("thread_id", c.get("root_id") or cid)
        c.setdefault("root_id", c["thread_id"])
        c.setdefault("parent_id", None)
        c.setdefault("created_seq", len(self.comments) + 1)
        c.setdefault("created_at", _now(_to_int(c.get("created_seq"), 1)))
        c.setdefault("author", "匿名用户")
        c.setdefault("author_id", f"u-{cid}")
        c.setdefault("text", "")
        c.setdefault("anchor", None)
        self.comments[cid] = c
        return c

    def add_root_annotation(self, *, thread_id: str | None = None,
                            comment_id: str | None = None,
                            anchor: Mapping[str, Any],
                            author: str = "匿名用户", author_id: str = "",
                            text: str = "", created_seq: int | None = None) -> dict[str, Any]:
        # 不变量：根评论自身的 id 就是线程 id（回复按 root_id=tid 归组、
        # 侧栏/高亮按根 id 键控）。若调用方同时给了不同的 comment_id，
        # 以线程 id 为唯一身份，避免出现“根 id != root_id”的分裂线程。
        tid = _to_str(thread_id or comment_id or f"th-auto-{len(self.comments) + 1}")
        cid = tid
        existing_seq = max((_to_int(c.get("created_seq")) for c in self.comments.values()),
                           default=0)
        return self.add(make_comment(cid, author, text, author_id=author_id,
                                     parent_id=None, root_id=tid, thread_id=tid,
                                     anchor=anchor,
                                     created_seq=created_seq if created_seq is not None
                                     else existing_seq + 1))

    def add_reply(self, thread_id: Any, *, comment_id: str | None = None,
                  author: str = "匿名用户", author_id: str = "",
                  text: str = "") -> dict[str, Any]:
        tid = _to_str(thread_id)
        if tid not in self.comments:
            return {"ok": False, "reason": "thread-missing", "thread_id": tid}
        self._auto_seq += 1
        cid = _to_str(comment_id or f"rc-reply-{self._auto_seq}")
        seq = max((_to_int(c.get("created_seq")) for c in self.comments.values()), default=0) + 1
        c = self.add(make_comment(cid, author, text, author_id=author_id,
                                  parent_id=tid, root_id=tid, thread_id=tid,
                                  created_seq=seq))
        return {"ok": True, "comment": c, "comment_id": cid, "thread_id": tid}

    # ---- 读取 ----
    def get(self, cid: Any) -> dict[str, Any] | None:
        return self.comments.get(_to_str(cid))

    def root_ids(self) -> list[str]:
        roots = [c for c in self.comments.values() if c.get("parent_id") is None]
        roots.sort(key=lambda c: (_to_int(c.get("created_seq")), _to_str(c.get("id"))))
        return [_to_str(c["id"]) for c in roots]

    def roots(self) -> list[dict[str, Any]]:
        return [self.comments[cid] for cid in self.root_ids()]

    def reply_ids(self, thread_id: Any) -> list[str]:
        tid = _to_str(thread_id)
        replies = [c for c in self.comments.values()
                   if _to_str(c.get("root_id") or c.get("thread_id")) == tid
                   and c.get("parent_id") is not None]
        replies.sort(key=lambda c: (_to_int(c.get("created_seq")), _to_str(c.get("id"))))
        return [_to_str(c["id"]) for c in replies]

    def thread_comments(self, thread_id: Any) -> list[dict[str, Any]]:
        tid = _to_str(thread_id)
        ids = [tid] + self.reply_ids(tid)
        return [self.comments[i] for i in ids if i in self.comments]

    def descendant_ids(self, cid: Any) -> list[str]:
        """按 parent_id 闭包求后代（删除单条回复时级联其子回复）。"""
        cid_text = _to_str(cid)
        children: dict[str, list[str]] = {}
        for c in self.comments.values():
            pid = c.get("parent_id")
            if pid is not None:
                children.setdefault(_to_str(pid), []).append(_to_str(c["id"]))
        out: list[str] = []
        stack = list(children.get(cid_text, []))
        seen = {cid_text}
        while stack:
            cur = stack.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            out.append(cur)
            stack.extend(children.get(cur, []))
        return out

    # ---- 删除（修复 4：级联清理）----
    def delete(self, cid: Any) -> dict[str, Any]:
        """删除一条评论；若为根线程则级联删除整棵线程子树。

        返回 ``deleted_ids``（含被删根/目标本身）与 ``cascade`` 标记。
        """
        cid_text = _to_str(cid)
        target = self.comments.get(cid_text)
        if target is None:
            return {"ok": False, "reason": "comment-missing", "deleted_ids": [],
                    "cascade": False}
        if target.get("parent_id") is None:
            # 根评论：按线程整棵清理（root_id 闭包 + parent 后代闭包双保险）。
            thread_ids = {cid_text} | {
                _to_str(c["id"]) for c in self.comments.values()
                if _to_str(c.get("root_id") or c.get("thread_id")) == cid_text
            }
            thread_ids.update(self.descendant_ids(cid_text))
            deleted = [cid_text] + sorted(thread_ids - {cid_text})
            for did in deleted:
                self.comments.pop(did, None)
            return {"ok": True, "deleted_ids": deleted, "cascade": True,
                    "scope": "thread"}
        # 回复：删除该条及其后代（正常夹具中回复均直接挂根，故通常只删一条）。
        descendants = self.descendant_ids(cid_text)
        deleted = [cid_text] + descendants
        for did in deleted:
            self.comments.pop(did, None)
        return {"ok": True, "deleted_ids": deleted,
                "cascade": len(deleted) > 1, "scope": "reply-subtree"}

    # ---- 派生视图 ----
    def highlights(self) -> list[dict[str, Any]]:
        """高亮层：每个根线程一条，键为 thread_id；回复不参与、不影响。"""
        out: list[dict[str, Any]] = []
        for idx, root in enumerate(self.roots()):
            anchor = root.get("anchor")
            if not isinstance(anchor, Mapping):
                continue
            out.append({
                "thread_id": _to_str(root.get("id")),
                "anchor_id": _to_str(anchor.get("anchor_id")),
                "paragraph_id": anchor.get("paragraph_id"),
                "start": _to_int(anchor.get("start")),
                "end": _to_int(anchor.get("end")),
                "start_local": _to_int(anchor.get("start_local")),
                "end_local": _to_int(anchor.get("end_local")),
                "quote": _to_str(anchor.get("quote")),
                "status": _to_str(anchor.get("status"), "ok"),
                "recovery": _to_str(anchor.get("recovery"), "none"),
                "color_index": idx % len(HIGHLIGHT_COLORS),
                "color": HIGHLIGHT_COLORS[idx % len(HIGHLIGHT_COLORS)],
            })
        return out

    def sidebar_items(self, *, include_replies: bool = True) -> list[dict[str, Any]]:
        """侧栏卡片：按锚点位置排序的线程视图（修复 5）。"""
        items: list[dict[str, Any]] = []
        for root in self.roots():
            anchor = root.get("anchor") if isinstance(root.get("anchor"), Mapping) else {}
            tid = _to_str(root.get("id"))
            reply_ids = self.reply_ids(tid)
            item = {
                "thread_id": tid,
                "root_comment_id": tid,
                "author": _to_str(root.get("author")),
                "author_id": _to_str(root.get("author_id")),
                "root_text": _to_str(root.get("text")),
                "created_seq": _to_int(root.get("created_seq")),
                "paragraph_id": anchor.get("paragraph_id"),
                "start": _to_int(anchor.get("start"), 0),
                "end": _to_int(anchor.get("end"), 0),
                "start_local": _to_int(anchor.get("start_local"), 0),
                "end_local": _to_int(anchor.get("end_local"), 0),
                "quote": _to_str(anchor.get("quote")),
                "anchor_status": _to_str(anchor.get("status"), "no-anchor"),
                "reply_count": len(reply_ids),
                "reply_ids": reply_ids,
            }
            if include_replies:
                item["replies"] = [
                    {"id": rid,
                     "author": _to_str(self.comments[rid].get("author")),
                     "text": _to_str(self.comments[rid].get("text"))}
                    for rid in reply_ids
                ]
            items.append(item)
        return sort_threads_by_position(items)


# ---------------------------------------------------------------------------
# 引擎：文档版本 + 存储 + 布局/联动 + 渲染 + 校验 + 计数
# ---------------------------------------------------------------------------

class RtCommentEngine:
    """富文本批注会话引擎：六项修复机制的可驱动组合体（确定性、纯内存）。"""

    def __init__(self) -> None:
        self.doc: dict[str, Any] = {"version": 1, "paragraphs": []}
        self.store = RtCommentStore()
        self.edit_log: list[dict[str, Any]] = []
        self.scroll_y = 0
        self.active_thread_id: str | None = None
        self.counters = {key: 0 for key in RTC_COUNTER_KEYS}

    # ---- 装载 ----
    def load_canonical(self) -> "RtCommentEngine":
        self.doc = build_canonical_document()
        self.store = RtCommentStore()
        for c in build_canonical_comments(self.doc):
            self.store.add(c)
        self.edit_log = []
        self.scroll_y = 0
        self.active_thread_id = None
        self.counters = {key: 0 for key in RTC_COUNTER_KEYS}
        return self

    def load_blank(self) -> "RtCommentEngine":
        self.doc = {"version": 1, "paragraphs": [{"id": "p1", "text": ""}]}
        self.store = RtCommentStore()
        self.edit_log = []
        self.scroll_y = 0
        self.active_thread_id = None
        self.counters = {key: 0 for key in RTC_COUNTER_KEYS}
        return self

    # ---- 写入：批注 / 回复 / 删除 ----
    def add_annotation(self, *, paragraph_id: str | None = None, quote: str | None = None,
                       local_start: int | None = None, local_end: int | None = None,
                       start: int | None = None, end: int | None = None,
                       thread_id: str | None = None, comment_id: str | None = None,
                       author: str = "匿名用户", author_id: str = "",
                       text: str = "") -> dict[str, Any]:
        paras = self.doc.get("paragraphs", [])
        anchor: dict[str, Any] | None = None
        if start is not None and end is not None:
            anchor = make_char_anchor(paras, start, end, thread_id=thread_id,
                                       base_version=_to_int(self.doc.get("version"), 1))
        elif quote is not None and paragraph_id is not None:
            anchor = anchor_from_quote(paras, paragraph_id, quote,
                                        thread_id=thread_id,
                                        base_version=_to_int(self.doc.get("version"), 1))
        elif paragraph_id is not None and local_start is not None and local_end is not None:
            spans = paragraph_span_table(paras)
            sp = next((x for x in spans if x.get("paragraph_id") == paragraph_id), None)
            if sp is None:
                return {"ok": False, "reason": "paragraph-missing",
                        "paragraph_id": paragraph_id}
            s = _to_int(sp["start"]) + _to_int(local_start)
            e = _to_int(sp["start"]) + _to_int(local_end)
            anchor = make_char_anchor(paras, s, e, thread_id=thread_id,
                                       base_version=_to_int(self.doc.get("version"), 1))
        if anchor is None:
            return {"ok": False, "reason": "selection-required"}
        if anchor.get("status") != "ok":
            return {"ok": False, "reason": "empty-range", "anchor": anchor}
        root = self.store.add_root_annotation(
            thread_id=thread_id, comment_id=comment_id, anchor=anchor,
            author=author, author_id=author_id, text=text)
        self.counters["annotations_added"] += 1
        self.counters["comments_added"] += 1
        return {"ok": True, "comment_id": root["id"], "thread_id": root["id"],
                "anchor": root["anchor"]}

    def add_comment(self, *, comment_id: str | None = None, author: str = "匿名用户",
                    author_id: str = "", text: str = "") -> dict[str, Any]:
        """无锚点的普通评论（回放自定义脚本使用）。"""
        c = self.store.add(make_comment(comment_id or f"rc-plain-{len(self.store.comments) + 1}",
                                         author, text, author_id=author_id,
                                         parent_id=None))
        self.counters["comments_added"] += 1
        return {"ok": True, "comment_id": c["id"], "thread_id": c["id"]}

    def add_reply(self, thread_id: Any, *, comment_id: str | None = None,
                  author: str = "匿名用户", author_id: str = "",
                  text: str = "") -> dict[str, Any]:
        before = canonical_json(self.store.highlights())
        result = self.store.add_reply(thread_id, comment_id=comment_id,
                                      author=author, author_id=author_id, text=text)
        if result.get("ok"):
            self.counters["replies_added"] += 1
            self.counters["comments_added"] += 1
            after = canonical_json(self.store.highlights())
            result["highlight_unchanged"] = before == after
        return result

    def delete_comment(self, cid: Any) -> dict[str, Any]:
        result = self.store.delete(cid)
        if result.get("ok"):
            deleted = result.get("deleted_ids", [])
            self.counters["comments_deleted"] += len(deleted)
            if result.get("scope") == "thread":
                self.counters["threads_deleted"] += 1
                self.counters["replies_cascaded"] += max(0, len(deleted) - 1)
            else:
                self.counters["replies_cascaded"] += max(0, len(deleted) - 1)
            if self.active_thread_id in deleted:
                self.active_thread_id = None
        return result

    # ---- 文档版本编辑 + 锚点漂移校正（修复 3）----
    def apply_edit(self, edit: Mapping[str, Any]) -> dict[str, Any]:
        op = _to_str(_as_mapping(edit).get("op"), "unknown")
        paras = self.doc.setdefault("paragraphs", [])
        spans_before = paragraph_span_table(paras)
        transform: dict[str, Any] | None = None
        public_edit: dict[str, Any] = {"op": op}

        if op == "insert_paragraph":
            before_pid = _to_str(edit.get("before_paragraph"))
            new_pid = _to_str(edit.get("paragraph_id"), f"p-new-{len(paras) + 1}")
            new_text = _to_str(edit.get("text"))
            idx = next((i for i, p in enumerate(paras) if p.get("id") == before_pid),
                       len(paras))
            pos = _to_int(spans_before[idx]["start"]) if idx < len(spans_before) else \
                (spans_before[-1]["end"] if spans_before else 0)
            inserted = new_text + SEPARATOR
            paras.insert(idx, {"id": new_pid, "text": new_text})
            transform = {"kind": "insert", "pos": pos, "length": len(inserted)}
            public_edit.update({"paragraph_id": new_pid, "before_paragraph": before_pid,
                                "text": new_text, "global_pos": pos})
        elif op == "insert_text":
            pid = _to_str(edit.get("paragraph_id"))
            p = next((x for x in paras if x.get("id") == pid), None)
            sp = next((x for x in spans_before if x.get("paragraph_id") == pid), None)
            if p is None or sp is None:
                return {"ok": False, "reason": "paragraph-missing", "op": op}
            local = _clamp(_to_int(edit.get("local")), 0, len(p["text"]))
            ins = _to_str(edit.get("text"))
            pos = _to_int(sp["start"]) + local
            p["text"] = p["text"][:local] + ins + p["text"][local:]
            transform = {"kind": "insert", "pos": pos, "length": len(ins)}
            public_edit.update({"paragraph_id": pid, "local": local, "text": ins,
                                "global_pos": pos})
        elif op == "delete_text":
            pid = _to_str(edit.get("paragraph_id"))
            p = next((x for x in paras if x.get("id") == pid), None)
            sp = next((x for x in spans_before if x.get("paragraph_id") == pid), None)
            if p is None or sp is None:
                return {"ok": False, "reason": "paragraph-missing", "op": op}
            ls = _clamp(_to_int(edit.get("local_start")), 0, len(p["text"]))
            le = _clamp(_to_int(edit.get("local_end")), ls, len(p["text"]))
            ds = _to_int(sp["start"]) + ls
            de = _to_int(sp["start"]) + le
            p["text"] = p["text"][:ls] + p["text"][le:]
            transform = {"kind": "delete", "start": ds, "end": de}
            public_edit.update({"paragraph_id": pid, "local_start": ls, "local_end": le,
                                "global_start": ds, "global_end": de})
        else:
            return {"ok": False, "reason": f"unknown-edit-op:{op}"}

        self.doc["version"] = _to_int(self.doc.get("version"), 1) + 1
        public_edit["version"] = self.doc["version"]
        self.edit_log.append(public_edit)
        self.counters["edits_applied"] += 1

        remapped = self._remap_all_anchors(transform)
        self.counters["anchors_remapped"] += len(remapped)
        self.counters["anchors_recovered_quote"] += sum(
            1 for r in remapped if r.get("recovery") == "quote-search")
        self.counters["anchors_lost"] += sum(
            1 for r in remapped if r.get("status") == "lost")
        return {"ok": True, "version": self.doc["version"], "edit": public_edit,
                "transform": transform, "remapped": remapped}

    def _remap_all_anchors(self, transform: Mapping[str, Any]) -> list[dict[str, Any]]:
        spans = paragraph_span_table(self.doc.get("paragraphs", []))
        plain = SEPARATOR.join(p["text"] for p in normalize_paragraphs(self.doc.get("paragraphs")))
        report: list[dict[str, Any]] = []
        for root in self.store.roots():
            anchor = root.get("anchor")
            if not isinstance(anchor, Mapping):
                continue
            tid = _to_str(root.get("id"))
            s, e = transform_range_through_edit(anchor.get("start"), anchor.get("end"), transform)
            anchor["start"], anchor["end"] = s, e
            anchor["version"] = _to_int(self.doc.get("version"), 1)
            # locate_range 接收半开全局区间 [s, e)，内部自行用 e-1 定位结束字符。
            loc = locate_range(spans, s, e)
            anchor["paragraph_id"] = loc["paragraph_id"]
            anchor["paragraph_index"] = loc["paragraph_index"]
            anchor["start_local"] = loc["start_local"]
            anchor["end_local"] = loc["end_local"]
            quote = _to_str(anchor.get("quote"))
            recovery = "range-transform"
            status = "ok" if e > s else "zero-width"
            if quote and plain[s:e] != quote:
                rec = recover_anchor_quote(self.doc.get("paragraphs", []), anchor)
                if rec.get("recovered"):
                    new_anchor = rec["anchor"]
                    anchor["start"] = new_anchor["start"]
                    anchor["end"] = new_anchor["end"]
                    anchor["paragraph_id"] = new_anchor["paragraph_id"]
                    anchor["paragraph_index"] = new_anchor["paragraph_index"]
                    anchor["start_local"] = new_anchor["start_local"]
                    anchor["end_local"] = new_anchor["end_local"]
                    status = "ok"
                    recovery = "quote-search"
                else:
                    status = "lost"
                    recovery = "none"
            anchor["status"] = status
            anchor["recovery"] = recovery
            report.append({"thread_id": tid, "start": anchor["start"], "end": anchor["end"],
                           "paragraph_id": anchor["paragraph_id"], "status": status,
                           "recovery": recovery})
        return report

    def correct_anchors_to_version(self) -> list[dict[str, Any]]:
        """不依赖具体编辑流的全量引用复核（版本校正入口的可驱动 API）。"""
        report = []
        for root in self.store.roots():
            anchor = root.get("anchor")
            if not isinstance(anchor, Mapping):
                continue
            rec = recover_anchor_quote(self.doc.get("paragraphs", []), anchor)
            if rec.get("recovered"):
                na = rec["anchor"]
                anchor.update({k: na[k] for k in
                               ("start", "end", "paragraph_id", "paragraph_index",
                                "start_local", "end_local", "status")})
                anchor["recovery"] = "quote-search"
            report.append({"thread_id": _to_str(root.get("id")),
                           "recovered": bool(rec.get("recovered")),
                           "status": anchor.get("status")})
        return report

    # ---- 布局 / 侧栏联动（修复 6）----
    def layout(self, **kwargs: Any) -> dict[str, Any]:
        return layout_document(self.doc.get("paragraphs", []), **kwargs)

    def anchor_marks(self) -> list[dict[str, Any]]:
        return [{"thread_id": h["thread_id"], "paragraph_id": h["paragraph_id"],
                 "start_local": h["start_local"], "start": h["start"]}
                for h in self.store.highlights()]

    def sidebar_view(self, scroll_y: Any = None, viewport_h: int = VIEWPORT_HEIGHT_PX,
                     *, active_offset: int = ACTIVE_LINE_OFFSET_PX) -> dict[str, Any]:
        sy = self.scroll_y if scroll_y is None else _to_int(scroll_y, 0)
        layout = self.layout()
        spy = scroll_spy(layout, self.anchor_marks(), sy, viewport_h,
                         active_offset=active_offset)
        active = self.active_thread_id or spy["active_thread_id"]
        items = self.store.sidebar_items()
        spy_by_id = {m["thread_id"]: m for m in spy["marks"]}
        for item in items:
            mark = spy_by_id.get(item["thread_id"])
            item["active"] = item["thread_id"] == active
            item["visible"] = bool(mark and mark["visible"])
            item["anchor_y"] = mark["y"] if mark else None
        return {"scroll_y": sy, "viewport_h": viewport_h,
                "doc_height": layout["doc_height"],
                "spy_active_thread_id": spy["active_thread_id"],
                "active_thread_id": active,
                "reading_line": spy["reading_line"],
                "items": items}

    def sync_scroll(self, scroll_y: Any, viewport_h: int = VIEWPORT_HEIGHT_PX,
                    *, active_offset: int = ACTIVE_LINE_OFFSET_PX) -> dict[str, Any]:
        self.counters["sidebar_syncs"] += 1
        self.scroll_y = max(_to_int(scroll_y, 0), 0)
        view = self.sidebar_view(self.scroll_y, viewport_h, active_offset=active_offset)
        self.active_thread_id = view["spy_active_thread_id"]
        view["active_thread_id"] = self.active_thread_id
        return view

    def click_thread(self, thread_id: Any, *, viewport_h: int = VIEWPORT_HEIGHT_PX,
                     desired_top: int = ACTIVE_LINE_OFFSET_PX) -> dict[str, Any]:
        self.counters["sidebar_clicks"] += 1
        tid = _to_str(thread_id)
        item = next((i for i in self.store.sidebar_items() if i["thread_id"] == tid), None)
        if item is None:
            return {"ok": False, "reason": "thread-missing", "thread_id": tid}
        layout = self.layout()
        y = anchor_pixel_y(layout, item["paragraph_id"], item["start_local"])
        raw_target = (y if y is not None else 0) - _to_int(desired_top, ACTIVE_LINE_OFFSET_PX)
        move = clamp_scroll_target(raw_target, self.scroll_y,
                                   layout["doc_height"], viewport_h)
        self.scroll_y = move["scroll_y_target"]
        self.active_thread_id = tid  # 点击意图优先：卡片立即选中
        view = self.sidebar_view(self.scroll_y, viewport_h)
        return {"ok": True, "thread_id": tid, "anchor_y": y,
                "desired_viewport_top": _to_int(desired_top),
                **move,
                "viewport_top_after": (y - move["scroll_y_target"]) if y is not None else None,
                "active_thread_id": self.active_thread_id,
                "spy_active_thread_id": view["spy_active_thread_id"]}

    # ---- 渲染 / 校验 ----
    def render_html(self) -> str:
        return render_rtcomment_html(self.doc, self.store)

    def validate(self) -> dict[str, Any]:
        return validate_rtcomment_store(self.doc, self.store)


# ---------------------------------------------------------------------------
# HTML 渲染（字符区间 mark + 位置有序侧栏卡片）
# ---------------------------------------------------------------------------

def render_paragraph_with_marks(text: str, marks: list[Mapping[str, Any]]) -> str:
    """把段落文本与字符区间高亮渲染为转义 HTML；区间不重叠时每段一个 mark。"""
    valid = []
    for m in marks:
        ls = _to_int(m.get("start_local"), 0)
        le = _to_int(m.get("end_local"), ls)
        if le <= ls:
            continue
        ls = _clamp(ls, 0, len(text))
        le = _clamp(le, ls, len(text))
        if le > ls:
            valid.append({"thread_id": _to_str(m.get("thread_id")),
                          "start": ls, "end": le,
                          "color": _to_str(m.get("color"), HIGHLIGHT_COLORS[0])})
    valid.sort(key=lambda m: (m["start"], m["end"], m["thread_id"]))
    cuts = {0, len(text)}
    for m in valid:
        cuts.add(m["start"])
        cuts.add(m["end"])
    out: list[str] = []
    cut_list = sorted(cuts)
    for a, b in zip(cut_list, cut_list[1:]):
        seg = text[a:b]
        covering = [m for m in valid if m["start"] <= a and b <= m["end"]]
        if not covering:
            out.append(_esc(seg))
            continue
        opens = "".join(
            f'<mark class="rtc-highlight rtc-thread" id="rtc-mark-{_esc(m["thread_id"])}" '
            f'data-thread-id="{_esc(m["thread_id"])}" data-start="{m["start"]}" '
            f'data-end="{m["end"]}" style="background:{_esc(m["color"])}">'
            for m in covering)
        closes = "".join("</mark>" for _ in covering)
        out.append(opens + _esc(seg) + closes)
    return "".join(out)


def render_rtcomment_html(document: Any, store: RtCommentStore | None = None) -> str:
    """渲染文档正文（带线程高亮）+ 按位置排序的侧栏卡片（含回复）。"""
    doc = _as_mapping(document)
    paragraphs = normalize_paragraphs(doc.get("paragraphs", document if isinstance(document, list) else []))
    version = _to_int(doc.get("version"), 1)
    marks_by_pid: dict[str, list[dict[str, Any]]] = {}
    cards: list[dict[str, Any]] = []
    if isinstance(store, RtCommentStore):
        for h in store.highlights():
            marks_by_pid.setdefault(_to_str(h["paragraph_id"]), []).append(h)
        cards = store.sidebar_items()

    style = (
        ".rtc-wrap{display:flex;gap:24px;max-width:1080px;margin:0 auto;font-family:'Noto Sans CJK SC',sans-serif;}"
        "#rtc-document{flex:1;min-width:0;max-width:640px;line-height:24px;font-size:16px;}"
        ".rtc-paragraph{margin:0 0 12px;padding:8px;border-radius:6px;}"
        ".rtc-highlight{border-radius:3px;padding:0 1px;cursor:pointer;}"
        "#rtc-sidebar{width:320px;flex:none;display:flex;flex-direction:column;gap:10px;}"
        ".rtc-card{border:1px solid #d0d7de;border-radius:8px;padding:10px 12px;background:#fff;}"
        ".rtc-card.active{border-color:#2f6feb;box-shadow:0 0 0 2px rgba(47,111,235,.18);}"
        ".rtc-card-head{display:flex;justify-content:space-between;font-size:12px;color:#57606a;}"
        ".rtc-quote{margin:6px 0;padding:4px 8px;border-left:3px solid #f0b400;background:#fff8e1;"
        "color:#57606a;font-size:13px;}"
        ".rtc-root-text{margin:4px 0;font-size:14px;}"
        ".rtc-replies{margin:6px 0 0;padding-left:16px;font-size:13px;color:#333;}"
        ".rtc-replies li{margin:3px 0;}"
    )
    parts: list[str] = [
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">",
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
        "<title>富文本评论与批注锚点</title>",
        f"<style>{style}</style></head><body><div class=\"rtc-wrap\">",
        f'<main id="rtc-document" data-schema="{SCHEMA}" data-version="{version}">',
    ]
    for p in paragraphs:
        pid = p["id"]
        marks = marks_by_pid.get(pid, [])
        parts.append(
            f'<section class="rtc-paragraph" id="doc-{_esc(pid)}" '
            f'data-paragraph-id="{_esc(pid)}" data-text-len="{len(p["text"])}">')
        parts.append(render_paragraph_with_marks(p["text"], marks))
        parts.append("</section>")
    parts.append("</main>")
    parts.append('<aside id="rtc-sidebar" class="rtc-sidebar" aria-label="评论侧栏">')
    for card in cards:
        tid = _to_str(card.get("thread_id"))
        active_cls = " rtc-card-active" if card.get("active") else ""
        parts.append(
            f'<article class="rtc-card{active_cls}" id="rtc-card-{_esc(tid)}" '
            f'data-thread-id="{_esc(tid)}" data-paragraph-id="{_esc(card.get("paragraph_id"))}" '
            f'data-position="{_to_int(card.get("start"))}" '
            f'data-reply-count="{_to_int(card.get("reply_count"))}">')
        parts.append(
            '<div class="rtc-card-head">'
            f'<span class="rtc-author">{_esc(card.get("author"))}</span>'
            f'<span class="rtc-pos">{_esc(card.get("paragraph_id"))}:'
            f'{_to_int(card.get("start"))}-{_to_int(card.get("end"))}</span></div>')
        if card.get("quote"):
            parts.append(f'<blockquote class="rtc-quote">「{_esc(card.get("quote"))}」</blockquote>')
        parts.append(f'<p class="rtc-root-text">{_esc(card.get("root_text"))}</p>')
        replies = card.get("replies") or []
        if replies:
            parts.append('<ul class="rtc-replies">')
            for r in replies:
                parts.append(
                    f'<li id="rtc-reply-{_esc(r.get("id"))}" data-reply-id="{_esc(r.get("id"))}">'
                    f'<strong>{_esc(r.get("author"))}：</strong>{_esc(r.get("text"))}</li>')
            parts.append("</ul>")
        parts.append("</article>")
    parts.append("</aside></div></body></html>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# 校验（修复流水线的 validate 入口 + 坏探针）
# ---------------------------------------------------------------------------

def validate_rtcomment_data(payload: Any) -> dict[str, Any]:
    """校验 ``{"document": {...}|paragraphs, "comments": [...]}`` 形态数据。

    对任意垃圾输入返回 ``valid=False`` + 错误列表，绝不抛出。
    """
    errors: list[str] = []
    checks: list[dict[str, Any]] = []
    data = _as_mapping(payload)
    doc = data.get("document")
    if isinstance(doc, Mapping):
        paragraphs = doc.get("paragraphs")
        doc_version = _to_int(doc.get("version"), 1)
    elif isinstance(doc, list):
        paragraphs = doc
        doc_version = 1
    else:
        paragraphs = data.get("paragraphs")
        doc_version = _to_int(data.get("version"), 1)

    if not isinstance(paragraphs, list):
        errors.append("document.paragraphs-not-list")
        paragraphs = []
    paras = normalize_paragraphs(paragraphs)
    spans = paragraph_span_table(paras)
    plain_len = len(SEPARATOR.join(p["text"] for p in paras))
    checks.append({"name": "paragraphs-is-list", "ok": isinstance(paragraphs, list),
                   "detail": f"paragraphs={len(paras)}"})

    raw_comments = data.get("comments", [])
    if isinstance(raw_comments, Mapping):
        comment_list = list(raw_comments.values())
    elif isinstance(raw_comments, list):
        comment_list = raw_comments
    else:
        comment_list = []
        errors.append("comments-not-list")

    seen_ids: set[str] = set()
    root_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for i, raw in enumerate(comment_list):
        c = _as_mapping(raw)
        cid = _to_str(c.get("id"))
        if not cid:
            errors.append(f"comment-missing-id@index{i}")
            checks.append({"name": f"comment-{i}-has-id", "ok": False, "detail": "missing id"})
            continue
        if cid in seen_ids:
            errors.append(f"duplicate-comment-id:{cid}")
        seen_ids.add(cid)
        normalized.append(c)
        if c.get("parent_id") is None:
            root_ids.add(cid)

    for c in normalized:
        cid = _to_str(c.get("id"))
        parent = c.get("parent_id")
        if parent is not None and _to_str(parent) not in seen_ids:
            errors.append(f"parent-id-missing:{cid}->{_to_str(parent)}")
        root_id = c.get("root_id") or c.get("thread_id")
        if root_id is not None and _to_str(root_id) not in seen_ids and parent is None:
            # 根评论的 root_id 通常等于自身；若指向不存在的线程则报错。
            if _to_str(root_id) != cid:
                errors.append(f"thread-root-missing:{cid}->{_to_str(root_id)}")
        anchor = c.get("anchor")
        if isinstance(anchor, Mapping):
            s, e = _to_int(anchor.get("start"), -1), _to_int(anchor.get("end"), -1)
            if s < 0 or e < 0 or e < s:
                errors.append(f"anchor-range-invalid:{cid}[{s},{e})")
            elif e > plain_len:
                errors.append(f"anchor-range-out-of-bounds:{cid}[{s},{e})>/{plain_len}")
            else:
                quote = _to_str(anchor.get("quote"))
                if quote and quote != SEPARATOR.join(p["text"] for p in paras)[s:e]:
                    errors.append(f"anchor-quote-mismatch:{cid}")
        elif c.get("anchor") is not None:
            errors.append(f"anchor-malformed:{cid}")

    valid = not errors
    checks.append({"name": "no-duplicate-ids",
                  "ok": not any(e.startswith("duplicate") for e in errors),
                  "detail": f"ids={len(seen_ids)}"})
    checks.append({"name": "parents-resolve",
                  "ok": not any(e.startswith("parent-id-missing") for e in errors),
                  "detail": ""})
    checks.append({"name": "anchors-in-bounds",
                  "ok": not any(("anchor-range" in e) for e in errors),
                  "detail": f"plain_len={plain_len}"})
    return {"valid": valid, "ok": valid, "errors": errors, "checks": checks,
            "comment_count": len(normalized), "paragraph_count": len(paras),
            "document_version": doc_version}


def validate_rtcomment_store(document: Mapping[str, Any], store: RtCommentStore) -> dict[str, Any]:
    return validate_rtcomment_data(
        {"document": document, "comments": list(store.comments.values())})


# ---------------------------------------------------------------------------
# 旧（有缺陷）实现对照：只用于场景报告中的 legacy/naive 证据
# ---------------------------------------------------------------------------

class LegacyCharRangeMapper:
    """旧定位：块下标被包装节点带偏一位，且把选区吸附到上一段末尾零宽。"""

    def map_selection(self, paragraphs: Any, paragraph_id: Any,
                       local_start: Any = 0, local_end: Any = 0) -> dict[str, Any]:
        paras = normalize_paragraphs(paragraphs)
        pid = _to_str(paragraph_id)
        idx = next((i for i, p in enumerate(paras) if p["id"] == pid), -1)
        spans = paragraph_span_table(paras)
        if idx > 0:
            target = paras[idx - 1]
            sp = spans[idx - 1] if idx - 1 < len(spans) else {}
            pos = _to_int(sp.get("end"), len(target["text"]))
            return {"paragraph_id": target["id"], "paragraph_index": idx - 1,
                    "start": pos, "end": pos, "start_local": len(target["text"]),
                    "end_local": len(target["text"]), "range_length": 0,
                    "snapped_to": "previous-paragraph-end",
                    "bug": "block-index-off-by-one + snap-to-block-end"}
        target = paras[0] if paras else {"id": "p0", "text": ""}
        return {"paragraph_id": target["id"], "paragraph_index": 0,
                "start": len(target["text"]), "end": len(target["text"]),
                "start_local": len(target["text"]), "end_local": len(target["text"]),
                "range_length": 0, "snapped_to": "paragraph-end",
                "bug": "no-previous-block-fallback-to-current-end"}


class LegacyHighlightStore:
    """旧高亮层：回复触发整层重建，新回复无锚点 -> 根高亮被清空。"""

    def __init__(self) -> None:
        self.highlights: dict[str, dict[str, Any]] = {}

    def add_root(self, thread_id: Any, rng: Mapping[str, Any]) -> None:
        self.highlights[_to_str(thread_id)] = dict(rng)

    def add_reply(self, thread_id: Any, reply: Any = None) -> dict[str, Any]:
        self.highlights.clear()  # BUG：重建时只渲染“当前选区/新回复”，根高亮丢失
        return {"cleared": True, "remaining": list(self.highlights)}


class LegacyVersionAnchor:
    """旧版本锚点：只存段落序号，文档插入段落后按序号解析到错误段落。"""

    def __init__(self, paragraph_index: Any) -> None:
        self.paragraph_index = _to_int(paragraph_index)

    def resolve(self, paragraphs: Any) -> dict[str, Any]:
        paras = normalize_paragraphs(paragraphs)
        idx = self.paragraph_index
        if 0 <= idx < len(paras):
            p = paras[idx]
            return {"paragraph_id": p["id"], "paragraph_index": idx, "text": p["text"],
                    "resolved": True}
        return {"paragraph_id": None, "paragraph_index": idx, "text": "",
                "resolved": False}


class LegacyDeleteBoard:
    """旧删除：只删被点的那条记录与对应卡片，回复卡片作为独立侧栏条目残留。"""

    def __init__(self) -> None:
        self.comments: dict[str, dict[str, Any]] = {}
        self.sidebar_cards: dict[str, dict[str, Any]] = {}

    def add(self, comment: Mapping[str, Any], card: Mapping[str, Any] | None = None) -> None:
        cid = _to_str(comment.get("id"))
        self.comments[cid] = dict(comment)
        self.sidebar_cards[cid] = dict(card or {"id": cid, "text": comment.get("text", "")})

    def delete(self, cid: Any) -> dict[str, Any]:
        cid_text = _to_str(cid)
        removed_comment = self.comments.pop(cid_text, None) is not None
        removed_card = self.sidebar_cards.pop(cid_text, None) is not None
        return {"deleted_ids": [cid_text] if removed_comment else [],
                "card_removed": removed_card,
                "remaining_sidebar_ids": sorted(self.sidebar_cards.keys())}


class LegacySidebarIndex:
    """旧侧栏索引：以 paragraph_id 为键，同段第二条覆盖第一条。"""

    def __init__(self) -> None:
        self.cards: dict[str, dict[str, Any]] = {}

    def upsert(self, card: Mapping[str, Any]) -> None:
        self.cards[_to_str(card.get("paragraph_id"))] = dict(card)

    def items(self) -> list[dict[str, Any]]:
        return list(self.cards.values())


class LegacySidebarFollow:
    """旧联动：点击卡片不计算滚动目标，激活态永远停在第一张。"""

    def __init__(self) -> None:
        self.active_thread_id: str | None = None
        self.scroll_target: int | None = None

    def click(self, thread_id: Any, items: Any) -> dict[str, Any]:
        rows = _as_list(items)
        self.active_thread_id = _to_str(rows[0].get("thread_id")) if rows else None
        self.scroll_target = None
        return {"linked": False, "active_thread_id": self.active_thread_id,
                "scroll_target": None, "clicked_thread_id": _to_str(thread_id)}


# ---------------------------------------------------------------------------
# 六个修复场景：每个都在全新 canonical 引擎上跑确定性实验，产出强对照证据
# ---------------------------------------------------------------------------

def _report(requirement_id: str, cfg: Mapping[str, Any] | None,
            fixed: Mapping[str, Any], legacy: Mapping[str, Any],
            checks: list[dict[str, Any]], *, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    req = next((r for r in REQUIREMENTS if r["id"] == requirement_id), REQUIREMENTS[0])
    verified = _all_checks_ok(checks)
    report: dict[str, Any] = {
        "ok": True,
        "requirement_id": requirement_id,
        "title": req["title"],
        "fix_policy": req["fix"],
        "fix_verified": verified,
        "all_requirements_met": verified,
        "fixed": _deep_copy(dict(fixed)),
        # 同时提供 legacy / naive 两个对照键，兼容不同自检脚本的命名习惯。
        "legacy": _deep_copy(dict(legacy)),
        "naive": _deep_copy(dict(legacy)),
        "checks": checks,
        "seed": _to_int((cfg or {}).get("seed", 1), 1),
    }
    if extra:
        report.update(_deep_copy(dict(extra)))
    return report


def _canonical_order_ids(eng: RtCommentEngine) -> list[str]:
    return [i["thread_id"] for i in eng.store.sidebar_items()]


def scenario_char_range(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """修复 1：选中 p2 中的一句话 -> 精确字符区间 [52,68)，而非上一段末尾。"""
    paras = CANONICAL_PARAGRAPHS
    pid = "p2"
    quote = CANONICAL_QUOTES["th-char"][1]
    p2 = next(p for p in paras if p["id"] == pid)
    local_start = p2["text"].index(quote)          # 8
    local_end = local_start + len(quote)          # 24
    spans = paragraph_span_table(paras)
    p2_span = next(s for s in spans if s["paragraph_id"] == pid)
    global_start = _to_int(p2_span["start"]) + local_start   # 44 + 8 = 52
    global_end = global_start + len(quote)                    # 68

    anchor = anchor_from_quote(paras, pid, quote, thread_id="th-cr-demo")
    resolved = plain_text(paras)[_to_int(anchor["start"]):_to_int(anchor["end"])]

    eng = RtCommentEngine().load_canonical()
    added = eng.add_annotation(paragraph_id=pid, local_start=local_start,
                                local_end=local_end, thread_id="th-cr-select",
                                author="演示用户", author_id="u-demo",
                                text="选中一句话加评论，锚点必须落在这句话上。")
    eng_anchor = added.get("anchor") or {}

    legacy = LegacyCharRangeMapper().map_selection(paras, pid, local_start, local_end)
    p1_text = next(p["text"] for p in paras if p["id"] == "p1")

    checks = _checks([
        ("选区在 p2 的局部区间为 [8,24)", local_start == 8 and local_end == 24,
         f"local=[{local_start},{local_end})"),
        ("全局字符区间精确为 [52,68)", global_start == 52 and global_end == 68
         and anchor["start"] == 52 and anchor["end"] == 68,
         f"global=[{anchor['start']},{anchor['end']})"),
        ("锚点段落是被选中的 p2", anchor["paragraph_id"] == "p2"
         and anchor["start_local"] == 8 and anchor["end_local"] == 24,
         str({k: anchor[k] for k in ('paragraph_id', 'start_local', 'end_local')})),
        ("区间原文与选中句逐字一致", resolved == quote and anchor["quote_matches"] is True,
         f"resolved={resolved!r}"),
        ("区间长度等于句长 16", anchor["end"] - anchor["start"] == 16,
         f"len={anchor['end'] - anchor['start']}"),
        ("引擎端到端 add_annotation 得到同一区间",
         added.get("ok") is True and eng_anchor.get("start") == 52
         and eng_anchor.get("end") == 68, str(added.get("reason", ""))),
        ("旧实现把锚点放到上一段 p1 末尾",
         legacy["paragraph_id"] == "p1" and legacy["start"] == 43 and legacy["end"] == 43
         and legacy["range_length"] == 0, str(legacy)),
        ("旧锚点是零宽位置且吸附段尾", legacy["snapped_to"] == "previous-paragraph-end",
         legacy["snapped_to"]),
        ("旧锚点解析文本是 p1 而非选中句", p1_text != quote and legacy["paragraph_id"] != pid,
         f"legacy_target=p1 text_len={len(p1_text)}"),
        ("新锚点覆盖真实字符、旧锚点零宽",
         anchor["end"] - anchor["start"] == 16 and legacy["range_length"] == 0,
         "fixed=16chars vs legacy=0"),
    ])
    fixed = {
        "policy": "anchor = global char interval [start,end) + paragraph/local mapping + quote",
        "selection": {"paragraph_id": pid, "local_start": local_start,
                      "local_end": local_end, "text": quote},
        "span_table": [{"paragraph_id": s["paragraph_id"], "index": s["index"],
                        "start": s["start"], "end": s["end"]} for s in spans],
        "anchor": anchor,
        "resolved_text": resolved,
        "range_length": anchor["end"] - anchor["start"],
        "engine_add": {"ok": added.get("ok"), "thread_id": added.get("thread_id"),
                        "anchor_start": eng_anchor.get("start"),
                        "anchor_end": eng_anchor.get("end")},
    }
    legacy_view = {
        "policy": "block index from querySelectorAll off-by-one + snap selection to block end",
        "mapper": legacy,
        "target_paragraph_text": p1_text,
        "misplaced": True,
        "symptom": "选中 p2 的一句话，评论锚点却定位到上一段 p1 的末尾（零宽）。",
    }
    return _report("char-range", cfg, fixed, legacy_view, checks)


def scenario_thread_highlight(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """修复 2：别人回复后，原线程的高亮区间按线程保留、不消失。"""
    eng = RtCommentEngine().load_canonical()
    before = eng.store.highlights()
    hl_before = next(h for h in before if h["thread_id"] == "th-hl")
    highlights_json_before = canonical_json(before)

    r1 = eng.add_reply("th-hl", comment_id="rc-th-s1", author="陈默",
                       author_id="u-chen", text="场景内新增回复一：高亮仍在。")
    r2 = eng.add_reply("th-hl", comment_id="rc-th-s2", author="苏晴",
                       author_id="u-su", text="场景内新增回复二：线程完整。")

    after = eng.store.highlights()
    hl_after = next(h for h in after if h["thread_id"] == "th-hl")
    highlights_json_after = canonical_json(after)
    reply_ids = eng.store.reply_ids("th-hl")
    html = eng.render_html()

    legacy = LegacyHighlightStore()
    legacy.add_root("th-hl", {"start": 164, "end": 179})
    legacy_before = len(legacy.highlights)
    legacy.add_reply("th-hl", {"id": "rc-x", "text": "回复"})
    legacy_after = len(legacy.highlights)

    checks = _checks([
        ("两条回复均写入 th-hl", r1.get("ok") and r2.get("ok"),
         f"{r1.get('comment_id')},{r2.get('comment_id')}"),
        ("回复后线程回复列表为 4 条且有序",
         reply_ids == ["rc-hl-r1", "rc-hl-r2", "rc-th-s1", "rc-th-s2"], str(reply_ids)),
        ("th-hl 高亮区间回复前后完全一致 [164,179)",
         hl_before["start"] == hl_after["start"] == 164
         and hl_before["end"] == hl_after["end"] == 179,
         f"before=[{hl_before['start']},{hl_before['end']}] after=[{hl_after['start']},{hl_after['end']}]"),
        ("整层高亮集合在回复后逐字节不变",
         highlights_json_before == highlights_json_after
         and r1.get("highlight_unchanged") is True, "highlights derived from roots only"),
        ("高亮仍按 thread_id 键控存在", hl_after["thread_id"] == "th-hl"
         and hl_after["status"] == "ok", str(hl_after)),
        ("渲染 HTML 仍包含 th-hl 的 mark", 'id="rtc-mark-th-hl"' in html
         and 'data-thread-id="th-hl"' in html, "mark token"),
        ("新增回复渲染在该线程卡片内", 'id="rtc-reply-rc-th-s1"' in html
         and "场景内新增回复一：高亮仍在。" in html, "reply rendered"),
        ("旧实现回复后高亮数从 1 变 0", legacy_before == 1 and legacy_after == 0,
         f"legacy {legacy_before}->{legacy_after}"),
        ("旧实现根高亮被清空（原高亮范围消失）", legacy_after == 0, "LegacyHighlightStore.clear"),
    ])
    fixed = {
        "policy": "highlight is a derived view keyed by thread_id; replies never mutate it",
        "thread_id": "th-hl",
        "highlight_before": {k: hl_before[k] for k in
                             ("start", "end", "paragraph_id", "quote", "color")},
        "highlight_after": {k: hl_after[k] for k in
                            ("start", "end", "paragraph_id", "quote", "color")},
        "range_identical": [hl_before["start"], hl_before["end"]] == [hl_after["start"], hl_after["end"]],
        "highlights_set_identical": highlights_json_before == highlights_json_after,
        "reply_ids_after": reply_ids,
        "reply_count": len(reply_ids),
        "mark_present_in_html": 'id="rtc-mark-th-hl"' in html,
        "new_reply_rendered": 'id="rtc-reply-rc-th-s1"' in html,
    }
    legacy_view = {
        "policy": "reply triggers full highlight-layer rebuild from the new selection",
        "highlight_count_before_reply": legacy_before,
        "highlight_count_after_reply": legacy_after,
        "root_highlight_gone": legacy_after == 0,
        "symptom": "别人回复评论后，原评论的高亮范围消失。",
    }
    return _report("thread-highlight", cfg, fixed, legacy_view, checks)


def scenario_version_correct(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """修复 3：文档三次编辑（含插入新段落）后，th-ver 锚点按版本校正到 [152,164)。"""
    eng = RtCommentEngine().load_canonical()
    anchor0 = eng.store.get("th-ver")["anchor"]
    before = {"version": 1, "start": 129, "end": 141,
              "paragraph_id": "p4", "paragraph_index": 3}

    edits = [
        {"op": "insert_paragraph", "before_paragraph": "p4",
         "paragraph_id": "p-ver-ins", "text": "版本校正插入的段落说明"},
        {"op": "insert_text", "paragraph_id": "p2", "local": 8, "text": "（跨段补充）"},
        {"op": "insert_text", "paragraph_id": "p4", "local": 13, "text": "（修订版）"},
    ]
    per_edit: list[dict[str, Any]] = []
    for ed in edits:
        res = eng.apply_edit(ed)
        cur = next(r for r in res["remapped"] if r["thread_id"] == "th-ver")
        per_edit.append({"version": res["version"], "op": ed["op"],
                         "th_ver_range": [cur["start"], cur["end"]],
                         "status": cur["status"], "recovery": cur["recovery"]})

    anchor = eng.store.get("th-ver")["anchor"]
    final_plain = plain_text(eng.doc["paragraphs"])
    quote = CANONICAL_QUOTES["th-ver"][1]
    quote_at_range = final_plain[_to_int(anchor["start"]):_to_int(anchor["end"])]

    legacy = LegacyVersionAnchor(3).resolve(eng.doc["paragraphs"])

    # 安全网探针：把一条未随编辑重映射的陈旧锚点交给引用搜索恢复。
    stale = {"quote": CANONICAL_QUOTES["th-hl"][1], "start": 164, "end": 179}
    recovery = recover_anchor_quote(eng.doc["paragraphs"], stale)

    checks = _checks([
        ("三次编辑全部应用，文档版本 1->4", eng.doc["version"] == 4
         and len(eng.edit_log) == 3, f"version={eng.doc['version']}"),
        ("插入新段落后文档共 9 段", len(eng.doc["paragraphs"]) == 9,
         f"paragraphs={len(eng.doc['paragraphs'])}"),
        ("th-ver 锚点校正到 [152,164)", anchor["start"] == 152 and anchor["end"] == 164,
         f"after=[{anchor['start']},{anchor['end']}]"),
        ("总漂移位移 +23", anchor["start"] - before["start"] == 23
         and anchor["end"] - before["end"] == 23,
         f"shift={anchor['start'] - before['start']}"),
        ("校正后仍指向 p4 且段落序号更新为 4",
         anchor["paragraph_id"] == "p4" and anchor["paragraph_index"] == 4,
         str({k: anchor[k] for k in ('paragraph_id', 'paragraph_index')})),
        ("校正区间文本与原引用逐字一致", quote_at_range == quote,
         f"text={quote_at_range!r}"),
        ("变换恢复方式为 range-transform 且状态 ok",
         anchor["recovery"] == "range-transform" and anchor["status"] == "ok",
         f"{anchor['recovery']}/{anchor['status']}"),
        ("逐版变换轨迹为 [129,141]->[141,153]->[147,159]->[152,164]",
         [p["th_ver_range"] for p in per_edit] == [[141, 153], [147, 159], [152, 164]],
         str([p["th_ver_range"] for p in per_edit])),
        ("旧实现按序号 3 解析到新插入的无关段落 p-ver-ins",
         legacy["resolved"] is True and legacy["paragraph_id"] == "p-ver-ins"
         and legacy["text"] == "版本校正插入的段落说明", str(legacy)),
        ("引用搜索安全网把陈旧 th-hl 锚点恢复到当前位置",
         recovery.get("recovered") is True and recovery["found_start"] == 187
         and recovery["found_end"] == 202, str({k: recovery.get(k) for k in
         ('recovered', 'found_start', 'found_end')})),
    ])
    fixed = {
        "policy": "anchor keeps base version; every edit bumps version and transforms "
                  "[start,end) through insert/delete; quote verified/recovered",
        "anchor_id": "th-ver",
        "before": before,
        "current_version": eng.doc["version"],
        "edits_applied": len(edits),
        "edit_trace": per_edit,
        "after": {"start": anchor["start"], "end": anchor["end"],
                  "paragraph_id": anchor["paragraph_id"],
                  "paragraph_index": anchor["paragraph_index"],
                  "start_local": anchor["start_local"], "end_local": anchor["end_local"],
                  "status": anchor["status"], "recovery": anchor["recovery"]},
        "total_shift": anchor["start"] - before["start"],
        "quote_still_matches": quote_at_range == quote,
        "recovery_probe": {"recovered": recovery.get("recovered"),
                            "found_start": recovery.get("found_start"),
                            "found_end": recovery.get("found_end")},
    }
    legacy_view = {
        "policy": "anchor stores only paragraph index; resolution is a direct index lookup",
        "stored_paragraph_index": 3,
        "resolved_after_edits": legacy,
        "drifted_to_unrelated_paragraph": legacy["paragraph_id"] == "p-ver-ins",
        "symptom": "文档插入段落后，评论锚点漂移到无关段落。",
    }
    return _report("version-correct", cfg, fixed, legacy_view, checks)


def scenario_delete_cascade(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """修复 4：删除 th-del 根线程 -> 根 + 3 条回复级联清空，侧栏/高亮同步。"""
    eng = RtCommentEngine().load_canonical()
    before_reply_ids = eng.store.reply_ids("th-del")
    before_card = next(i for i in eng.store.sidebar_items() if i["thread_id"] == "th-del")

    res = eng.delete_comment("th-del")
    after_root_ids = eng.store.root_ids()
    after_sidebar_ids = [i["thread_id"] for i in eng.store.sidebar_items()]
    after_highlight_ids = [h["thread_id"] for h in eng.store.highlights()]
    html = eng.render_html()
    gone_ids = ["th-del", "rc-del-r1", "rc-del-r2", "rc-del-r3"]
    presence = {cid: eng.store.get(cid) is not None for cid in gone_ids}

    # 单条回复删除：只删该条，根与其余回复保留。
    eng2 = RtCommentEngine().load_canonical()
    reply_res = eng2.delete_comment("rc-del-r2")
    reply_thread_ids = eng2.store.reply_ids("th-del")
    root_still = eng2.store.get("th-del") is not None
    card2 = next(i for i in eng2.store.sidebar_items() if i["thread_id"] == "th-del")

    missing = eng.delete_comment("ghost-thread")

    # 旧实现对照：扁平侧栏中每条评论各有卡片，删根只移除根卡片。
    board = LegacyDeleteBoard()
    for c in build_canonical_comments(eng.doc):
        board.add(c, {"id": c["id"], "thread_id": c.get("thread_id")})
    leg = board.delete("th-del")
    orphan_reply_ids = [cid for cid in leg["remaining_sidebar_ids"]
                        if cid.startswith("rc-del-")]

    checks = _checks([
        ("删除根线程返回级联删除 4 个 id",
         res.get("ok") and res.get("cascade") is True
         and res["deleted_ids"] == ["th-del", "rc-del-r1", "rc-del-r2", "rc-del-r3"],
         str(res.get("deleted_ids"))),
        ("根与 3 条回复在存储中全部不存在", all(not v for v in presence.values()),
         str(presence)),
        ("根线程列表移除 th-del（剩 6 个）",
         after_root_ids == ["th-char", "th-multi-a", "th-multi-b", "th-ver",
                            "th-hl", "th-follow"], str(after_root_ids)),
        ("侧栏同步移除 th-del", "th-del" not in after_sidebar_ids
         and len(after_sidebar_ids) == 6, str(after_sidebar_ids)),
        ("高亮同步移除 th-del", "th-del" not in after_highlight_ids
         and len(after_highlight_ids) == 6, str(after_highlight_ids)),
        ("渲染 HTML 无 th-del 卡片与回复",
         "id=\"rtc-card-th-del\"" not in html
         and "id=\"rtc-reply-rc-del-r1\"" not in html
         and "级联清理后计数应当归零。" not in html, "html evidence"),
        ("级联计数：删 4 评论 / 1 线程 / 3 回复",
         eng.counters["comments_deleted"] == 4
         and eng.counters["threads_deleted"] == 1
         and eng.counters["replies_cascaded"] == 3, str(eng.counters)),
        ("删除单条回复 rc-del-r2 只删自身",
         reply_res.get("deleted_ids") == ["rc-del-r2"] and reply_res.get("cascade") is False,
         str(reply_res.get("deleted_ids"))),
        ("删回复后根线程仍在且剩 2 条回复",
         root_still and reply_thread_ids == ["rc-del-r1", "rc-del-r3"]
         and card2["reply_count"] == 2, str(reply_thread_ids)),
        ("删除不存在的 id 返回 ok=False 且不抛异常",
         missing.get("ok") is False and missing.get("reason") == "comment-missing",
         str(missing.get("reason"))),
        ("旧实现删根后 3 条回复卡片残留侧栏",
         leg["deleted_ids"] == ["th-del"] and orphan_reply_ids ==
         ["rc-del-r1", "rc-del-r2", "rc-del-r3"], str(orphan_reply_ids)),
    ])
    fixed = {
        "policy": "delete root -> cascade over thread subtree; store/sidebar/highlight "
                  "are one derived source and stay in sync",
        "before_reply_ids": before_reply_ids,
        "before_card_reply_count": before_card["reply_count"],
        "delete_result": {"deleted_ids": res.get("deleted_ids"), "cascade": res.get("cascade"),
                          "scope": res.get("scope")},
        "presence_after": presence,
        "root_ids_after": after_root_ids,
        "sidebar_ids_after": after_sidebar_ids,
        "highlight_ids_after": after_highlight_ids,
        "html_removed_tokens": ["rtc-card-th-del", "rtc-reply-rc-del-r1",
                                 "级联清理后计数应当归零。"],
        "reply_only_delete": {"deleted_ids": reply_res.get("deleted_ids"),
                               "thread_reply_ids": reply_thread_ids,
                               "root_present": root_still,
                               "card_reply_count": card2["reply_count"]},
        "counters": {k: eng.counters[k] for k in
                     ("comments_deleted", "threads_deleted", "replies_cascaded")},
    }
    legacy_view = {
        "policy": "delete removes only the clicked comment/card; reply cards are independent",
        "delete_result": leg,
        "orphan_reply_ids": orphan_reply_ids,
        "orphan_count": len(orphan_reply_ids),
        "symptom": "用户删除评论后，回复内容还留在侧栏。",
    }
    return _report("delete-cascade", cfg, fixed, legacy_view, checks)


def scenario_multi_order(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """修复 5：同段两人评论都保留，侧栏严格按锚点位置排序。"""
    eng = RtCommentEngine().load_canonical()
    items = eng.store.sidebar_items()
    order_ids = [i["thread_id"] for i in items]
    starts = [_to_int(i["start"]) for i in items]
    p3_items = [i for i in items if i["paragraph_id"] == "p3"]

    added = eng.add_annotation(paragraph_id="p3", quote="互不覆盖。",
                               thread_id="th-multi-c", author="新读者",
                               author_id="u-new", text="第三个人在同段尾句的批注。")
    order_after = [i["thread_id"] for i in eng.store.sidebar_items()]
    p3_after = [i["thread_id"] for i in eng.store.sidebar_items()
                if i["paragraph_id"] == "p3"]

    tie_probe = sort_threads_by_position([
        {"thread_id": "b", "start": 10, "created_seq": 2},
        {"thread_id": "a", "start": 10, "created_seq": 1},
        {"thread_id": "c", "start": 5, "created_seq": 9},
    ])

    legacy_index = LegacySidebarIndex()
    legacy_index.upsert({"thread_id": "th-multi-a", "paragraph_id": "p3", "start": 82})
    legacy_index.upsert({"thread_id": "th-multi-b", "paragraph_id": "p3", "start": 98})
    legacy_items = legacy_index.items()

    checks = _checks([
        ("canonical 侧栏 7 个线程按位置排序",
         order_ids == ["th-char", "th-multi-a", "th-multi-b", "th-ver",
                       "th-hl", "th-follow", "th-del"], str(order_ids)),
        ("起始字符严格非递减", starts == sorted(starts), str(starts)),
        ("同段 p3 的两条评论都在且顺序为 a(82)<b(98)",
         [i["thread_id"] for i in p3_items] == ["th-multi-a", "th-multi-b"]
         and [i["start"] for i in p3_items] == [82, 98],
         str([(i["thread_id"], i["start"]) for i in p3_items])),
        ("两条 p3 评论作者不同（林晓/陈默）",
         p3_items[0]["author"] == "林晓" and p3_items[1]["author"] == "陈默",
         f"{p3_items[0]['author']}/{p3_items[1]['author']}"),
        ("新增同段第三条 th-multi-c 锚点 [110,115)",
         added.get("ok") and added["anchor"]["start"] == 110
         and added["anchor"]["end"] == 115, str(added.get("anchor"))),
        ("插入后 p3 顺序为 a,b,c 且全局位置正确穿插",
         p3_after == ["th-multi-a", "th-multi-b", "th-multi-c"]
         and order_after == ["th-char", "th-multi-a", "th-multi-b", "th-multi-c",
                             "th-ver", "th-hl", "th-follow", "th-del"],
         str(order_after)),
        ("同位置按 created_seq/id 兜底排序",
         [i["thread_id"] for i in tie_probe] == ["c", "a", "b"],
         str([i["thread_id"] for i in tie_probe])),
        ("旧侧栏以段落为键，p3 第二条覆盖第一条（只剩 1 条）",
         len(legacy_items) == 1 and legacy_items[0]["thread_id"] == "th-multi-b",
         str([i["thread_id"] for i in legacy_items])),
        ("旧实现丢失 th-multi-a",
         all(i["thread_id"] != "th-multi-a" for i in legacy_items), "overwrite"),
    ])
    fixed = {
        "policy": "sidebar = sorted thread view keyed by thread_id; sort by anchor start, "
                  "tie-break created_seq then id",
        "order_ids": order_ids,
        "position_table": [{"thread_id": i["thread_id"], "paragraph_id": i["paragraph_id"],
                            "start": i["start"], "end": i["end"],
                            "author": i["author"], "reply_count": i["reply_count"]}
                           for i in items],
        "p3_pair": [{"thread_id": i["thread_id"], "start": i["start"],
                      "author": i["author"]} for i in p3_items],
        "after_add": {"order_ids": order_after, "p3_ids": p3_after,
                       "new_anchor": added.get("anchor")},
        "tie_break_probe": [i["thread_id"] for i in tie_probe],
    }
    legacy_view = {
        "policy": "sidebar cards stored in a dict keyed by paragraph_id",
        "p3_cards_after_two_commenters": [i["thread_id"] for i in legacy_items],
        "shown_count": len(legacy_items),
        "lost_ids": ["th-multi-a"],
        "symptom": "同一段被两个人评论，侧栏只显示一条。",
    }
    return _report("multi-order", cfg, fixed, legacy_view, checks)


def scenario_sidebar_follow(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """修复 6：滚动 scroll-spy 激活 + 点击按锚点几何滚动，侧栏与文档双向联动。"""
    eng = RtCommentEngine().load_canonical()
    layout = eng.layout()
    doc_h = _to_int(layout["doc_height"])

    sync_probes = []
    for scroll_y, expect in [(36, "th-char"), (264, "th-hl"), (340, "th-follow")]:
        view = eng.sync_scroll(scroll_y, FOLLOW_PROBE_VIEWPORT_H)
        sync_probes.append({"scroll_y": scroll_y, "viewport_h": FOLLOW_PROBE_VIEWPORT_H,
                            "reading_line": view["reading_line"],
                            "active_thread_id": view["active_thread_id"],
                            "expected": expect,
                            "ok": view["active_thread_id"] == expect})

    roundtrips = []
    for tid, expect_target in [("th-char", 36), ("th-hl", 264), ("th-follow", 340)]:
        e = RtCommentEngine().load_canonical()
        click = e.click_thread(tid, viewport_h=FOLLOW_PROBE_VIEWPORT_H,
                               desired_top=FOLLOW_PROBE_DESIRED_TOP)
        sync = e.sync_scroll(_to_int(click["scroll_y_target"]), FOLLOW_PROBE_VIEWPORT_H)
        roundtrips.append({"thread_id": tid, "anchor_y": click["anchor_y"],
                           "raw_target": click["raw_target"],
                           "scroll_target": click["scroll_y_target"],
                           "not_clamped": click["clamped"] is False,
                           "spy_active_after_scroll": sync["active_thread_id"],
                           "roundtrip_ok": click["scroll_y_target"] == expect_target
                           and click["clamped"] is False
                           and sync["active_thread_id"] == tid})

    clamp_max = RtCommentEngine().load_canonical().click_thread(
        "th-follow", viewport_h=560, desired_top=48)
    clamp_zero = clamp_scroll_target(84 - 120, 0, doc_h, FOLLOW_PROBE_VIEWPORT_H)

    # 顶部初始视图用全新引擎：无任何滚动/点击交互，active 由 scroll-spy 兜底。
    top_eng = RtCommentEngine().load_canonical()
    top_view = top_eng.sidebar_view(0, VIEWPORT_HEIGHT_PX)
    top_order = [i["thread_id"] for i in top_view["items"]]
    anchor_ys = {h["thread_id"]: anchor_pixel_y(layout, h["paragraph_id"], h["start_local"])
                 for h in eng.anchor_marks()}

    legacy = LegacySidebarFollow()
    leg_click = legacy.click("th-follow", top_view["items"])

    checks = _checks([
        ("确定性布局文档高度 596px", doc_h == 596, f"doc_height={doc_h}"),
        ("关键锚点像素纵坐标 char=84/hl=312/follow=388",
         anchor_ys.get("th-char") == 84 and anchor_ys.get("th-hl") == 312
         and anchor_ys.get("th-follow") == 388, str(anchor_ys)),
        ("滚动 36 -> 阅读线 84 激活 th-char",
         sync_probes[0]["ok"], str(sync_probes[0])),
        ("滚动 264 -> 阅读线 312 激活 th-hl",
         sync_probes[1]["ok"], str(sync_probes[1])),
        ("滚动 340 -> 阅读线 388 激活 th-follow",
         sync_probes[2]["ok"], str(sync_probes[2])),
        ("三次点击卡片的滚动目标分别为 36/264/340 且回滚激活一致",
         all(r["roundtrip_ok"] for r in roundtrips), str(roundtrips)),
        ("底部方向钳制：VH=560 时 raw=340 钳到 max_scroll=36",
         clamp_max["raw_target"] == 340 and clamp_max["scroll_y_target"] == 36
         and clamp_max["clamped"] is True and clamp_max["clamp_edge"] == "max",
         str({k: clamp_max.get(k) for k in ('raw_target', 'scroll_y_target', 'max_scroll', 'clamp_edge')})),
        ("负目标钳到 0 并标记 zero",
         clamp_zero["raw_target"] == -36 and clamp_zero["scroll_y_target"] == 0
         and clamp_zero["clamped"] is True and clamp_zero["clamp_edge"] == "zero",
         str(clamp_zero)),
        ("侧栏顺序与文档位置一致（7 线程）",
         top_order == ["th-char", "th-multi-a", "th-multi-b", "th-ver",
                       "th-hl", "th-follow", "th-del"], str(top_order)),
        ("顶部视口下全部卡片可见且有 anchor_y",
         all(i["visible"] and i["anchor_y"] is not None for i in top_view["items"]),
         f"visible={[i['thread_id'] for i in top_view['items'] if i['visible']]}"),
        ("旧联动点击不产生滚动目标、激活停在第一张",
         leg_click["linked"] is False and leg_click["scroll_target"] is None
         and leg_click["active_thread_id"] == "th-char", str(leg_click)),
    ])
    fixed = {
        "policy": "sidebar order follows document positions; scroll spy via anchor pixel "
                  "reading line; click computes clamped scroll target and selects card",
        "layout": {"doc_height": doc_h,
                    "blocks": [{"paragraph_id": b["paragraph_id"], "top": b["top"],
                                 "height": b["height"], "lines": b["lines"]}
                                for b in layout["blocks"]]},
        "anchor_y": anchor_ys,
        "scroll_probes": sync_probes,
        "click_roundtrips": roundtrips,
        "clamp_max_probe": {k: clamp_max.get(k) for k in
                            ("thread_id", "anchor_y", "raw_target", "scroll_y_target",
                             "max_scroll", "clamped", "clamp_edge",
                             "viewport_top_after")},
        "clamp_zero_probe": clamp_zero,
        "top_view_active": top_view["active_thread_id"],
    }
    legacy_view = {
        "policy": "sidebar is a static list; click handler only sets active to first card",
        "click_result": leg_click,
        "linkage": False,
        "symptom": "侧栏与文档不联动：滚动不高亮、点击卡片不滚动到原文。",
    }
    return _report("sidebar-follow", cfg, fixed, legacy_view, checks)


SCENARIO_FUNCTIONS = {
    "rtc_char_range": scenario_char_range,
    "rtc_thread_highlight": scenario_thread_highlight,
    "rtc_version_correct": scenario_version_correct,
    "rtc_delete_cascade": scenario_delete_cascade,
    "rtc_multi_order": scenario_multi_order,
    "rtc_sidebar_follow": scenario_sidebar_follow,
}


# ---------------------------------------------------------------------------
# Canonical 事件脚本（25 步，一次会话贯穿六项修复）
# ---------------------------------------------------------------------------

CANONICAL_SCRIPT: list[dict[str, Any]] = [
    {"op": "init", "mode": "canonical"},                                      # 1
    {"op": "char_range_probe"},                                               # 2
    {"op": "add_annotation", "thread_id": "th-replay-char",
     "paragraph_id": "p2",
     "quote": "卡片与原文区间一一对应", "author": "测试用户", "author_id": "u-test",
     "text": "回放脚本新增的字符区间批注"},                                    # 3
    {"op": "add_reply", "thread_id": "th-hl", "comment_id": "rc-hl-r3",
     "author": "林晓", "author_id": "u-lin", "text": "回放追加的第三条回复"},  # 4
    {"op": "highlight_probe", "thread_id": "th-hl"},                          # 5
    {"op": "edit_insert_paragraph", "before_paragraph": "p4",
     "paragraph_id": "p-ver-ins", "text": "版本校正插入的段落说明"},            # 6
    {"op": "edit_insert_text", "paragraph_id": "p2", "local": 8,
     "text": "（跨段补充）"},                                                  # 7
    {"op": "edit_insert_text", "paragraph_id": "p4", "local": 13,
     "text": "（修订版）"},                                                    # 8
    {"op": "version_probe", "thread_id": "th-ver"},                           # 9
    {"op": "order_probe"},                                                    # 10
    {"op": "sync_scroll", "scroll_y": 36, "viewport_h": 180},                 # 11
    {"op": "click_thread", "thread_id": "th-ver", "viewport_h": 180,
     "desired_top": 48},                                                       # 12
    {"op": "delete_thread", "thread_id": "th-del"},                           # 13
    {"op": "cascade_probe", "thread_id": "th-del"},                           # 14
    {"op": "delete_reply", "comment_id": "rc-hl-r3"},                         # 15
    {"op": "multi_probe", "paragraph_id": "p3"},                              # 16
    {"op": "highlight_probe", "thread_id": "th-hl"},                          # 17
    {"op": "add_reply", "thread_id": "th-multi-a", "comment_id": "rc-ma-r1",
     "author": "赵启", "author_id": "u-zhao", "text": "同段多人批注的第一条回复"},  # 18
    {"op": "validate_probe"},                                                 # 19
    {"op": "metrics_snapshot"},                                               # 20
    {"op": "render_probe"},                                                   # 21
    {"op": "click_thread", "thread_id": "th-follow", "viewport_h": 180,
     "desired_top": 48},                                                       # 22
    {"op": "sync_scroll", "scroll_y": 340, "viewport_h": 180},                # 23
    {"op": "final_render"},                                                   # 24
    {"op": "finalize"},                                                       # 25
]

CANONICAL_EVENT_COUNT = len(CANONICAL_SCRIPT)


def _dispatch_event(eng: RtCommentEngine, event: Mapping[str, Any],
                    index: int) -> dict[str, Any]:
    op = _to_str(event.get("op"), "unknown")
    if op == "init":
        if event.get("mode") == "canonical":
            eng.load_canonical()
            return {"ok": True, "detail": "init canonical rtcomment",
                    "summary": {"paragraphs": len(eng.doc["paragraphs"]),
                                 "comments": len(eng.store.comments),
                                 "threads": len(eng.store.root_ids())}}
        eng.load_blank()
        return {"ok": True, "detail": "init blank rtcomment",
                "summary": {"paragraphs": 1, "comments": 0}}

    if op == "char_range_probe":
        eng.counters["char_range_probes"] += 1
        root = eng.store.get("th-char")
        anchor = (root or {}).get("anchor") if root else None
        ok = bool(anchor) and plain_text(eng.doc["paragraphs"])[
            _to_int(anchor["start"]):_to_int(anchor["end"])] == anchor.get("quote")
        return {"ok": ok, "detail": f"th-char range={anchor['start']}-{anchor['end']}",
                "summary": {"thread_id": "th-char", "start": anchor.get("start"),
                             "end": anchor.get("end"), "quote_ok": ok}}

    if op == "add_annotation":
        r = eng.add_annotation(paragraph_id=event.get("paragraph_id"),
                               quote=event.get("quote"),
                               local_start=event.get("local_start"),
                               local_end=event.get("local_end"),
                               start=event.get("start"), end=event.get("end"),
                               thread_id=event.get("thread_id"),
                               comment_id=event.get("comment_id"),
                               author=event.get("author", "演示用户"),
                               author_id=event.get("author_id", ""),
                               text=event.get("text", ""))
        return {"ok": bool(r.get("ok")), "detail": f"add_annotation {r.get('thread_id')} "
                                                   f"{r.get('reason', '')}",
                "summary": {"thread_id": r.get("thread_id"),
                              "anchor": r.get("anchor")}}

    if op in ("add_reply", "reply"):
        r = eng.add_reply(event.get("thread_id"), comment_id=event.get("comment_id"),
                          author=event.get("author", "匿名用户"),
                          author_id=event.get("author_id", ""),
                          text=event.get("text", ""))
        return {"ok": bool(r.get("ok")),
                "detail": f"add_reply {event.get('thread_id')} -> {r.get('comment_id')} "
                          f"{r.get('reason', '')}",
                "summary": {"comment_id": r.get("comment_id"),
                             "highlight_unchanged": r.get("highlight_unchanged")}}

    if op == "highlight_probe":
        eng.counters["highlight_probes"] += 1
        tid = _to_str(event.get("thread_id"))
        h = next((x for x in eng.store.highlights() if x["thread_id"] == tid), None)
        ok = h is not None and h["status"] == "ok" and h["end"] > h["start"]
        return {"ok": ok, "detail": f"highlight {tid} present={h is not None} "
                                    f"range={None if h is None else [h['start'], h['end']]}",
                "summary": {"thread_id": tid, "highlight": h}}

    if op in ("edit_insert_paragraph", "edit_insert_text", "edit_delete_text"):
        edit = dict(event)
        edit["op"] = {
            "edit_insert_paragraph": "insert_paragraph",
            "edit_insert_text": "insert_text",
            "edit_delete_text": "delete_text",
        }[op]
        r = eng.apply_edit(edit)
        return {"ok": bool(r.get("ok")),
                "detail": f"edit {edit['op']} version={r.get('version')} {r.get('reason', '')}",
                "summary": {"version": r.get("version"), "remapped": r.get("remapped")}}

    if op == "version_probe":
        eng.counters["version_probes"] += 1
        tid = _to_str(event.get("thread_id"))
        root = eng.store.get(tid)
        anchor = (root or {}).get("anchor") if root else None
        ok = bool(anchor) and anchor.get("status") == "ok" and anchor.get("paragraph_id") == "p4"
        return {"ok": ok,
                "detail": f"version_probe {tid} -> "
                          f"{None if anchor is None else [anchor['start'], anchor['end']]} "
                          f"{None if anchor is None else anchor.get('recovery')}",
                "summary": {"thread_id": tid, "anchor": anchor,
                             "doc_version": eng.doc.get("version")}}

    if op == "order_probe":
        eng.counters["order_probes"] += 1
        items = eng.store.sidebar_items()
        ids = [i["thread_id"] for i in items]
        starts = [_to_int(i["start"]) for i in items]
        ok = starts == sorted(starts)
        p3 = [i["thread_id"] for i in items if i["paragraph_id"] == "p3"]
        return {"ok": ok and p3[:2] == ["th-multi-a", "th-multi-b"],
                "detail": f"order={ids}",
                "summary": {"order_ids": ids, "starts": starts, "p3_ids": p3}}

    if op == "sync_scroll":
        view = eng.sync_scroll(event.get("scroll_y", 0),
                                event.get("viewport_h", VIEWPORT_HEIGHT_PX))
        return {"ok": True, "detail": f"sync_scroll y={view['scroll_y']} "
                                      f"active={view['active_thread_id']}",
                "summary": {"active_thread_id": view["active_thread_id"],
                             "spy_active": view["spy_active_thread_id"],
                             "scroll_y": view["scroll_y"]}}

    if op == "click_thread":
        r = eng.click_thread(event.get("thread_id"),
                              viewport_h=event.get("viewport_h", VIEWPORT_HEIGHT_PX),
                              desired_top=event.get("desired_top", ACTIVE_LINE_OFFSET_PX))
        return {"ok": bool(r.get("ok")),
                "detail": f"click {event.get('thread_id')} -> scroll {r.get('scroll_y_target')} "
                          f"active={r.get('active_thread_id')} clamped={r.get('clamped')}",
                "summary": r}

    if op in ("delete_thread", "delete_comment"):
        r = eng.delete_comment(event.get("thread_id") or event.get("comment_id") or event.get("cid"))
        return {"ok": bool(r.get("ok")),
                "detail": f"delete {r.get('deleted_ids')} cascade={r.get('cascade')} "
                          f"{r.get('reason', '')}",
                "summary": {"deleted_ids": r.get("deleted_ids"),
                             "cascade": r.get("cascade"), "scope": r.get("scope")}}

    if op == "cascade_probe":
        tid = _to_str(event.get("thread_id"))
        ids = [tid] + [c["id"] for c in eng.store.comments.values()
                       if _to_str(c.get("root_id")) == tid]
        alive = [cid for cid in ids if eng.store.get(cid) is not None]
        sidebar_ids = [i["thread_id"] for i in eng.store.sidebar_items()]
        ok = not alive and tid not in sidebar_ids
        return {"ok": ok, "detail": f"cascade_probe {tid} alive={alive}",
                "summary": {"thread_id": tid, "alive_ids": alive,
                             "sidebar_ids": sidebar_ids}}

    if op == "delete_reply":
        r = eng.delete_comment(event.get("comment_id"))
        return {"ok": bool(r.get("ok")),
                "detail": f"delete_reply {r.get('deleted_ids')} {r.get('reason', '')}",
                "summary": r}

    if op == "multi_probe":
        pid = _to_str(event.get("paragraph_id"), "p3")
        items = [i for i in eng.store.sidebar_items() if i["paragraph_id"] == pid]
        ids = [i["thread_id"] for i in items]
        starts = [i["start"] for i in items]
        ok = ids[:2] == ["th-multi-a", "th-multi-b"] and starts == sorted(starts)
        return {"ok": ok, "detail": f"multi_probe {pid} -> {ids}",
                "summary": {"paragraph_id": pid, "ids": ids, "starts": starts}}

    if op == "validate_probe":
        eng.counters["validation_runs"] += 1
        v = eng.validate()
        return {"ok": v["valid"], "detail": f"validate valid={v['valid']} errors={v['errors']}",
                "summary": {"valid": v["valid"], "errors": v["errors"],
                             "comment_count": v["comment_count"],
                             "paragraph_count": v["paragraph_count"]}}

    if op == "metrics_snapshot":
        return {"ok": True, "detail": "metrics snapshot",
                "summary": dict(eng.counters)}

    if op in ("render_probe", "final_render"):
        eng.counters["render_probes"] += 1
        rendered = eng.render_html()
        required = ["id=\"rtc-mark-th-char\"", "id=\"rtc-mark-th-multi-a\"",
                    "id=\"rtc-mark-th-multi-b\"", "id=\"rtc-mark-th-ver\"",
                    "id=\"rtc-mark-th-hl\"", "id=\"rtc-mark-th-follow\"",
                    "id=\"rtc-mark-th-replay-char\"",
                    "同段多人批注的第一条回复"]
        missing = [t for t in required if t not in rendered]
        forbidden = ["rtc-card-th-del", "rtc-reply-rc-del-r1",
                     "回放追加的第三条回复"]
        leaked = [t for t in forbidden if t in rendered]
        ok = not missing and not leaked
        return {"ok": ok,
                "detail": f"render missing={missing} leaked={leaked} len={len(rendered)}",
                "summary": {"html_len": len(rendered), "missing_tokens": missing,
                             "leaked_tokens": leaked},
                "rendered": rendered}

    if op == "finalize":
        items = eng.store.sidebar_items()
        return {"ok": True, "detail": f"finalize threads={len(items)}",
                "summary": {"order_ids": [i["thread_id"] for i in items],
                             "comments": len(eng.store.comments),
                             "doc_version": eng.doc.get("version")}}

    if op in ("add_root", "post_comment", "add_comment"):
        cid = _to_str(event.get("id") or event.get("comment_id"), f"custom-{index}")
        r = eng.add_comment(comment_id=cid, author=event.get("author", "自定义用户"),
                            author_id=event.get("author_id", ""),
                            text=event.get("text", ""))
        return {"ok": bool(r.get("ok")), "detail": f"add_comment {cid}",
                "summary": {"id": cid}}

    return {"ok": False, "detail": f"unknown op: {op}"}


def replay_script(script: Any, *, seed: int = 1) -> dict[str, Any]:
    """驱动任意事件脚本；每个输入元素产生一条 transition 记录，永不抛出。"""
    if isinstance(script, (list, tuple)):
        events = list(script)
    elif script is None:
        events = []
    else:
        events = [script]

    eng = RtCommentEngine()
    records: list[dict[str, Any]] = []
    rendered = ""
    for index, event in enumerate(events):
        op_name = _to_str(event.get("op")) if isinstance(event, Mapping) else type(event).__name__
        try:
            body = _dispatch_event(
                eng, event if isinstance(event, Mapping)
                else {"op": "__junk__", "value": event}, index)
        except Exception as exc:  # noqa: BLE001
            body = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        record = {"index": index, "op": op_name or "unknown",
                  "ok": bool(body.get("ok", False)),
                  "detail": _to_str(body.get("detail"), "")[:240]}
        if "summary" in body:
            record["summary"] = _deep_copy(body["summary"])
        records.append(record)
        if "rendered" in body:
            rendered = _to_str(body["rendered"])

    if not rendered:
        rendered = eng.render_html()

    eng.counters["events"] = len(events)
    items = eng.store.sidebar_items()
    counts = {
        "paragraphs": len(eng.doc.get("paragraphs", [])),
        "comments": len(eng.store.comments),
        "threads": len(eng.store.root_ids()),
        "replies": sum(len(eng.store.reply_ids(t)) for t in eng.store.root_ids()),
        "anchors": len(eng.store.highlights()),
    }
    final = {
        "doc_version": _to_int(eng.doc.get("version"), 1),
        "sidebar_order": [i["thread_id"] for i in items],
        "thread_ids": eng.store.root_ids(),
        "th_hl_reply_ids": eng.store.reply_ids("th-hl"),
        "th_ma_reply_ids": eng.store.reply_ids("th-multi-a"),
        "th_del_exists": eng.store.get("th-del") is not None,
        "th_replay_char_exists": eng.store.get("th-replay-char") is not None,
        "active_thread_id": eng.active_thread_id,
        "anchor_statuses": {h["thread_id"]: h["status"] for h in eng.store.highlights()},
    }
    validation = eng.validate()
    payload = {
        "seed": seed,
        "records": [{"op": r["op"], "ok": r["ok"]} for r in records],
        "final": final, "counts": counts, "counters": dict(eng.counters),
    }
    status = requirements_status()
    return {
        "ok": True,
        "seed": seed,
        "events": len(events),
        "transitions": len(records),
        "transition_records": records,
        "final": final,
        "counts": counts,
        "counters": dict(eng.counters),
        "engine_counters": dict(eng.counters),
        "validation_valid": validation["valid"],
        "rendered": rendered,
        "hash": canonical_hash(payload),
        "all_requirements_met": status["met"] == len(REQUIREMENTS),
        "requirements_met": status["met"],
        "requirements": status["items"],
    }


def run_all_scenarios() -> list[dict[str, Any]]:
    return [SCENARIO_FUNCTIONS[name]({}) for name in CORE_ENTRIES]


def requirements_status() -> dict[str, Any]:
    results = run_all_scenarios()
    items = []
    met = 0
    for req, result in zip(REQUIREMENTS, results):
        verified = result.get("fix_verified") is True
        met += int(verified)
        items.append({"id": req["id"], "entry": req["entry"],
                      "title": req["title"], "verified": verified})
    return {"met": met, "total": len(REQUIREMENTS), "items": items}


# ---------------------------------------------------------------------------
# 九个生命周期入口的内部实现
# ---------------------------------------------------------------------------

def _load_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    files = []
    for item in BUNDLE_FILES:
        payload = {"name": item["name"], "kind": item["kind"],
                   "canonical_events": CANONICAL_EVENT_COUNT}
        files.append({"name": item["name"], "kind": item["kind"],
                      "bytes": len(canonical_json(payload))})
    return {
        "ok": True,
        "bundle_id": "rtcomment-demo-bundle",
        "schema": SCHEMA,
        "module": MODULE,
        "entry_contract_version": ENTRY_CONTRACT_VERSION,
        "event_count": CANONICAL_EVENT_COUNT,
        "file_count": len(files),
        "files": files,
        "config": _deep_copy(PIPELINE_CONFIG),
        "events": _deep_copy(CANONICAL_SCRIPT),
        "replay_hash": replay["hash"],
    }


def _build_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    status = requirements_status()
    counters = replay["counters"]
    pipeline_ok = (replay["events"] == CANONICAL_EVENT_COUNT
                   and replay["transitions"] == CANONICAL_EVENT_COUNT
                   and all(t["ok"] for t in replay["transition_records"])
                   and status["met"] == len(REQUIREMENTS)
                   and replay["validation_valid"])
    return {
        "ok": True,
        "pipeline_ok": pipeline_ok,
        "all_requirements_met": status["met"] == len(REQUIREMENTS),
        "requirements": status["items"],
        "summary": {
            "requirements_met": status["met"],
            "requirements_total": len(REQUIREMENTS),
            "canonical_events": CANONICAL_EVENT_COUNT,
            "canonical_transitions": replay["transitions"],
            "paragraphs": replay["counts"]["paragraphs"],
            "comments": replay["counts"]["comments"],
            "threads": replay["counts"]["threads"],
            "replies": replay["counts"]["replies"],
            "anchors": replay["counts"]["anchors"],
            "edits_applied": counters["edits_applied"],
            "anchors_remapped": counters["anchors_remapped"],
            "comments_deleted": counters["comments_deleted"],
            "replies_cascaded": counters["replies_cascaded"],
            "sidebar_syncs": counters["sidebar_syncs"],
            "sidebar_clicks": counters["sidebar_clicks"],
        },
        "replay_hash": replay["hash"],
    }


def _render_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    html_text = replay["rendered"]
    evidence = {
        "char_mark": 'id="rtc-mark-th-char"' in html_text,
        "multi_a_mark": 'id="rtc-mark-th-multi-a"' in html_text,
        "multi_b_mark": 'id="rtc-mark-th-multi-b"' in html_text,
        "version_mark": 'id="rtc-mark-th-ver"' in html_text,
        "thread_mark": 'id="rtc-mark-th-hl"' in html_text,
        "follow_mark": 'id="rtc-mark-th-follow"' in html_text,
        "replay_annotation": 'id="rtc-mark-th-replay-char"' in html_text,
        "positioned_cards": 'id="rtc-card-th-multi-b"' in html_text,
        "cascade_removed": 'rtc-card-th-del' not in html_text
                           and 'rtc-reply-rc-del-r1' not in html_text,
        "new_reply_rendered": "同段多人批注的第一条回复" in html_text,
    }
    return {
        "ok": True,
        "html": html_text,
        "comment_count": replay["counts"]["comments"],
        "thread_count": replay["counts"]["threads"],
        "reply_count": replay["counts"]["replies"],
        "paragraph_count": replay["counts"]["paragraphs"],
        "highlight_count": replay["counts"]["anchors"],
        "sidebar_order": replay["final"]["sidebar_order"],
        "contains_key_evidence": evidence,
        "all_key_evidence": all(evidence.values()),
    }


def _validate_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    canonical = {"valid": replay["validation_valid"],
                 "checks": [{"name": "canonical-replay-store",
                             "ok": replay["validation_valid"]}]}
    canonical_paras = build_canonical_document()["paragraphs"]

    def probe(name: str, data: Any) -> dict[str, Any]:
        result = validate_rtcomment_data(data)
        return {"name": name, "rejected": result["valid"] is False,
                "valid": result["valid"], "errors": result["errors"]}

    probes = [
        probe("document-paragraphs-not-list",
              {"document": {"version": 1, "paragraphs": "nope"}, "comments": []}),
        probe("comment-missing-id",
              {"document": {"paragraphs": canonical_paras},
               "comments": [{"author": "x", "text": "无 id 的评论"}]}),
        probe("duplicate-comment-id",
              {"document": {"paragraphs": canonical_paras},
               "comments": [{"id": "d1", "text": "a"}, {"id": "d1", "text": "b"}]}),
        probe("reply-parent-id-missing",
              {"document": {"paragraphs": canonical_paras},
               "comments": [{"id": "c1", "parent_id": "ghost-thread",
                             "root_id": "ghost-thread", "text": "x"}]}),
        probe("anchor-range-out-of-bounds",
              {"document": {"paragraphs": canonical_paras},
               "comments": [{"id": "c1", "parent_id": None,
                             "anchor": {"start": 9999, "end": 10000, "quote": ""}}]}),
    ]
    rejected_count = sum(1 for p in probes if p["rejected"])
    return {
        "ok": True,
        "valid_document": replay["validation_valid"],
        "document_validation": canonical,
        "bad_documents_rejected": rejected_count == len(probes),
        "bad_probe_count": len(probes),
        "probes": probes,
        "probe_names": [p["name"] for p in probes],
    }


def _metrics_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    replay = replay_script(CANONICAL_SCRIPT)
    return {
        "ok": True,
        "canonical_events": CANONICAL_EVENT_COUNT,
        "counters": _deep_copy(replay["counters"]),
        "counts": _deep_copy(replay["counts"]),
        "final": _deep_copy(replay["final"]),
        "hash": replay["hash"],
    }


def _audit_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    stage_checks: list[tuple[str, Callable[[], dict[str, Any]], Callable[[dict[str, Any]], bool]]] = [
        ("load", load_rtcomment, lambda r: r.get("event_count") == CANONICAL_EVENT_COUNT),
        ("build", build_rtcomment, lambda r: r.get("pipeline_ok") is True),
        ("char-range", rtc_char_range, lambda r: r.get("fix_verified") is True),
        ("thread-highlight", rtc_thread_highlight, lambda r: r.get("fix_verified") is True),
        ("version-correct", rtc_version_correct, lambda r: r.get("fix_verified") is True),
        ("delete-cascade", rtc_delete_cascade, lambda r: r.get("fix_verified") is True),
        ("multi-order", rtc_multi_order, lambda r: r.get("fix_verified") is True),
        ("sidebar-follow", rtc_sidebar_follow, lambda r: r.get("fix_verified") is True),
        ("canonical_replay", replay_rtcomment,
         lambda r: r.get("all_requirements_met") is True),
    ]
    events = []
    for stage, fn, predicate in stage_checks:
        try:
            result = fn(1)
            ok = bool(predicate(result))
            detail = (f"ok={result.get('ok')} fix={result.get('fix_verified')} "
                      f"pipeline={result.get('pipeline_ok')} "
                      f"met={result.get('all_requirements_met')}")
        except Exception as exc:  # noqa: BLE001
            ok = False
            detail = f"{type(exc).__name__}: {exc}"
        events.append({"stage": stage, "ok": ok, "detail": detail[:200]})
    return {
        "ok": all(e["ok"] for e in events),
        "passed": all(e["ok"] for e in events),
        "stage_count": len(events),
        "stages": [e["stage"] for e in events],
        "events": events,
    }


def _fallback_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    junk_args: list[Any] = [
        None, 1, "garbage", {"error": "网络断了"},
        {"x": [None, 1, object()], "value": object()},
        [{"op": "weird"}, None, 123],
        (),
    ]
    probes: list[dict[str, Any]] = []
    other_entries = [name for name in ALL_ENTRIES if name != "fallback_rtcomment"]
    for i, name in enumerate(other_entries):
        fn = globals().get(name)
        arg = junk_args[i % len(junk_args)]

        def _probe_entry(fn: Any = fn, arg: Any = arg) -> bool:
            if not callable(fn):
                return False
            result = fn() if isinstance(arg, tuple) else fn(arg)
            return isinstance(result, dict)
        try:
            safe = bool(_probe_entry())
        except Exception:  # noqa: BLE001
            safe = False
        probes.append({"name": f"entry:{name}:{type(arg).__name__}", "safe": safe})

    def _probe_engine_garbage() -> bool:
        eng = RtCommentEngine().load_blank()
        eng.add_annotation(paragraph_id="ghost", quote="x")
        eng.add_reply(None, text=[None, object()])
        eng.delete_comment(object())
        eng.apply_edit({"op": "bogus"})
        eng.sync_scroll(object(), "not-int")
        eng.click_thread("ghost")
        return isinstance(eng.render_html(), str) and isinstance(eng.validate(), dict)

    extra_probes = [
        ("engine:garbage-operations", _probe_engine_garbage),
        ("replay:junk-script",
         lambda: isinstance(replay_script([{"type": "weird"}, "junk", None, 123]), dict)),
        ("validate:garbage-payload",
         lambda: isinstance(validate_rtcomment_data(object()), dict)),
    ]
    for name, checker in extra_probes:
        try:
            safe = bool(checker())
        except Exception:  # noqa: BLE001
            safe = False
        probes.append({"name": name, "safe": safe})

    probes_ok = sum(1 for p in probes if p["safe"])
    error = cfg.get("error")
    if error is not None:
        fallback_state = {
            "state": "error", "message": _to_str(error),
            "user_can_retry": True, "retry_button": "重试",
            "safe_mode": True, "last_good_state": "canonical-bundle",
        }
    else:
        fallback_state = {
            "state": "ready", "message": "", "user_can_retry": False,
            "retry_button": None, "safe_mode": True,
        }
    return {
        "ok": probes_ok == FALLBACK_PROBE_COUNT,
        "all_safe": probes_ok == FALLBACK_PROBE_COUNT,
        "probes_ok": probes_ok,
        "probes_total": FALLBACK_PROBE_COUNT,
        "probes": probes,
        "fallback_state": fallback_state,
    }


def _determinism_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    first = replay_script(CANONICAL_SCRIPT)
    second = replay_script(CANONICAL_SCRIPT)
    h1, h2 = first["hash"], second["hash"]
    return {
        "ok": True,
        "deterministic": h1 == h2 and len(h1) == 64
                        and first["counters"] == second["counters"]
                        and first["final"] == second["final"]
                        and first["rendered"] == second["rendered"],
        "hash": h1,
        "hashes": [h1, h2],
        "runs": 2,
    }


def _replay_bundle(cfg: Mapping[str, Any]) -> dict[str, Any]:
    script = cfg.get("script")
    return replay_script(CANONICAL_SCRIPT if script is None else script)


# ---------------------------------------------------------------------------
# 15 个公开契约入口（签名与 tests/test_rtcomment.py 的 CASES 对应）
# ---------------------------------------------------------------------------

def rtc_char_range(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("rtc_char_range", scenario_char_range, args, kwargs)


def rtc_thread_highlight(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("rtc_thread_highlight", scenario_thread_highlight, args, kwargs)


def rtc_version_correct(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("rtc_version_correct", scenario_version_correct, args, kwargs)


def rtc_delete_cascade(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("rtc_delete_cascade", scenario_delete_cascade, args, kwargs)


def rtc_multi_order(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("rtc_multi_order", scenario_multi_order, args, kwargs)


def rtc_sidebar_follow(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("rtc_sidebar_follow", scenario_sidebar_follow, args, kwargs)


def load_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("load_rtcomment", _load_bundle, args, kwargs)


def build_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("build_rtcomment", _build_bundle, args, kwargs)


def render_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("render_rtcomment", _render_bundle, args, kwargs)


def validate_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("validate_rtcomment", _validate_bundle, args, kwargs)


def metrics_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("metrics_rtcomment", _metrics_bundle, args, kwargs)


def audit_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("audit_rtcomment", _audit_bundle, args, kwargs)


def fallback_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("fallback_rtcomment", _fallback_bundle, args, kwargs)


def determinism_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("determinism_rtcomment", _determinism_bundle, args, kwargs)


def replay_rtcomment(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _call_entry("replay_rtcomment", _replay_bundle, args, kwargs)


# ---------------------------------------------------------------------------
# 直接运行：python3 -I fullstack/rtcomment.py -> 内置自检
# ---------------------------------------------------------------------------

def run_module_selftest() -> int:
    failures: list[str] = []

    def expect(name: str, cond: bool, detail: Any = "") -> None:
        print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")
        if not cond:
            failures.append(name)

    for name in ALL_ENTRIES:
        result = globals()[name](1)
        expect(f"entry {name}(1) ok-dict",
               isinstance(result, dict) and result.get("ok") is True,
               str(result.get("error", ""))[:120])
        json.dumps(jsonable(result), ensure_ascii=False)
    for name in CORE_ENTRIES:
        result = globals()[name](1)
        bad = [c["name"] for c in result.get("checks", []) if not c.get("ok")]
        expect(f"scenario {name} fix_verified", result.get("fix_verified") is True,
               str(bad)[:240])
    fb = fallback_rtcomment(1)
    expect("fallback 17/17 safe", fb["all_safe"] and fb["probes_ok"] == 17,
           f"{fb['probes_ok']}/{fb['probes_total']}")
    d1 = determinism_rtcomment(1)
    d2 = determinism_rtcomment(1)
    expect("determinism hash stable 64-hex",
           d1["deterministic"] and len(d1["hash"]) == 64 and d1["hash"] == d2["hash"])
    rp = replay_rtcomment(1)
    expect("canonical replay 25/25 all ok",
           rp["events"] == CANONICAL_EVENT_COUNT and rp["transitions"] == CANONICAL_EVENT_COUNT
           and all(t["ok"] for t in rp["transition_records"])
           and rp["all_requirements_met"] is True,
           f"events={rp['events']} bad={[t['index'] for t in rp['transition_records'] if not t['ok']]}")
    junk = replay_rtcomment([{"type": "weird"}, "junk", None, 123])
    expect("junk replay records failures without crash",
           junk["events"] == 4 and junk["transitions"] == 4
           and any(not t["ok"] for t in junk["transition_records"]))
    custom = replay_rtcomment([{"op": "init"},
                               {"op": "add_comment", "text": "自定义评论hello"}])
    expect("custom replay contains hello",
           custom["events"] == 2 and "hello" in custom["rendered"])
    audit = audit_rtcomment(1)
    expect("audit 9 stages passed", audit["passed"] and audit["stage_count"] == 9,
           str([e["stage"] for e in audit["events"] if not e["ok"]]))
    print()
    if failures:
        print(f"MODULE SELFTEST FAILURES: {len(failures)} -> {failures}")
        return 1
    print("MODULE SELFTEST ALL PASS")
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(run_module_selftest())
