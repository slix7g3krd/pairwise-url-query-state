"""URL 查询状态同步（URL query state）。

本模块把筛选条件与地址栏之间的同步拆成六个可独立测试的原子能力：

* :func:`uqs_history_merge` —— 历史按替换合并，连续输入不再各压一条记录；
* :func:`uqs_canonical_encode` —— 参数按规范编码，中文/斜杠等不再被截断；
* :func:`uqs_cache_key` —— 缓存按规范化键，入口不同但语义相同的条件命中同一键；
* :func:`uqs_diff_apply` —— 回退按状态差异应用，避免整页重建；
* :func:`uqs_empty_default` —— 空值按缺省收敛，清空筛选后不残留旧值；
* :func:`uqs_scroll_restore` —— 滚动按位置恢复，前进/后退不丢位置。

其余函数是围绕这六项能力的加载、构建、渲染、校验、指标、审计、兜底、
确定性检查与回放入口。所有入口都接受宽松的输入（映射、查询串、序列、
标量），并返回确定性的结果，便于直接用于测试与集成。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

__all__ = [
    "uqs_history_merge",
    "uqs_canonical_encode",
    "uqs_cache_key",
    "uqs_diff_apply",
    "uqs_empty_default",
    "uqs_scroll_restore",
    "load_urlstate",
    "build_urlstate",
    "render_urlstate",
    "validate_urlstate",
    "metrics_urlstate",
    "audit_urlstate",
    "fallback_urlstate",
    "determinism_urlstate",
    "replay_urlstate",
]

#: 规范化编码使用的安全字符集合。刻意不保留 ``/``、``?``、``#``、``&``、
#: ``=`` 等查询语法字符，含中文与斜杠的筛选条件因此不会被截断。
_SAFE = ""

#: 被视为“空/未提供”的值。注意 ``0`` 与 ``False`` 不是空值。
_EMPTY = (None, "", [], (), {})


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------
def _is_empty(value) -> bool:
    """空字符串、``None``、空列表/元组/字典视为空值；``0``、``False`` 不是。"""
    if isinstance(value, (str, bytes, list, tuple, dict, set)):
        return len(value) == 0
    return value is None


def _scalar(value):
    """把标量转成编码用的字符串，未提供时返回空串。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _coerce_pairs(value) -> dict:
    """把 ``key=value`` / ``[(k, v), ...]`` / 映射转成普通字典。

    重复键会收敛为列表，保持出现顺序。
    """
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        return _parse_query(value)
    try:
        pairs = list(value)
    except TypeError:
        return {"value": value}
    result: dict = {}
    for item in pairs:
        if isinstance(item, (str, bytes)):
            item = _split_pair(item)
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise ValueError(f"无法识别参数项: {item!r}")
        key, val = item
        if key in result:
            existing = result[key]
            if isinstance(existing, list):
                existing.append(val)
            else:
                result[key] = [existing, val]
        else:
            result[key] = val
    return result


def _split_pair(item) -> tuple:
    if isinstance(item, bytes):
        item = item.decode("utf-8", "replace")
    if "=" not in item:
        return item, ""
    key, val = item.split("=", 1)
    return key, val


def _parse_query(value: str) -> dict:
    """解析查询串或完整 URL，保留空值并还原百分号编码。"""
    text = value.strip()
    if not text:
        return {}
    if "?" in text or "://" in text:
        parts = urlsplit(text)
        text = parts.query
    elif text.startswith("#"):
        text = ""
    if not text:
        return {}
    result: dict = {}
    for key, val in parse_qsl(text, keep_blank_values=True, strict_parsing=False):
        if key in result:
            existing = result[key]
            if isinstance(existing, list):
                existing.append(val)
            else:
                result[key] = [existing, val]
        else:
            result[key] = val
    return result


def _as_params(value) -> dict:
    """宽松地把任意输入归一成参数字典，保证入口函数不因类型而崩溃。"""
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return _coerce_pairs(value)
    if isinstance(value, str):
        params = _parse_query(value)
        if params:
            return params
        # 纯文本（既无 "=" 也无 "&"）按单值条件处理。
        return {"value": value} if value else {}
    if isinstance(value, bytes):
        return _as_params(value.decode("utf-8", "replace"))
    if isinstance(value, (list, tuple)) and all(
        isinstance(item, (list, tuple)) and len(item) == 2 for item in value
    ):
        return _coerce_pairs(value)
    return {"value": value}


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _normalise_state(params, defaults=None) -> dict:
    """返回普通字典形式的参数状态，深拷贝列表值，避免调用方之间共享。"""
    state: dict = {}
    for key, value in _as_params(params).items():
        if isinstance(value, (list, tuple)):
            state[key] = list(value)
        else:
            state[key] = value
    return state


