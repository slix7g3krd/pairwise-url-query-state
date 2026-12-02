# pairwise-url-query-state

## 领域

应用开发

## 主题

URL 查询状态同步

## 说明

历史按替换合并、参数按规范编码、缓存按规范化键。

## 目录

- `fullstack/__init__.py`
- `fullstack/urlstate.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_urlstate.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
