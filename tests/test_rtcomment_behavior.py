"""rtcomment 六项修复的仓库内行为测试（在 15 个契约用例之外补充真实断言）。

运行：python -m pytest -q

对应题面给出的六条修复方针：
锚点按字符区间 / 高亮按线程保留 / 漂移按版本校正 /
删除按级联清理 / 多条按位置排序 / 侧栏按文档联动。

所有魔法数字均来自 fullstack/rtcomment.py 的确定性 canonical 夹具
（8 段文档、7 个字符锚点线程、5 条预置回复、25 步 canonical 回放）；
同一份断言的独立自检在 /home/zhangfeng/feedback/rtcomment_selfcheck/behavior_check.py。
"""

import json

import pytest

import fullstack.rtcomment as mod

ENTRIES = [
    "rtc_char_range",
    "rtc_thread_highlight",
    "rtc_version_correct",
    "rtc_delete_cascade",
    "rtc_multi_order",
    "rtc_sidebar_follow",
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

Q_CHAR = "右侧栏都会生成一条对应的评论卡片"
Q_VER = "字符区间作为唯一锚点坐标"
Q_HL = "根评论的高亮会跟随整个线程保留"
CANONICAL_ORDER = [
    "th-char", "th-multi-a", "th-multi-b", "th-ver",
    "th-hl", "th-follow", "th-del",
]


# ---------------------------------------------------------------- 契约健壮性

def test_all_entries_listed_in_all_entries():
    assert mod.ALL_ENTRIES == ENTRIES
    assert len(mod.ALL_ENTRIES) == 15
    assert mod.CORE_ENTRIES == ENTRIES[:6]
    assert mod.REQUIREMENT_IDS == [
        "char-range", "thread-highlight", "version-correct",
        "delete-cascade", "multi-order", "sidebar-follow"]


@pytest.mark.parametrize("name", ENTRIES)
def test_all_entries_demo_return_ok_dict(name):
    result = getattr(mod, name)(1)
    assert isinstance(result, dict)
    assert result.get("ok") is True
    json.dumps(mod.jsonable(result), ensure_ascii=False)


@pytest.mark.parametrize("name", ENTRIES)
def test_all_entries_tolerate_empty_none_and_garbage(name):
    fn = getattr(mod, name)
    assert isinstance(fn(), dict)
    assert isinstance(fn(None), dict)
    assert isinstance(fn({"x": [None, 1, object()], "value": object()}), dict)
    assert isinstance(fn("garbage"), dict)
    assert isinstance(fn([{"op": "weird"}, None, 123]), dict)


def test_module_direct_selftest_passes():
    assert mod.run_module_selftest() == 0


# ---------------------------------------------------------------- 1. 锚点按字符区间

def test_char_range_geometry_math():
    paras = mod.CANONICAL_PARAGRAPHS
    spans = mod.paragraph_span_table(paras)
    by_id = {s["paragraph_id"]: s for s in spans}
    assert (by_id["p2"]["start"], by_id["p2"]["end"]) == (44, 81)
    anchor = mod.anchor_from_quote(paras, "p2", Q_CHAR, thread_id="th-char")
    assert anchor["start"] == 52 and anchor["end"] == 68
    assert anchor["start_local"] == 8 and anchor["end_local"] == 24
    assert anchor["paragraph_id"] == "p2" and anchor["quote_matches"] is True
    assert mod.plain_text(paras)[52:68] == Q_CHAR
    # 纯区间构造与跨段标记
    a = mod.make_char_anchor(paras, 0, 43, thread_id="x")
    assert a["paragraph_id"] == "p1" and a["start_local"] == 0 and a["end_local"] == 43


def test_char_range_scenario_canonical_evidence():
    s = mod.rtc_char_range(1)
    assert s["ok"] is True and s["fix_verified"] is True
    assert s["requirement_id"] == "char-range"
    f = s["fixed"]
    assert f["selection"] == {
        "paragraph_id": "p2", "local_start": 8, "local_end": 24, "text": Q_CHAR}
    assert f["anchor"]["start"] == 52 and f["anchor"]["end"] == 68
    assert f["anchor"]["paragraph_id"] == "p2"
    assert f["range_length"] == 16 and f["resolved_text"] == Q_CHAR
    assert f["engine_add"]["ok"] is True
    assert f["engine_add"]["anchor_start"] == 52
    assert f["engine_add"]["anchor_end"] == 68
    legacy = s["legacy"]
    assert legacy["misplaced"] is True
    assert legacy["mapper"]["paragraph_id"] == "p1"
    assert legacy["mapper"]["start"] == 43 and legacy["mapper"]["end"] == 43
    assert legacy["mapper"]["range_length"] == 0
    assert legacy["mapper"]["snapped_to"] == "previous-paragraph-end"


def test_legacy_mapper_always_lands_previous_paragraph_end():
    mapper = mod.LegacyCharRangeMapper()
    out = mapper.map_selection(mod.CANONICAL_PARAGRAPHS, "p6", 10, 20)
    # p6 是第 6 段（index 5），旧映射落到 p5 末尾（p5 文本区间 [154,190)）。
    assert out["paragraph_id"] == "p5" and out["start"] == 190 and out["end"] == 190
    assert out["range_length"] == 0


# ---------------------------------------------------------------- 2. 高亮按线程保留

def test_thread_highlight_scenario_canonical_evidence():
    s = mod.rtc_thread_highlight(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    assert f["thread_id"] == "th-hl"
    assert f["highlight_before"] == f["highlight_after"]
    assert (f["highlight_after"]["start"], f["highlight_after"]["end"]) == (164, 179)
    assert f["range_identical"] is True
    assert f["highlights_set_identical"] is True
    assert f["reply_ids_after"] == [
        "rc-hl-r1", "rc-hl-r2", "rc-th-s1", "rc-th-s2"]
    assert f["reply_count"] == 4
    assert f["mark_present_in_html"] is True
    assert f["new_reply_rendered"] is True
    legacy = s["legacy"]
    assert legacy["highlight_count_before_reply"] == 1
    assert legacy["highlight_count_after_reply"] == 0
    assert legacy["root_highlight_gone"] is True


def test_engine_reply_never_changes_highlight_set():
    eng = mod.RtCommentEngine().load_canonical()
    before = mod.canonical_json(eng.store.highlights())
    r = eng.add_reply("th-hl", comment_id="rc-unit-r", author="甲", text="单元回复")
    assert r["ok"] is True and r["highlight_unchanged"] is True
    after = mod.canonical_json(eng.store.highlights())
    assert before == after
    # 高亮键是线程 id，且每个根线程恰好一条。
    hids = {h["thread_id"] for h in eng.store.highlights()}
    assert set(CANONICAL_ORDER) <= hids
    html = eng.render_html()
    assert 'id="rtc-mark-th-hl"' in html
    assert 'id="rtc-reply-rc-unit-r"' in html
    # 全新 canonical 文档上，mark 的局部区间与夹具坐标一致。
    fresh = mod.RtCommentEngine().load_canonical()
    fresh_html = fresh.render_html()
    assert ('id="rtc-mark-th-char" data-thread-id="th-char" '
            'data-start="8" data-end="24"') in fresh_html
    assert ('id="rtc-mark-th-ver" data-thread-id="th-ver" '
            'data-start="13" data-end="25"') in fresh_html
    assert 'id="rtc-card-th-multi-b" data-thread-id="th-multi-b" ' \
           'data-paragraph-id="p3" data-position="98"' in fresh_html
    assert fresh.store.sidebar_items()[0]["thread_id"] == "th-char"


# ---------------------------------------------------------------- 3. 漂移按版本校正

def test_range_transform_insert_and_delete_math():
    # 插入：位于锚点起点的插入把区间整体右移（插入文本在锚点原文之前）。
    s, e = mod.transform_range_through_edit(129, 141, {"kind": "insert", "pos": 116, "length": 12})
    assert (s, e) == (141, 153)
    s, e = mod.transform_range_through_edit(141, 153, {"kind": "insert", "pos": 52, "length": 6})
    assert (s, e) == (147, 159)
    s, e = mod.transform_range_through_edit(147, 159, {"kind": "insert", "pos": 147, "length": 5})
    assert (s, e) == (152, 164)
    # 删除：区间之前的删除把区间整体左移删除长度；区间之后的删除不影响。
    s, e = mod.transform_range_through_edit(129, 141, {"kind": "delete", "start": 10, "end": 20})
    assert (s, e) == (119, 131)
    s, e = mod.transform_range_through_edit(129, 141, {"kind": "delete", "start": 200, "end": 210})
    assert (s, e) == (129, 141)
    s, e = mod.transform_range_through_edit(130, 140, {"kind": "delete", "start": 120, "end": 125})
    assert (s, e) == (125, 135)
    # 锚点被整段删除 -> 端点坍缩。
    s, e = mod.transform_range_through_edit(130, 135, {"kind": "delete", "start": 128, "end": 138})
    assert (s, e) == (128, 128)


def test_version_correct_scenario_canonical_evidence():
    s = mod.rtc_version_correct(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    assert f["before"] == {"version": 1, "start": 129, "end": 141,
                           "paragraph_id": "p4", "paragraph_index": 3}
    assert f["current_version"] == 4 and f["edits_applied"] == 3
    assert f["total_shift"] == 23
    assert [t["th_ver_range"] for t in f["edit_trace"]] == [
        [141, 153], [147, 159], [152, 164]]
    assert f["after"]["start"] == 152 and f["after"]["end"] == 164
    assert f["after"]["paragraph_id"] == "p4"
    assert f["after"]["paragraph_index"] == 4
    assert f["after"]["status"] == "ok"
    assert f["after"]["recovery"] == "range-transform"
    assert f["quote_still_matches"] is True
    assert f["recovery_probe"] == {"recovered": True, "found_start": 187, "found_end": 202}
    legacy = s["legacy"]
    assert legacy["stored_paragraph_index"] == 3
    assert legacy["resolved_after_edits"]["paragraph_id"] == "p-ver-ins"
    assert legacy["drifted_to_unrelated_paragraph"] is True


def test_engine_edit_remaps_all_anchors_and_keeps_quotes():
    eng = mod.RtCommentEngine().load_canonical()
    r1 = eng.apply_edit({"op": "insert_paragraph", "before_paragraph": "p4",
                         "paragraph_id": "p-ver-ins", "text": "版本校正插入的段落说明"})
    assert r1["ok"] and eng.doc["version"] == 2
    r2 = eng.apply_edit({"op": "insert_text", "paragraph_id": "p2", "local": 8,
                          "text": "（跨段补充）"})
    assert r2["ok"] and eng.doc["version"] == 3
    r3 = eng.apply_edit({"op": "insert_text", "paragraph_id": "p4", "local": 13,
                          "text": "（修订版）"})
    assert r3["ok"] and eng.doc["version"] == 4
    anchor = eng.store.get("th-ver")["anchor"]
    assert (anchor["start"], anchor["end"]) == (152, 164)
    plain = mod.plain_text(eng.doc["paragraphs"])
    for h in eng.store.highlights():
        root = eng.store.get(h["thread_id"])
        a = root["anchor"]
        assert plain[a["start"]:a["end"]] == a["quote"], h["thread_id"]
        assert a["status"] == "ok"
    # 旧的纯序号锚点在新文档上解析到插入段。
    legacy = mod.LegacyVersionAnchor(3).resolve(eng.doc["paragraphs"])
    assert legacy["paragraph_id"] == "p-ver-ins"


# ---------------------------------------------------------------- 4. 删除按级联清理

def test_delete_cascade_scenario_canonical_evidence():
    s = mod.rtc_delete_cascade(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    assert f["delete_result"]["deleted_ids"] == [
        "th-del", "rc-del-r1", "rc-del-r2", "rc-del-r3"]
    assert f["delete_result"]["cascade"] is True
    assert all(v is False for v in f["presence_after"].values())
    assert f["root_ids_after"] == [
        "th-char", "th-multi-a", "th-multi-b", "th-ver", "th-hl", "th-follow"]
    assert "th-del" not in f["sidebar_ids_after"]
    assert "th-del" not in f["highlight_ids_after"]
    assert f["counters"] == {"comments_deleted": 4, "threads_deleted": 1,
                             "replies_cascaded": 3}
    ro = f["reply_only_delete"]
    assert ro["deleted_ids"] == ["rc-del-r2"]
    assert ro["thread_reply_ids"] == ["rc-del-r1", "rc-del-r3"]
    assert ro["root_present"] is True and ro["card_reply_count"] == 2
    legacy = s["legacy"]
    assert legacy["orphan_reply_ids"] == ["rc-del-r1", "rc-del-r2", "rc-del-r3"]
    assert legacy["orphan_count"] == 3


def test_store_cascade_and_missing_delete():
    store = mod.RtCommentStore()
    eng = mod.RtCommentEngine().load_canonical()
    res = eng.delete_comment("th-del")
    assert res["deleted_ids"] == ["th-del", "rc-del-r1", "rc-del-r2", "rc-del-r3"]
    assert eng.store.get("th-del") is None
    assert eng.store.reply_ids("th-del") == []
    assert [i["thread_id"] for i in eng.store.sidebar_items()] == [
        "th-char", "th-multi-a", "th-multi-b", "th-ver", "th-hl", "th-follow"]
    # 删单条回复不影响线程。
    eng2 = mod.RtCommentEngine().load_canonical()
    assert eng2.delete_comment("rc-del-r1")["deleted_ids"] == ["rc-del-r1"]
    assert eng2.store.get("th-del") is not None
    assert eng2.store.reply_ids("th-del") == ["rc-del-r2", "rc-del-r3"]
    # 不存在的 id 安全失败。
    miss = eng.delete_comment("nope")
    assert miss["ok"] is False and miss["reason"] == "comment-missing"


# ---------------------------------------------------------------- 5. 多条按位置排序

def test_multi_order_scenario_canonical_evidence():
    s = mod.rtc_multi_order(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    assert f["order_ids"] == CANONICAL_ORDER
    assert f["p3_pair"] == [
        {"thread_id": "th-multi-a", "start": 82, "author": "林晓"},
        {"thread_id": "th-multi-b", "start": 98, "author": "陈默"}]
    assert f["after_add"]["p3_ids"] == [
        "th-multi-a", "th-multi-b", "th-multi-c"]
    assert f["after_add"]["order_ids"] == [
        "th-char", "th-multi-a", "th-multi-b", "th-multi-c",
        "th-ver", "th-hl", "th-follow", "th-del"]
    assert f["after_add"]["new_anchor"]["start"] == 110
    assert f["after_add"]["new_anchor"]["end"] == 115
    assert f["tie_break_probe"] == ["c", "a", "b"]
    legacy = s["legacy"]
    assert legacy["shown_count"] == 1
    assert legacy["p3_cards_after_two_commenters"] == ["th-multi-b"]
    assert legacy["lost_ids"] == ["th-multi-a"]


def test_sort_threads_by_position_tie_break_and_engine_order():
    rows = mod.sort_threads_by_position([
        {"thread_id": "late", "start": 200, "created_seq": 1},
        {"thread_id": "same-b", "start": 100, "created_seq": 2},
        {"thread_id": "same-a", "start": 100, "created_seq": 1},
        {"thread_id": "early", "start": 10, "created_seq": 9},
    ])
    assert [r["thread_id"] for r in rows] == ["early", "same-a", "same-b", "late"]
    eng = mod.RtCommentEngine().load_canonical()
    starts = [i["start"] for i in eng.store.sidebar_items()]
    assert starts == sorted(starts)
    # 同段两人在侧栏都有卡片（旧实现的覆盖 bug 不复存在）。
    p3 = [i for i in eng.store.sidebar_items() if i["paragraph_id"] == "p3"]
    assert {i["thread_id"] for i in p3} == {"th-multi-a", "th-multi-b"}


# ---------------------------------------------------------------- 6. 侧栏按文档联动

def test_sidebar_follow_scenario_canonical_evidence():
    s = mod.rtc_sidebar_follow(1)
    assert s["fix_verified"] is True
    f = s["fixed"]
    assert f["layout"]["doc_height"] == 596
    assert f["anchor_y"] == {
        "th-char": 84, "th-multi-a": 160, "th-multi-b": 160, "th-ver": 236,
        "th-hl": 312, "th-follow": 388, "th-del": 388}
    assert [p["active_thread_id"] for p in f["scroll_probes"]] == [
        "th-char", "th-hl", "th-follow"]
    assert all(p["ok"] for p in f["scroll_probes"])
    assert all(r["roundtrip_ok"] for r in f["click_roundtrips"])
    assert [r["scroll_target"] for r in f["click_roundtrips"]] == [36, 264, 340]
    cm = f["clamp_max_probe"]
    assert cm["raw_target"] == 340 and cm["scroll_y_target"] == 36
    assert cm["clamped"] is True and cm["clamp_edge"] == "max"
    cz = f["clamp_zero_probe"]
    assert cz["raw_target"] == -36 and cz["scroll_y_target"] == 0
    assert cz["clamp_edge"] == "zero"
    assert f["top_view_active"] == "th-char"
    assert s["legacy"]["click_result"]["linked"] is False


def test_scroll_spy_reading_line_and_click_roundtrip():
    eng = mod.RtCommentEngine().load_canonical()
    layout = eng.layout()
    marks = eng.anchor_marks()
    spy = mod.scroll_spy(layout, marks, 36, 180)
    assert spy["active_thread_id"] == "th-char"
    spy = mod.scroll_spy(layout, marks, 264, 180)
    assert spy["active_thread_id"] == "th-hl"
    spy = mod.scroll_spy(layout, marks, 340, 180)
    assert spy["active_thread_id"] == "th-follow"
    # 点击卡片 -> 滚动目标 -> 再次 spy 激活同一张卡片。
    for tid, target in [("th-char", 36), ("th-hl", 264), ("th-follow", 340)]:
        e = mod.RtCommentEngine().load_canonical()
        click = e.click_thread(tid, viewport_h=180, desired_top=48)
        assert click["ok"] and click["scroll_y_target"] == target
        view = e.sync_scroll(target, 180)
        assert view["active_thread_id"] == tid
        card = next(i for i in view["items"] if i["thread_id"] == tid)
        assert card["active"] is True


def test_sidebar_view_order_and_visibility():
    eng = mod.RtCommentEngine().load_canonical()
    view = eng.sidebar_view(0, 600)
    assert [i["thread_id"] for i in view["items"]] == CANONICAL_ORDER
    assert all(i["visible"] and i["anchor_y"] is not None for i in view["items"])
    assert view["active_thread_id"] == "th-char"


# ---------------------------------------------------------------- 生命周期流水线

def test_load_bundle():
    r = mod.load_rtcomment(1)
    assert r["ok"] is True
    assert r["event_count"] == 25
    assert r["file_count"] == 6
    assert [f["name"] for f in r["files"]] == [
        "document.json", "comments.json", "anchors.json",
        "versions.jsonl", "sidebar.json", "manifest.json"]
    assert all(r["config"][key] for key in mod.PIPELINE_CONFIG)
    assert len(r["replay_hash"]) == 64


def test_build_bundle_aggregates_six_requirements():
    r = mod.build_rtcomment(1)
    assert r["pipeline_ok"] is True
    assert r["all_requirements_met"] is True
    assert r["summary"]["requirements_met"] == 6
    assert r["summary"]["canonical_events"] == 25
    assert r["summary"]["comments"] == 10
    assert r["summary"]["threads"] == 7
    assert r["summary"]["replies"] == 3
    assert r["summary"]["paragraphs"] == 9
    assert r["summary"]["anchors"] == 7
    assert r["summary"]["edits_applied"] == 3
    assert r["summary"]["anchors_remapped"] == 24
    assert {item["id"] for item in r["requirements"]} == set(mod.REQUIREMENT_IDS)


def test_render_bundle_html_evidence():
    r = mod.render_rtcomment(1)
    assert r["comment_count"] == 10
    assert r["thread_count"] == 7
    assert r["reply_count"] == 3
    assert r["paragraph_count"] == 9
    assert r["highlight_count"] == 7
    assert r["all_key_evidence"] is True
    assert all(r["contains_key_evidence"].values())
    assert r["sidebar_order"] == [
        "th-char", "th-replay-char", "th-multi-a", "th-multi-b",
        "th-ver", "th-hl", "th-follow"]
    html = r["html"]
    assert 'id="doc-p2"' in html and 'data-paragraph-id="p2"' in html
    # 回放第 7 步在 p2 局部 8 处插入 6 字，th-char 的局部区间由 [8,24) 校正为 [14,30)。
    assert ('id="rtc-mark-th-char" data-thread-id="th-char" '
            'data-start="14" data-end="30"') in html
    assert 'id="rtc-mark-th-multi-a"' in html
    assert 'id="rtc-mark-th-multi-b"' in html
    assert 'id="rtc-mark-th-ver"' in html
    assert 'id="rtc-mark-th-hl"' in html
    assert 'id="rtc-mark-th-follow"' in html
    assert 'id="rtc-mark-th-replay-char"' in html
    assert 'id="rtc-card-th-multi-b"' in html and 'data-position="104"' in html
    # 注：th-multi-b 在 v1 夹具中的位置是 98；回放第 7 步在 p2 插入 6 字，
    # 版本校正后其全局起点漂移到 104（局部区间仍为 [16,27)）。
    assert 'id="rtc-reply-rc-hl-r1"' in html
    assert 'id="rtc-reply-rc-ma-r1"' in html
    assert "同段多人批注的第一条回复" in html
    # 级联删除的线程/回复不得出现在最终渲染中。
    assert "rtc-card-th-del" not in html
    assert "rtc-reply-rc-del-r1" not in html
    assert "回放追加的第三条回复" not in html


def test_validate_bundle_and_bad_probes():
    r = mod.validate_rtcomment(1)
    assert r["valid_document"] is True
    assert r["bad_probe_count"] == 5
    assert r["bad_documents_rejected"] is True
    assert all(p["rejected"] for p in r["probes"])
    assert [p["name"] for p in r["probes"]] == [
        "document-paragraphs-not-list",
        "comment-missing-id",
        "duplicate-comment-id",
        "reply-parent-id-missing",
        "anchor-range-out-of-bounds",
    ]


def test_metrics_counters_are_stable_and_truthful():
    r = mod.metrics_rtcomment(1)
    assert r["counters"] == {
        "events": 25,
        "annotations_added": 1,
        "comments_added": 3,
        "replies_added": 2,
        "comments_deleted": 5,
        "threads_deleted": 1,
        "replies_cascaded": 3,
        "edits_applied": 3,
        "anchors_remapped": 24,
        "anchors_recovered_quote": 0,
        "anchors_lost": 0,
        "char_range_probes": 1,
        "highlight_probes": 2,
        "version_probes": 1,
        "order_probes": 1,
        "sidebar_syncs": 2,
        "sidebar_clicks": 2,
        "render_probes": 2,
        "validation_runs": 1,
    }
    assert r["counts"] == {"paragraphs": 9, "comments": 10, "threads": 7,
                           "replies": 3, "anchors": 7}


def test_audit_nine_stages():
    r = mod.audit_rtcomment(1)
    assert r["passed"] is True
    assert r["stage_count"] == 9
    assert r["stages"] == mod.PIPELINE_STAGES
    assert [e["stage"] for e in r["events"]] == mod.PIPELINE_STAGES
    assert all(e["ok"] for e in r["events"])


def test_fallback_probes_and_error_state():
    r = mod.fallback_rtcomment(1)
    assert r["all_safe"] is True
    assert r["probes_ok"] == r["probes_total"] == 17
    err = mod.fallback_rtcomment({"error": "网络断了"})
    assert err["fallback_state"]["user_can_retry"] is True
    assert err["fallback_state"]["retry_button"] == "重试"
    assert err["fallback_state"]["message"] == "网络断了"


def test_determinism_cross_call_hash():
    d1 = mod.determinism_rtcomment(1)
    d2 = mod.determinism_rtcomment(1)
    assert d1["deterministic"] is True
    assert len(d1["hash"]) == 64
    assert d1["hashes"][0] == d1["hashes"][1]
    assert d1["hash"] == d2["hash"]
    assert d1["hash"] == mod.replay_rtcomment(1)["hash"]


def test_replay_canonical_script():
    r = mod.replay_rtcomment(1)
    assert r["events"] == 25
    assert r["transitions"] == 25
    assert all(t["ok"] for t in r["transition_records"])
    assert r["all_requirements_met"] is True
    assert r["validation_valid"] is True
    f = r["final"]
    assert f["doc_version"] == 4
    assert f["sidebar_order"] == [
        "th-char", "th-replay-char", "th-multi-a", "th-multi-b",
        "th-ver", "th-hl", "th-follow"]
    assert f["th_hl_reply_ids"] == ["rc-hl-r1", "rc-hl-r2"]
    assert f["th_ma_reply_ids"] == ["rc-ma-r1"]
    assert f["th_del_exists"] is False
    assert f["th_replay_char_exists"] is True
    assert all(v == "ok" for v in f["anchor_statuses"].values())
    assert r["counts"] == {"paragraphs": 9, "comments": 10, "threads": 7,
                           "replies": 3, "anchors": 7}
    assert len(r["hash"]) == 64
    assert 'id="rtc-mark-th-hl"' in r["rendered"]
    assert "同段多人批注的第一条回复" in r["rendered"]


def test_replay_custom_and_junk_scripts():
    custom = mod.replay_rtcomment([
        {"op": "init"}, {"op": "add_comment", "text": "自定义评论hello"}])
    assert custom["events"] == 2 and custom["transitions"] == 2
    assert "hello" in custom["rendered"]
    junk = mod.replay_rtcomment([{"type": "weird"}, "junk", None, 123])
    assert junk["events"] == 4 and junk["transitions"] == 4
    assert any(not t["ok"] for t in junk["transition_records"])
    assert isinstance(junk["transition_records"][1]["ok"], bool)


def test_replay_garbage_script_inputs_never_raise():
    for script in [None, 1, "x", {"op": "init"}, object()]:
        r = mod.replay_rtcomment(script)
        assert isinstance(r, dict) and r["transitions"] >= 0
        json.dumps(r, ensure_ascii=False, default=str)