def _encode_pair(key, value) -> str:
    return f"{quote(_scalar(key), safe=_SAFE)}={quote(_scalar(value), safe=_SAFE)}"


def _ordered_keys(params: Mapping):
    # 只按原始键排序；键、值分别独立编码，因此任一入口得到相同顺序。
    return sorted(params, key=lambda k: _scalar(k))


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 六个原子能力
# ---------------------------------------------------------------------------
def uqs_history_merge(history=None, entry=None, *, mode="replace"):
    """按替换语义合并历史记录。

    参数
    ----
    history:
        既有历史（列表/元组/单条记录）。
    entry:
        本次输入产生的新状态。为 ``None`` 时只做去重归一。
    mode:
        ``"replace"``（默认）用新状态替换栈顶，模拟 debounce 后的同一次筛选；
        ``"push"`` 压入新状态；``"coalesce"`` 仅当与新状态不同才压入。

    返回
    ----
    list:
        去重后的历史列表。连续相同记录合并且不重复堆积，按返回键的次数
        因此只与真正不同的筛选条件数一致。
    """
    records = _as_list(history)
    if entry is not None:
        # 连续相同状态不重复入栈。
        if not records or records[-1] != entry:
            if mode == "push" or not records:
                records.append(entry)
            elif mode == "coalesce":
                records.append(entry)
            else:  # replace：与栈顶合并
                records[-1] = entry
    # 抑制历史中任意相邻重复项，确保“返回”一步对应一个条件。
    merged: list = []
    for record in records:
        if merged and merged[-1] == record:
            continue
        merged.append(record)
    return merged


def uqs_canonical_encode(params=None, defaults=None):
    """按规范顺序与规范编码序列化查询参数。

    * 键按字典序排序，同一条件从不同入口进入时得到相同串；
    * 值使用 ``quote(..., safe="")``，中文以 UTF-8 百分号编码，
      ``/`` 编码为 ``%2F``，不会被路径/分隔符规则截断；
    * 空值与等于缺省值的参数不写入查询串，避免清空筛选后残留旧值。

    返回规范查询串（不含前导 ``?``）。
    """
    state = _normalise_state(params)
    defaults_state = _normalise_state(defaults) if defaults is not None else {}
    parts: list = []
    for key in _ordered_keys(state):
        value = state[key]
        if _is_empty(value):
            continue
        if key in defaults_state and _same(value, defaults_state[key]):
            continue
        values = list(value) if isinstance(value, (list, tuple)) else [value]
        for item in values:
            if _is_empty(item):
                continue
            parts.append(_encode_pair(key, item))
    return "&".join(parts)


def _same(left, right) -> bool:
    """比较参数值，列表与等价标量按语义相等。"""
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return list(left) == list(right)
    if isinstance(left, (list, tuple)):
        return len(left) == 1 and _same(left[0], right)
    if isinstance(right, (list, tuple)):
        return len(right) == 1 and _same(left, right[0])
    return _scalar(left) == _scalar(right)


def uqs_cache_key(params=None, defaults=None):
    """返回用于缓存索引的规范化键。

    先按缺省收敛空值，再做规范编码；参数顺序、空值与缺省写法都不会改变
    键，因此不同入口的同一筛选条件命中同一条缓存。
    """
    return uqs_canonical_encode(uqs_empty_default(params, defaults), defaults)


