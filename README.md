# pairwise-richtext-comment-annotate

## 领域

应用开发

## 主题

富文本评论与批注锚点

## 六条故障 → 六条修复（全部实现在 `fullstack/rtcomment.py`，纯标准库）

题面现象与入口一一对应；每个场景入口都返回 `ok / fix_verified / requirement_id /
fixed（确定性证据）/ legacy（旧实现对照）/ checks` 报告，全部检查通过：

1. **锚点按字符区间**（`rtc_char_range`）：选中一句话时锚点保存为文档全局字符
   半开区间 `[start, end)`，并映射到段落 id + 段落内局部偏移 + 原文引用。
   canonical 夹具中选中 p2 的“右侧栏都会生成一条对应的评论卡片”得到
   `local=[8,24)`、全局 `[52,68)`、长度 16，区间原文逐字一致；旧
   `LegacyCharRangeMapper` 按被包装节点带偏的块下标定位并吸附段尾，落到上一段
   p1 末尾 `[43,43)` 的零宽位置——即“评论定位到了上一段末尾”。
2. **高亮按线程保留**（`rtc_thread_highlight`）：高亮层是根评论（线程）字符锚点
   的派生视图，按 `thread_id` 键控，每个根线程恰好一条；`add_reply` 只向线程追加
   评论，回复前后整层高亮的 canonical JSON 逐字节不变（th-hl 恒为 `[164,179)`，
   4 条回复有序）。旧 `LegacyHighlightStore.add_reply` 直接 `clear()` 整层，
   回复后高亮 1→0——即“别人回复后原评论高亮范围消失”。
3. **漂移按版本校正**（`rtc_version_correct`）：锚点携带 `base_version`；文档每次
   编辑版本 +1，区间按插入/删除变换逐版重映射（插入点边界约定、删除坍缩规则），
   再用原文引用复核，失配时 `recover_anchor_quote` 全文字符串搜索恢复。canonical
   实验：插入新段落 `p-ver-ins`（+12）、p2 插入 6 字（+6）、p4 锚点前插入 5 字
   （+5），th-ver 轨迹 `[129,141]→[141,153]→[147,159]→[152,164]`（位移 +23），
   仍精确指向 p4 同一句；旧 `LegacyVersionAnchor` 只存段落序号 3，插入段落后
   解析到无关的新段落 `p-ver-ins`——即“锚点漂移到无关段落”。
4. **删除按级联清理**（`rtc_delete_cascade`）：删除根线程按 `root_id` 归组 +
   `parent_id` 闭包删除整棵子树，存储 / 侧栏 / 高亮 / HTML 渲染同步移除。删除
   `th-del` 精确删除 `th-del + rc-del-r1/r2/r3` 共 4 条（计数
   comments_deleted=4、threads_deleted=1、replies_cascaded=3）；删除单条回复
   `rc-del-r2` 只删自身，根与其余回复保留。旧 `LegacyDeleteBoard` 只删根卡片，
   3 张回复卡片残留在侧栏（孤儿数 3）——即“删除评论后回复还留在侧栏”。
5. **多条按位置排序**（`rtc_multi_order`）：侧栏是线程的有序派生视图，按锚点
   全局起始字符升序，同位置以 `created_seq`、`id` 兜底。canonical 7 线程顺序为
   `th-char(52) < th-multi-a(82) < th-multi-b(98) < th-ver(129) < th-hl(164)
   < th-follow(191) < th-del(211)`；同段 p3 的林晓/陈默两条（82/98）都保留；
   新增同段尾句 `th-multi-c` 锚点 `[110,115)` 后正确穿插。旧 `LegacySidebarIndex`
   以 `paragraph_id` 为键，同段第二条覆盖第一条，侧栏只剩 `th-multi-b`。
6. **侧栏按文档联动**（`rtc_sidebar_follow`）：确定性块布局（每行 28 全角字符、
   行高 24、段内边距 8、段间距 12，canonical 文档高 596px）把字符局部偏移换算为
   锚点纵坐标（char=84、hl=312、follow=388）；滚动以 `scroll_y+48` 阅读线做
   scroll-spy（滚动 36/264/340 分别激活 th-char/th-hl/th-follow），点击卡片按
   `anchor_y - desired_top` 计算滚动目标并钳制到 `[0, doc_height-viewport_h]`
   （闭环目标 36/264/340；含 max/zero 钳制与残余报告）。旧
   `LegacySidebarFollow` 点击不产生滚动目标、激活永远停在第一张。

除六个场景入口外，还实现 9 个生命周期入口：
`load_rtcomment / build_rtcomment / render_rtcomment / validate_rtcomment /
metrics_rtcomment / audit_rtcomment / fallback_rtcomment /
determinism_rtcomment / replay_rtcomment`，以及可直接驱动的
`RtCommentEngine`、`RtCommentStore`、字符区间/版本变换/布局联动纯函数、
HTML 渲染与校验、`run_module_selftest()`。

## 目录

- `fullstack/__init__.py`
- `fullstack/rtcomment.py`：完整确定性实现（15 个契约入口 + 引擎/存储/几何/渲染/自检，纯标准库）
- `tests/test_rtcomment.py`：仓库自带 15 个参数化契约用例（`fn(1)` 非空）
- `tests/test_rtcomment_behavior.py`：58 个行为断言（六修复精确不变量 + 流水线 + 性质检查）
- `conftest.py`：把仓库根目录加入 `sys.path`
- `/home/zhangfeng/feedback/rtcomment_selfcheck/behavior_check.py`：
  仓库外独立自检（90 项检查，纯标准库，`python3 -I` 可运行）

## 运行

```bash
python -m pytest -q                         # 73 passed（15 契约 + 58 行为）
python3 -I fullstack/rtcomment.py          # 模块内置自检：MODULE SELFTEST ALL PASS，退出码 0
python3 -I /home/zhangfeng/feedback/rtcomment_selfcheck/behavior_check.py
# 结尾 PASS=90 FAIL=0 / ALL PASS，退出码 0
```

所有公开入口对任意垃圾参数（无参 / None / 垃圾 dict / 字符串 / 列表 /
`object()`）都返回 JSON 安全的 `ok` dict，绝不抛异常；`fn(1)` 均返回
`ok is True`，六个场景 `fix_verified is True`。canonical 25 步回放
（`CANONICAL_SCRIPT`）每一步 transition 均 ok，跨调用 SHA-256 哈希一致。
