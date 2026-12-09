#!/usr/bin/env python3
"""TermGrid .tg 文件的校验与编辑工具（零依赖，仅 Python 3.8+）。

规则镜像自 aione-termgrid 的 src/shared/schema.ts（zod）与 SettingsPanel.tsx 的布局语义。
输出与扩展一致：YAML、2 空格缩进、键按字母序排序。

子命令：
  validate FILE                      校验（退出码 0=通过，1=有错误）
  show FILE                          打印网格预览
  new FILE --name N --rows R --cols C [--force]
  set-cell FILE (--id ID | --pos R,C | --index N) [字段选项...]
  add-cell FILE [字段选项...]        填入第一个空占位格，没有则新增一行
  remove-cell FILE (--id|--pos|--index)   清空为占位格（网格是矩形，不能真正删除某格）
  resize FILE --rows R --cols C      调整行列，按空间位置保留已有格子
  merge FILE --from R,C --to R,C     合并同一行或同一列的连续格子
  unmerge FILE --id MERGED_ID
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile

# ----------------------------------------------------------------------------
# 常量（对应 schema.ts / outputLineBuffer.ts）
# ----------------------------------------------------------------------------
ID_RE = re.compile(r"^[a-z0-9-]+$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
PLACEHOLDER_TITLE_RE = re.compile(r"^Terminal \d+$")
MIN_OUTPUT, MAX_OUTPUT, DEFAULT_OUTPUT = 100, 100000, 5000
TOP_KEYS = {"name", "layout", "cells", "mergedCells", "language", "initialDelay", "maxOutputLines"}
CELL_KEYS = {"id", "title", "borderColor", "cwd", "command", "env", "envFiles", "order", "delay", "colSpan", "rowSpan"}
LAYOUT_KEYS = {"rows", "cols", "colWidths", "rowHeights"}
MERGED_KEYS = {"id", "startRow", "startCol", "endRow", "endCol"}
COMMAND_KEYS = {"win32", "darwin", "linux", "default"}


class TgError(Exception):
    pass


# ----------------------------------------------------------------------------
# 最小 YAML 解析器（覆盖扩展写出的块风格 YAML；复杂 YAML 请先装 PyYAML）
# ----------------------------------------------------------------------------
def _strip_comment(s: str) -> str:
    quote = None
    for i, ch in enumerate(s):
        if quote:
            if ch == "\\" and quote == '"':
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def _split_top(s: str, sep: str = ","):
    parts, depth, quote, cur = [], 0, None, ""
    for ch in s:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            cur += ch
        elif ch in "[{":
            depth += 1
            cur += ch
        elif ch in "]}":
            depth -= 1
            cur += ch
        elif ch == sep and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur)
    return parts


def _scalar(s: str):
    s = s.strip()
    if s == "" or s in ("null", "~", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if s[0] == '"':
        if s[-1] != '"' or len(s) < 2:
            raise TgError(f"未闭合的双引号字符串: {s}")
        return json.loads(s)
    if s[0] == "'":
        if s[-1] != "'" or len(s) < 2:
            raise TgError(f"未闭合的单引号字符串: {s}")
        return s[1:-1].replace("''", "'")
    if s[0] == "[":
        return [_scalar(p) for p in _split_top(s[1:-1])]
    if s[0] == "{":
        out = {}
        for p in _split_top(s[1:-1]):
            k, _, v = p.partition(":")
            out[_scalar(k)] = _scalar(v)
        return out
    if s[0] in "|>&*!":
        raise TgError(f"不支持的 YAML 语法: {s}（请安装 PyYAML 或手工编辑）")
    if re.fullmatch(r"[-+]?\d+", s):
        return int(s)
    if re.fullmatch(r"[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", s):
        return float(s)
    return s


def _split_key(text: str):
    if text[0] in "\"'":
        q = text[0]
        end = text.index(q, 1)
        key, rest = text[1:end], text[end + 1:]
        if not rest.startswith(":"):
            raise TgError(f"无法解析映射项: {text}")
        return key, rest[1:].strip()
    m = re.match(r"^([^:]+?):(?:\s+(.*))?$", text)
    if not m:
        raise TgError(f"无法解析映射项: {text}")
    return m.group(1).strip(), (m.group(2) or "").strip()


def parse_yaml(text: str):
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except ImportError:
        pass
    lines = []
    for raw in text.splitlines():
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise TgError("YAML 缩进不能使用 Tab")
        stripped = _strip_comment(raw)
        if stripped.strip() in ("", "---"):
            continue
        lines.append([len(stripped) - len(stripped.lstrip(" ")), stripped.strip()])

    def is_seq(t):
        return t == "-" or t.startswith("- ")

    def block(i, indent):
        if i >= len(lines):
            return None, i
        return (seq if is_seq(lines[i][1]) else mapping)(i, indent)

    def seq(i, indent):
        out = []
        while i < len(lines) and lines[i][0] == indent and is_seq(lines[i][1]):
            rest = lines[i][1][1:].lstrip()
            if not rest:
                if i + 1 < len(lines) and lines[i + 1][0] > indent:
                    val, i = block(i + 1, lines[i + 1][0])
                else:
                    val, i = None, i + 1
                out.append(val)
            elif re.match(r"^(\"[^\"]*\"|'[^']*'|[^\s:\[{\"'][^:]*?):(\s|$)", rest) and rest[0] not in "[{":
                col = indent + (len(lines[i][1]) - len(rest))
                lines[i] = [col, rest]
                val, i = mapping(i, col)
                out.append(val)
            else:
                out.append(_scalar(rest))
                i += 1
        return out, i

    def mapping(i, indent):
        out = {}
        while i < len(lines) and lines[i][0] == indent and not is_seq(lines[i][1]):
            key, val = _split_key(lines[i][1])
            if key in out:
                raise TgError(f"重复的键: {key}")
            if val == "":
                nxt = lines[i + 1] if i + 1 < len(lines) else None
                if nxt and nxt[0] > indent:
                    out[key], i = block(i + 1, nxt[0])
                elif nxt and nxt[0] == indent and is_seq(nxt[1]):
                    out[key], i = seq(i + 1, indent)
                else:
                    out[key], i = None, i + 1
            else:
                out[key] = _scalar(val)
                i += 1
        return out, i

    if not lines:
        return None
    val, end = block(0, lines[0][0])
    if end != len(lines):
        raise TgError(f"第 {end + 1} 个有效行缩进异常: {lines[end][1]}")
    return val


# ----------------------------------------------------------------------------
# YAML 输出（模拟 yaml 库 sortMapEntries + indent 2）
# ----------------------------------------------------------------------------
_PLAIN_OK = re.compile(r"^[A-Za-z0-9_./\\\u0080-\uffff][A-Za-z0-9_ ./\\:=@+,()\-\u0080-\uffff]*$")
_AMBIGUOUS = re.compile(r"^(null|~|true|false|yes|no|on|off|[-+]?(\d[\d.]*|\.\d[\d.]*)([eE][-+]?\d+)?|0x[0-9a-fA-F]+)$", re.I)


def _fmt_scalar(v) -> str:
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    s = str(v)
    if (
        s == ""
        or _AMBIGUOUS.match(s)
        or not _PLAIN_OK.match(s)
        or s != s.strip()
        or ": " in s
        or " #" in s
        or s.endswith(":")
    ):
        return json.dumps(s, ensure_ascii=False)
    return s


def dump_yaml(value, indent: int = 0) -> str:
    pad = " " * indent
    out = []
    if isinstance(value, dict):
        if not value:
            return pad + "{}\n"
        for k in sorted(value):
            v = value[k]
            if isinstance(v, dict) and v:
                out.append(f"{pad}{k}:\n{dump_yaml(v, indent + 2)}")
            elif isinstance(v, list) and v:
                out.append(f"{pad}{k}:\n{dump_yaml(v, indent + 2)}")
            elif isinstance(v, dict):
                out.append(f"{pad}{k}: {{}}\n")
            elif isinstance(v, list):
                out.append(f"{pad}{k}: []\n")
            else:
                out.append(f"{pad}{k}: {_fmt_scalar(v)}\n")
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and item:
                body = dump_yaml(item, indent + 2)
                out.append(f"{pad}- {body[indent + 2:]}")
            elif isinstance(item, list) and item:
                body = dump_yaml(item, indent + 2)
                out.append(f"{pad}- {body[indent + 2:]}")
            else:
                out.append(f"{pad}- {_fmt_scalar(item) if not isinstance(item, (dict, list)) else ('{}' if isinstance(item, dict) else '[]')}\n")
    return "".join(out)


# ----------------------------------------------------------------------------
# 校验
# ----------------------------------------------------------------------------
def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate(cfg) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    warns: list[str] = []
    if not isinstance(cfg, dict):
        return ["根节点必须是映射（name/layout/cells ...）"], warns

    for k in cfg:
        if k not in TOP_KEYS:
            warns.append(f"未知顶层字段 `{k}`：扩展下次保存时会丢弃它")

    name = cfg.get("name")
    if not isinstance(name, str) or not (1 <= len(name) <= 100):
        errs.append("name 必须是 1-100 字符的字符串")

    layout = cfg.get("layout")
    rows = cols = None
    if not isinstance(layout, dict):
        errs.append("layout 必须是包含 rows/cols 的映射")
    else:
        for k in layout:
            if k not in LAYOUT_KEYS:
                warns.append(f"layout 中未知字段 `{k}`")
        rows, cols = layout.get("rows"), layout.get("cols")
        for label, v in (("rows", rows), ("cols", cols)):
            if not _is_int(v) or not (1 <= v <= 10):
                errs.append(f"layout.{label} 必须是 1-10 的整数")
                if label == "rows":
                    rows = None
                else:
                    cols = None
        for label, arr, expect in (("colWidths", layout.get("colWidths"), cols), ("rowHeights", layout.get("rowHeights"), rows)):
            if arr is None:
                continue
            if not isinstance(arr, list) or not all(_is_num(x) and x >= 0.1 for x in arr):
                errs.append(f"layout.{label} 必须是数字数组，且每项 >= 0.1")
            elif expect is not None and len(arr) != expect:
                warns.append(f"layout.{label} 长度 {len(arr)} 与{'列' if label == 'colWidths' else '行'}数 {expect} 不一致，会被静默忽略")

    cells = cfg.get("cells")
    ids: list[str] = []
    if not isinstance(cells, list) or not (1 <= len(cells) <= 100):
        errs.append("cells 必须是 1-100 项的数组")
        cells = []
    for i, c in enumerate(cells):
        p = f"cells[{i}]"
        if not isinstance(c, dict):
            errs.append(f"{p} 必须是映射")
            continue
        for k in c:
            if k not in CELL_KEYS:
                warns.append(f"{p} 未知字段 `{k}`：扩展下次保存时会丢弃它")
        cid = c.get("id")
        if not isinstance(cid, str) or not ID_RE.match(cid):
            errs.append(f"{p}.id 必须匹配 ^[a-z0-9-]+$（仅小写字母/数字/连字符）: {cid!r}")
        else:
            ids.append(cid)
        t = c.get("title")
        if not isinstance(t, str) or not (1 <= len(t) <= 50):
            errs.append(f"{p}.title 必须是 1-50 字符的字符串")
        if "cwd" not in c or not isinstance(c.get("cwd"), str):
            errs.append(f"{p}.cwd 必填且必须是字符串（'.' 表示工作区根目录）")
        bc = c.get("borderColor")
        if bc is not None and (not isinstance(bc, str) or not COLOR_RE.match(bc)):
            errs.append(f"{p}.borderColor 必须是 #RRGGBB 六位十六进制: {bc!r}")
        cmd = c.get("command")
        if cmd is not None:
            if not isinstance(cmd, dict):
                errs.append(f"{p}.command 必须是 null 或含 default 的映射")
            else:
                for k, v in cmd.items():
                    if k not in COMMAND_KEYS:
                        warns.append(f"{p}.command 未知平台键 `{k}`")
                    elif not isinstance(v, str):
                        errs.append(f"{p}.command.{k} 必须是字符串")
                if not isinstance(cmd.get("default"), str):
                    errs.append(f"{p}.command.default 必填（command 不为 null 时）")
        env = c.get("env")
        if env is not None:
            if not isinstance(env, dict):
                errs.append(f"{p}.env 必须是 字符串->字符串 的映射")
            else:
                for k, v in env.items():
                    if not isinstance(v, str):
                        errs.append(f'{p}.env.{k} 的值必须是字符串（数字/布尔需加引号，如 PORT: "3000"），当前: {v!r}')
        ef = c.get("envFiles")
        if ef is not None and (not isinstance(ef, list) or not all(isinstance(x, str) for x in ef)):
            errs.append(f"{p}.envFiles 必须是字符串数组")
        o = c.get("order", 1)
        if not _is_int(o) or o < 1:
            errs.append(f"{p}.order 必须是 >=1 的整数")
        d = c.get("delay", 0)
        if not _is_int(d) or not (0 <= d <= 60000):
            errs.append(f"{p}.delay 必须是 0-60000 的整数（毫秒）")
        for sk in ("colSpan", "rowSpan"):
            sv = c.get(sk)
            if sv is not None and (not _is_int(sv) or sv < 1):
                errs.append(f"{p}.{sk} 必须是 >=1 的整数")
            elif sv is not None:
                warns.append(f"{p}.{sk} 已设置：推荐改用 mergedCells 表达合并")
    dup = sorted({x for x in ids if ids.count(x) > 1})
    if dup:
        errs.append(f"cells 中 id 重复: {', '.join(dup)}")
    if rows and cols and cells and len(cells) != rows * cols:
        warns.append(f"cells 有 {len(cells)} 项，但 rows*cols={rows * cols}：网格按位置（行优先）映射，数量应等于 rows*cols")

    merged = cfg.get("mergedCells", [])
    if merged is None:
        merged = []
    if not isinstance(merged, list):
        errs.append("mergedCells 必须是数组")
        merged = []
    covered: dict[tuple[int, int], str] = {}
    for i, m in enumerate(merged):
        p = f"mergedCells[{i}]"
        if not isinstance(m, dict):
            errs.append(f"{p} 必须是映射")
            continue
        for k in m:
            if k not in MERGED_KEYS:
                warns.append(f"{p} 未知字段 `{k}`")
        if not isinstance(m.get("id"), str):
            errs.append(f"{p}.id 必须是字符串")
        coords = [m.get(k) for k in ("startRow", "startCol", "endRow", "endCol")]
        if not all(_is_int(v) and v >= 0 for v in coords):
            errs.append(f"{p} 的 startRow/startCol/endRow/endCol 必须是 >=0 的整数")
            continue
        sr, sc, er, ec = coords
        if er < sr or ec < sc:
            errs.append(f"{p} 的 end 不能小于 start")
            continue
        if rows and cols and (er >= rows or ec >= cols):
            errs.append(f"{p} 超出网格范围（rows={rows}, cols={cols}，坐标从 0 开始）")
            continue
        if sr != er and sc != ec:
            warns.append(f"{p} 是二维矩形：界面只支持合并同一行或同一列的连续格子")
        if sr == er and sc == ec:
            warns.append(f"{p} 只覆盖一个格子，没有合并效果")
        for r in range(sr, er + 1):
            for c in range(sc, ec + 1):
                if (r, c) in covered:
                    errs.append(f"{p} 与 {covered[(r, c)]} 在 ({r},{c}) 重叠")
                covered[(r, c)] = p
    lang = cfg.get("language", "zh")
    if not isinstance(lang, str):
        errs.append("language 必须是字符串（zh 或 en）")
    elif lang not in ("zh", "en"):
        warns.append(f"language={lang!r}：界面只支持 zh / en")
    idl = cfg.get("initialDelay", 2000)
    if not _is_int(idl) or not (0 <= idl <= 60000):
        errs.append("initialDelay 必须是 0-60000 的整数（毫秒）")
    mo = cfg.get("maxOutputLines", DEFAULT_OUTPUT)
    if not _is_int(mo) or not (MIN_OUTPUT <= mo <= MAX_OUTPUT):
        errs.append(f"maxOutputLines 必须是 {MIN_OUTPUT}-{MAX_OUTPUT} 的整数")
    return errs, warns


# ----------------------------------------------------------------------------
# 读写
# ----------------------------------------------------------------------------
def load(path: str) -> dict:
    if not os.path.isfile(path):
        raise TgError(f"文件不存在: {path}")
    with open(path, encoding="utf-8") as f:
        cfg = parse_yaml(f.read())
    if not isinstance(cfg, dict):
        raise TgError("文件内容不是有效的 .tg 映射")
    return cfg


def save(path: str, cfg: dict) -> None:
    errs, warns = validate(cfg)
    if errs:
        raise TgError("改动后校验失败，未写入文件:\n  - " + "\n  - ".join(errs))
    for w in warns:
        print(f"警告: {w}", file=sys.stderr)
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(dump_yaml(cfg))
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ----------------------------------------------------------------------------
# 编辑原语
# ----------------------------------------------------------------------------
def placeholder(r: int, c: int, cols: int, used: set[str], plain_id: str | None = None) -> dict:
    n = r * cols + c + 1
    base = plain_id or f"cell-{r}-{c}"
    cid, k = base, 1
    while cid in used:
        cid = f"{base}-{k}"
        k += 1
    used.add(cid)
    return {"id": cid, "title": f"Terminal {n}", "cwd": ".", "order": n, "delay": 0}


def is_placeholder(cell: dict) -> bool:
    return not cell.get("command") and bool(PLACEHOLDER_TITLE_RE.match(cell.get("title", ""))) and not cell.get("env") and not cell.get("envFiles")


def locate(cfg: dict, args) -> int:
    cols = cfg["layout"]["cols"]
    if getattr(args, "index", None) is not None:
        idx = args.index
    elif getattr(args, "pos", None):
        r, c = parse_pos(args.pos)
        if r >= cfg["layout"]["rows"] or c >= cols:
            raise TgError(f"位置 {args.pos} 超出网格 rows={cfg['layout']['rows']} cols={cols}")
        idx = r * cols + c
    elif getattr(args, "id", None):
        ids = [c.get("id") for c in cfg["cells"]]
        if args.id not in ids:
            raise TgError(f"找不到 id={args.id}；现有: {', '.join(map(str, ids))}")
        idx = ids.index(args.id)
    else:
        raise TgError("必须指定 --id / --pos R,C / --index N 之一")
    if not (0 <= idx < len(cfg["cells"])):
        raise TgError(f"index {idx} 超出 cells 范围 0..{len(cfg['cells']) - 1}")
    return idx


def parse_pos(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*,\s*(\d+)\s*", s)
    if not m:
        raise TgError(f"位置格式应为 行,列（从 0 开始），收到: {s}")
    return int(m.group(1)), int(m.group(2))


def apply_fields(cell: dict, a) -> None:
    if a.title is not None:
        cell["title"] = a.title
    if a.cwd is not None:
        cell["cwd"] = a.cwd
    if a.clear_command:
        cell["command"] = None
    cmd_updates = {k: v for k, v in (("default", a.command), ("win32", a.command_win32), ("darwin", a.command_darwin), ("linux", a.command_linux)) if v is not None}
    if cmd_updates:
        cur = cell.get("command") or {}
        cur.update(cmd_updates)
        if "default" not in cur:
            raise TgError("设置平台命令时必须同时有 default 命令（用 --command 指定）")
        cell["command"] = cur
    if a.env or a.unset_env:
        env = dict(cell.get("env") or {})
        for kv in a.env or []:
            if "=" not in kv:
                raise TgError(f"--env 格式应为 KEY=VALUE: {kv}")
            k, v = kv.split("=", 1)
            env[k] = v
        for k in a.unset_env or []:
            env.pop(k, None)
        if env:
            cell["env"] = env
        else:
            cell.pop("env", None)
    if a.clear_env_files:
        cell.pop("envFiles", None)
    if a.env_file:
        cell["envFiles"] = list(cell.get("envFiles") or []) + [f for f in a.env_file if f not in (cell.get("envFiles") or [])]
    if a.delay is not None:
        cell["delay"] = a.delay
    if a.order is not None:
        cell["order"] = a.order
    if a.clear_border:
        cell.pop("borderColor", None)
    if a.border_color is not None:
        cell["borderColor"] = a.border_color
    if a.new_id is not None:
        cell["id"] = a.new_id


def cmd_validate(a) -> int:
    try:
        cfg = load(a.file)
    except TgError as e:
        print(f"解析失败: {e}")
        return 1
    errs, warns = validate(cfg)
    for e in errs:
        print(f"错误: {e}")
    for w in warns:
        print(f"警告: {w}")
    if errs:
        return 1
    print(f"OK: {a.file} 通过校验（{len(cfg['cells'])} 个格子，{len(cfg.get('mergedCells') or [])} 个合并区）")
    return 0


def cmd_show(a) -> int:
    cfg = load(a.file)
    rows, cols = cfg["layout"]["rows"], cfg["layout"]["cols"]
    merged = cfg.get("mergedCells") or []
    print(f"{cfg['name']}  layout {rows}x{cols}  initialDelay={cfg.get('initialDelay', 2000)}ms")
    owner: dict[tuple[int, int], dict] = {}
    for m in merged:
        for r in range(m["startRow"], m["endRow"] + 1):
            for c in range(m["startCol"], m["endCol"] + 1):
                owner[(r, c)] = m
    for r in range(rows):
        for c in range(cols):
            i = r * cols + c
            if i >= len(cfg["cells"]):
                continue
            cell = cfg["cells"][i]
            m = owner.get((r, c))
            tag = ""
            if m:
                if (r, c) == (m["startRow"], m["startCol"]):
                    tag = f" [合并 {m['id']} 起点]"
                else:
                    print(f"({r},{c}) idx={i}  <被 {m['id']} 覆盖，隐藏> id={cell['id']}")
                    continue
            cmd = (cell.get("command") or {}).get("default", "-")
            print(f"({r},{c}) idx={i}  id={cell['id']}  title={cell['title']!r}  order={cell.get('order', 1)} delay={cell.get('delay', 0)}  cwd={cell['cwd']}  cmd={cmd}{tag}")
    return 0


def cmd_new(a) -> int:
    if os.path.exists(a.file) and not a.force:
        raise TgError(f"{a.file} 已存在；如需覆盖请加 --force")
    used: set[str] = set()
    cells = []
    for r in range(a.rows):
        for c in range(a.cols):
            n = r * a.cols + c + 1
            cells.append(placeholder(r, c, a.cols, used, plain_id=f"cell-{n}"))
    cfg = {
        "name": a.name,
        "layout": {"rows": a.rows, "cols": a.cols},
        "cells": cells,
        "mergedCells": [],
        "language": a.language,
        "initialDelay": 2000,
        "maxOutputLines": DEFAULT_OUTPUT,
    }
    save(a.file, cfg)
    print(f"已创建 {a.file}（{a.rows}x{a.cols}）")
    return 0


def cmd_set_cell(a) -> int:
    cfg = load(a.file)
    idx = locate(cfg, a)
    apply_fields(cfg["cells"][idx], a)
    save(a.file, cfg)
    print(f"已更新 cells[{idx}] (id={cfg['cells'][idx]['id']})")
    return 0


def cmd_add_cell(a) -> int:
    cfg = load(a.file)
    idx = next((i for i, c in enumerate(cfg["cells"]) if is_placeholder(c)), None)
    if idx is None:
        old_rows = cfg["layout"]["rows"]
        if old_rows >= 10:
            raise TgError("已达到最大 10 行，且没有空占位格；请先 remove-cell 腾出位置")
        resize_cfg(cfg, old_rows + 1, cfg["layout"]["cols"])
        idx = old_rows * cfg["layout"]["cols"]
    cell = cfg["cells"][idx]
    apply_fields(cell, a)
    save(a.file, cfg)
    print(f"已添加到 cells[{idx}] (id={cell['id']}, pos={idx // cfg['layout']['cols']},{idx % cfg['layout']['cols']})；网格 {cfg['layout']['rows']}x{cfg['layout']['cols']}")
    return 0


def cmd_remove_cell(a) -> int:
    cfg = load(a.file)
    idx = locate(cfg, a)
    cols = cfg["layout"]["cols"]
    r, c = divmod(idx, cols)
    used = {x["id"] for i, x in enumerate(cfg["cells"]) if i != idx}
    cfg["cells"][idx] = placeholder(r, c, cols, used)
    save(a.file, cfg)
    print(f"已将 cells[{idx}] 清空为占位格（网格是矩形，位置会保留）")
    return 0


def resize_cfg(cfg: dict, rows: int, cols: int) -> None:
    lay = cfg["layout"]
    old_rows, old_cols = lay["rows"], lay["cols"]
    spatial = {}
    used: set[str] = set()
    for i, cell in enumerate(cfg["cells"]):
        r, c = divmod(i, old_cols)
        if r < old_rows:
            spatial[(r, c)] = cell
            if r < rows and c < cols:
                used.add(cell["id"])
    new_cells = []
    for r in range(rows):
        for c in range(cols):
            new_cells.append(spatial.get((r, c)) or placeholder(r, c, cols, used))
    cfg["cells"] = new_cells
    cfg["mergedCells"] = [m for m in (cfg.get("mergedCells") or []) if m["endRow"] < rows and m["endCol"] < cols]
    lay["rows"], lay["cols"] = rows, cols
    lay.pop("colWidths", None)
    lay.pop("rowHeights", None)


def cmd_resize(a) -> int:
    cfg = load(a.file)
    dropped = len(cfg.get("mergedCells") or [])
    resize_cfg(cfg, a.rows, a.cols)
    dropped -= len(cfg["mergedCells"])
    save(a.file, cfg)
    msg = f"已调整为 {a.rows}x{a.cols}；colWidths/rowHeights 已清除"
    if dropped:
        msg += f"；丢弃 {dropped} 个越界合并区"
    print(msg)
    return 0


def cmd_merge(a) -> int:
    cfg = load(a.file)
    (sr, sc), (er, ec) = parse_pos(a.from_), parse_pos(a.to)
    sr, er, sc, ec = min(sr, er), max(sr, er), min(sc, ec), max(sc, ec)
    if sr != er and sc != ec:
        raise TgError("只能合并同一行或同一列的连续格子")
    if sr == er and sc == ec:
        raise TgError("至少选择 2 个格子")
    if er >= cfg["layout"]["rows"] or ec >= cfg["layout"]["cols"]:
        raise TgError("合并范围超出网格")
    mid = f"merged-{sr}-{sc}-{er}-{ec}"
    cfg.setdefault("mergedCells", [])
    cfg["mergedCells"] = (cfg["mergedCells"] or []) + [{"id": mid, "startRow": sr, "startCol": sc, "endRow": er, "endCol": ec}]
    save(a.file, cfg)
    print(f"已合并 {mid}；显示的是左上角格子 ({sr},{sc})，被覆盖的格子保留但隐藏")
    return 0


def cmd_unmerge(a) -> int:
    cfg = load(a.file)
    before = cfg.get("mergedCells") or []
    after = [m for m in before if m.get("id") != a.id]
    if len(after) == len(before):
        raise TgError(f"找不到合并区 id={a.id}；现有: {', '.join(str(m.get('id')) for m in before) or '(无)'}")
    cfg["mergedCells"] = after
    save(a.file, cfg)
    print(f"已取消合并 {a.id}")
    return 0


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------
def add_cell_fields(p) -> None:
    p.add_argument("--title")
    p.add_argument("--cwd")
    p.add_argument("--command", help="默认命令 (command.default)")
    p.add_argument("--command-win32")
    p.add_argument("--command-darwin")
    p.add_argument("--command-linux")
    p.add_argument("--clear-command", action="store_true", help="command 置为 null（打开默认 shell）")
    p.add_argument("--env", action="append", metavar="KEY=VALUE", help="可重复；值一律按字符串写入")
    p.add_argument("--unset-env", action="append", metavar="KEY")
    p.add_argument("--env-file", action="append", metavar="PATH", help="可重复；追加到 envFiles")
    p.add_argument("--clear-env-files", action="store_true")
    p.add_argument("--delay", type=int, help="毫秒 0-60000")
    p.add_argument("--order", type=int, help=">=1；相同 order 并行，不同 order 按升序依次启动")
    p.add_argument("--border-color", help="#RRGGBB")
    p.add_argument("--clear-border", action="store_true")
    p.add_argument("--new-id", help="重命名 id（^[a-z0-9-]+$）")


def add_target(p) -> None:
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--id")
    g.add_argument("--pos", help="行,列（从 0 开始）")
    g.add_argument("--index", type=int, help="cells 数组下标（0 开始，= 行*cols+列）")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("validate", "show"):
        sub.add_parser(name).add_argument("file")
    p = sub.add_parser("new")
    p.add_argument("file")
    p.add_argument("--name", required=True)
    p.add_argument("--rows", type=int, default=2)
    p.add_argument("--cols", type=int, default=2)
    p.add_argument("--language", default="zh", choices=["zh", "en"])
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("set-cell")
    p.add_argument("file")
    add_target(p)
    add_cell_fields(p)
    p = sub.add_parser("add-cell")
    p.add_argument("file")
    add_cell_fields(p)
    p = sub.add_parser("remove-cell")
    p.add_argument("file")
    add_target(p)
    p = sub.add_parser("resize")
    p.add_argument("file")
    p.add_argument("--rows", type=int, required=True)
    p.add_argument("--cols", type=int, required=True)
    p = sub.add_parser("merge")
    p.add_argument("file")
    p.add_argument("--from", dest="from_", required=True, metavar="R,C")
    p.add_argument("--to", required=True, metavar="R,C")
    p = sub.add_parser("unmerge")
    p.add_argument("file")
    p.add_argument("--id", required=True)
    a = ap.parse_args()
    fn = {
        "validate": cmd_validate, "show": cmd_show, "new": cmd_new, "set-cell": cmd_set_cell,
        "add-cell": cmd_add_cell, "remove-cell": cmd_remove_cell, "resize": cmd_resize,
        "merge": cmd_merge, "unmerge": cmd_unmerge,
    }[a.cmd]
    try:
        return fn(a)
    except TgError as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