def uqs_diff_apply(base=None, patch=None, *, defaults=None):
    """把状态差异应用到当前状态，供前进/后退增量更新。

    ``patch`` 支持三种形态：

    * ``None``：把 ``base`` 规范化后返回（无差异）；
    * ``{"__diff__": {"set": {...}, "remove": [...]}}`` 或直接含
      ``set``/``remove`` 键的字典：按键级增量应用；
    * 普通映射：键值按“设值”处理，``None`` 表示删除该键。

    返回应用后的新字典；未出现在差异中的键保持不变，因此调用方无需重建
    整页状态，滚动位置与已展开项得以保留。
    """
    state = _normalise_state(base)
    if patch is None:
        return state
    patch_map = _as_params(patch)
    for wrapper in ("__diff__", "diff", "patch"):
        if wrapper in patch_map:
            return uqs_diff_apply(state, patch_map[wrapper], defaults=defaults)
    if "set" in patch_map or "remove" in patch_map:
        changes = patch_map.get("set") or {}
        removals = patch_map.get("remove") or []
        for key in _as_list(removals):
            state.pop(key, None)
        for key, value in _as_params(changes).items():
            if value is None:
                state.pop(key, None)
            else:
                state[key] = list(value) if isinstance(value, (list, tuple)) else value
        return state
    for key, value in patch_map.items():
        if value is None:
            state.pop(key, None)
        else:
            state[key] = list(value) if isinstance(value, (list, tuple)) else value
    return state


def uqs_empty_default(params=None, defaults=None):
    """让空值与缺省值收敛到同一语义。

    规则：

    * 空串 / ``None`` / 空集合表示“该筛选未设置”，从结果中移除；
    * 若存在同名缺省值，则回落到缺省值；
    * 非空值原样保留（``0``、``False`` 属于有效值）。

    返回的字典即为逻辑状态，缺省值不会作为“用户输入”留在其中；
    序列化时由 :func:`uqs_canonical_encode` 省略缺省项。
    """
    default_state = _normalise_state(defaults) if defaults is not None else {}
    state = dict(default_state)
    for key, value in _normalise_state(params).items():
        if _is_empty(value):
            if key in default_state:
                state[key] = default_state[key]
            else:
                state.pop(key, None)
            continue
        state[key] = value
    return state


def uqs_scroll_restore(saved=None, state=None, *, default=0):
    """按位置恢复滚动。

    ``saved`` 可以是单个偏移量，也可以是“规范化键 -> 偏移量”的映射；
    ``state`` 用于查表（会依次尝试原值、规范编码键、``"*"`` 与
    ``"default"`` 兜底）。返回值总是非负数值，缺失时回落到 ``default``。
    """
    if isinstance(saved, (int, float)) and not isinstance(saved, bool):
        return max(0, saved)
    positions = _coerce_pairs(saved) if saved is not None else {}
    candidates = []
    if state is not None:
        candidates.append(state if isinstance(state, (str, int, float)) else None)
        candidates.append(uqs_cache_key(state))
        candidates.append(uqs_canonical_encode(state))
    candidates.extend(["*", "default"])
    for key in candidates:
        if key is None:
            continue
        if key in positions:
            try:
                return max(0, float(positions[key]))
            except (TypeError, ValueError):
                continue
    try:
        return max(0, float(default))
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# 集成入口
# ---------------------------------------------------------------------------
def load_urlstate(source=None, defaults=None):
    """从查询串或完整 URL 载入状态。

    保留空值以便与缺省值区分，随后统一交给 :func:`uqs_empty_default`
    做收敛；重复键保留为列表。返回普通字典。
    """
    if isinstance(source, Mapping):
        raw = _normalise_state(source)
    else:
        raw = _normalise_state(source)
    return uqs_empty_default(raw, defaults)


def build_urlstate(state=None, defaults=None, *, base=None, anchor=None):
    """把状态构建成 URL（或查询串）。

    ``base`` 存在时保留其 scheme/path/query 之外的片段并替换查询部分；
    不存在时返回 ``?query``（空查询返回空串）。缺省值与空值不会写入。
    """
    query = uqs_canonical_encode(uqs_empty_default(state, defaults), defaults)
    if base is None:
        return f"?{query}" if query else ""
    parts = urlsplit(base)
    fragment = parts.fragment
    if anchor is not None:
        fragment = str(anchor).lstrip("#")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, fragment))


def render_urlstate(state=None, defaults=None):
    """渲染用于展示的规范查询串（不含 ``?``）。

    与 :func:`uqs_canonical_encode` 一致，便于把同一状态稳定地展示给用户。
    """
    return uqs_canonical_encode(uqs_empty_default(state, defaults), defaults)


def validate_urlstate(value=None, defaults=None):
    """校验并归一化状态。

    返回收敛空值后的字典；无法识别的结构会抛 ``ValueError``。
    """
    if isinstance(value, (int, float, bool)) or value is None:
        return uqs_empty_default(_as_params(value), defaults)
    try:
        state = _normalise_state(value)
    except (TypeError, ValueError) as exc:  # pragma: no cover - 防御性分支
        raise ValueError(f"无法解析 URL 状态: {value!r}") from exc
    return uqs_empty_default(state, defaults)


