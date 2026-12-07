# pairwise-richtext-comment-annotate

## 领域

应用开发

## 主题

富文本评论与批注锚点

## 说明

锚点按字符区间、高亮按线程、删除按级联。

## 目录

- `fullstack/__init__.py`
- `fullstack/rtcomment.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_rtcomment.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