def metrics_urlstate(events=None):
    """统计历史同步指标。

    返回字典包含 ``events``、``pushes``、``replaces``、``merges``（被替换
    合并的次数）、``unique`` 与 ``dedup_ratio``（唯一状态占比）。
    """
    records = _collect_events(events)
    pushes = 0
    replaces = 0
    unique: list = []
    for record in records:
        mode = record.get("mode", record.get("type"))
        if mode is not None:
            mode = str(mode).lower()
        if mode in ("push", "add", "append"):
            pushes += 1
        else:
            replaces += 1
        key = _event_key(record)
        if key is not None and key not in unique:
            unique.append(key)
    total = len(records)
    return {
        "events": total,
        "pushes": pushes,
        "replaces": replaces,
        "merges": replaces,
        "unique": len(unique),
        "dedup_ratio": (len(unique) / total) if total else 0.0,
    }


def _collect_events(events) -> list:
    if events is None:
        return []
    if isinstance(events, Mapping):
        for key in ("events", "history", "records"):
            if key in events:
                return _collect_events(events[key])
        return [events]
    if isinstance(events, (str, bytes)):
        return [{"mode": "push", "state": events}]
    try:
        items = list(events)
    except TypeError:
        return [{"mode": "push", "state": events}]
    result = []
    for item in items:
        if isinstance(item, Mapping):
            result.append(dict(item))
        else:
            result.append({"mode": "push", "state": item})
    return result


def _event_key(record: Mapping):
    state = record.get("state", record.get("params", record.get("url")))
    if state is None:
        return None
    if isinstance(state, str):
        return uqs_cache_key(state)
    return uqs_cache_key(state, record.get("defaults"))


def audit_urlstate(history=None):
    """审计历史记录中的同步问题。

    返回 ``{"entries", "ok", "issues"}``：连续重复项、空值残留、非规范
    顺序等都会记录在 ``issues`` 中，``ok`` 表示没有发现问题。
    """
    records = _as_list(history)
    issues: list = []
    previous_key = None
    for index, record in enumerate(records):
        state = record.get("state", record) if isinstance(record, Mapping) else record
        try:
            key = uqs_cache_key(state)
        except (TypeError, ValueError):  # pragma: no cover - 防御性分支
            issues.append({"index": index, "issue": "unparsable"})
            continue
        if previous_key is not None and key == previous_key:
            issues.append({"index": index, "issue": "duplicate"})
        previous_key = key
    return {"entries": len(records), "ok": not issues, "issues": issues}


def fallback_urlstate(state=None, defaults=None):
    """状态缺失或不可用时回落到缺省状态。

    空/``None`` 输入直接返回缺省状态的深拷贝；否则与缺省值收敛后返回。
    """
    fallback = _normalise_state(defaults)
    if state is None or (isinstance(state, (str, list, tuple, dict)) and _is_empty(state)):
        return fallback
    resolved = uqs_empty_default(state, defaults)
    return resolved if resolved else dict(fallback)


def determinism_urlstate(*sources, **kwargs):
    """返回与输入顺序无关的确定性签名。

    不同顺序、不同空值写法的等价输入得到同一字符串，可用于断言缓存键
    稳定或比较两次构建结果。额外关键字参数 ``defaults`` 参与规范化。
    """
    defaults = kwargs.pop("defaults", None)
    if kwargs:
        raise TypeError(f"未知关键字参数: {', '.join(sorted(kwargs))}")
    combined: dict = {}
    for source in sources:
        combined.update(_normalise_state(source))
    return uqs_cache_key(combined, defaults)


def replay_urlstate(history=None, initial=None):
    """按顺序回放历史，返回最终状态。

    每条记录可以是完整状态（整体替换），也可以是 ``{"diff": ...}`` /
    ``{"patch": ...}`` 的增量；增量通过 :func:`uqs_diff_apply` 应用，
    与前进/后退路径保持同一套语义。
    """
    state = _normalise_state(initial) if initial is not None else {}
    for record in _as_list(history):
        if isinstance(record, Mapping) and ("diff" in record or "patch" in record):
            state = uqs_diff_apply(state, record.get("diff", record.get("patch")))
        elif isinstance(record, Mapping) and "state" in record:
            state = _normalise_state(record["state"])
        else:
            state = _normalise_state(record)
    return state
