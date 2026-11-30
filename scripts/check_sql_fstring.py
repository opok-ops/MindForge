#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SQL f-string / 字符串拼接守卫（v6.7.6 F22）。

遍历 ``mindforge/**/*.py``，对 ``execute()`` / ``executemany()`` /
``executescript()`` 的首个位置参数做 AST 检查：

- 禁止把未白名单的 f-string 插值或 ``+`` 字符串拼接直接送进 SQL；
- 允许白名单化的表名、排序列、``?`` 占位符串、由字符串字面量拼出的 WHERE /
  SET 片段；值必须通过 ``?`` 参数化传入；
- ``--warn-only`` 时只打印告警不阻断，留作误报降级通道。

本脚本只用标准库，可在本地与 CI security job 中执行。
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCAN_DIR = ROOT / "mindforge"
EXECUTORS = {"execute", "executemany", "executescript"}


def _root_name(node: ast.AST) -> Optional[str]:
    while isinstance(node, ast.Attribute):
        node = node.value
    if isinstance(node, ast.Name):
        return node.id
    return None


def _target_names(node: ast.AST) -> Iterable[str]:
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            yield from _target_names(elt)
    elif isinstance(node, ast.Starred):
        yield from _target_names(node.value)


def _is_safe_expr(node: ast.AST, safe: Set[str]) -> bool:
    """Expression originates from literals / bounded whitelists, not user input."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, int, float, bool)) or node.value is None
    if isinstance(node, ast.Name):
        return node.id in safe
    if isinstance(node, ast.Attribute):
        root = _root_name(node)
        return root in safe if root else False
    if isinstance(node, ast.JoinedStr):
        return all(_is_safe_expr(v, safe) for v in node.values
                   if isinstance(v, ast.FormattedValue))
    if isinstance(node, ast.FormattedValue):
        return (_is_safe_expr(node.value, safe)
                and (node.format_spec is None
                     or _is_safe_expr(node.format_spec, safe)))
    if isinstance(node, ast.BinOp):
        # '?' * len(ids)、字面量/白名单片段的 + 拼接均不会产生注入面。
        return (isinstance(node.op, (ast.Add, ast.Mult))
                and _is_safe_expr(node.left, safe)
                and _is_safe_expr(node.right, safe))
    if isinstance(node, ast.Call):
        func_name = None
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            func_name = node.func.attr
        if func_name in {"len", "isinstance"}:
            # len(any)/isinstance(any, T) 只参与 bounding 或分支判断，
            # 参数本身不会成为 SQL 文本。
            return True
        if func_name in {"join", "str", "bool"}:
            return all(_is_safe_expr(a, safe) for a in node.args)
        if func_name == "get":
            # SORT_WHITELIST.get(value, "created_at")
            return (isinstance(node.func, ast.Attribute)
                    and _is_safe_expr(node.func.value, safe)
                    and all(_is_safe_expr(a, safe) for a in node.args))
        return False
    if isinstance(node, ast.Subscript):
        return (_is_safe_expr(node.value, safe)
                and _is_safe_expr(node.slice, safe))
    if isinstance(node, ast.IfExp):
        return (_is_safe_expr(node.test, safe)
                and _is_safe_expr(node.body, safe)
                and _is_safe_expr(node.orelse, safe))
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_safe_expr(e, safe) for e in node.elts)
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        # '?' for _ in chunk —— 元素为字面量 '?'，迭代对象只决定数量。
        return (_is_safe_expr(node.elt, safe)
                and all(_is_safe_expr(cond, safe)
                        for gen in node.generators for cond in gen.ifs))
    if isinstance(node, ast.Dict):
        return (all(k is None or _is_safe_expr(k, safe) for k in node.keys)
                and all(_is_safe_expr(v, safe) for v in node.values))
    if isinstance(node, ast.UnaryOp):
        return _is_safe_expr(node.operand, safe)
    return False


def _sql_string_exprs(node: ast.AST) -> List[ast.AST]:
    """Return JoinedStr nodes embedded in a f-string / + chain."""
    found: List[ast.AST] = []
    if isinstance(node, ast.JoinedStr):
        found.append(node)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        found.extend(_sql_string_exprs(node.left))
        found.extend(_sql_string_exprs(node.right))
    return found


def _collect_safe_names(tree: ast.AST) -> Set[str]:
    """Fixed-point collection of names assigned only from safe literals."""
    pairs: List[Tuple[str, ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                for name in _target_names(target):
                    pairs.append((name, node.value))
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            for name in _target_names(node.target):
                pairs.append((name, node.value))
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
            for name in _target_names(node.target):
                pairs.append((name, node.value))
        elif isinstance(node, ast.For):
            for name in _target_names(node.target):
                pairs.append((name, node.iter))

    safe: Set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, value in pairs:
            if name not in safe and _is_safe_expr(value, safe):
                safe.add(name)
                changed = True
    return safe


def _collect_unsafe_names(tree: ast.AST, safe: Set[str]) -> Set[str]:
    """Names assigned from unsafe f-strings (indirect SQL construction)."""
    unsafe: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                for name in _target_names(target):
                    if (_sql_string_exprs(node.value)
                            and not _is_safe_expr(node.value, safe)):
                        unsafe.add(name)
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
            for name in _target_names(node.target):
                if (_sql_string_exprs(node.value)
                        and not _is_safe_expr(node.value, safe)):
                    unsafe.add(name)
    return unsafe - safe


def _is_executor(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute)
            and node.attr in EXECUTORS)


def check_file(path: Path) -> List[Tuple[int, str]]:
    try:
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return []
    tree = ast.parse(source, filename=str(path))
    safe = _collect_safe_names(tree)
    unsafe_names = _collect_unsafe_names(tree, safe)
    findings: List[Tuple[int, str]] = []

    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not _is_executor(call.func):
            continue
        if not call.args:
            continue
        sql_expr = call.args[0]

        direct = _sql_string_exprs(sql_expr)
        indirect = (isinstance(sql_expr, ast.Name)
                    and sql_expr.id in unsafe_names)
        if not direct and not indirect:
            continue
        if direct and all(_is_safe_expr(expr, safe) for expr in direct):
            continue
        if indirect:
            detail = "变量 %s 由未白名单 f-string 构造" % sql_expr.id
        else:
            bad = [expr for expr in direct if not _is_safe_expr(expr, safe)]
            detail = ast.unparse(bad[0]) if bad else "未白名单 SQL 拼接"
        findings.append((call.lineno, detail))
    return findings


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", type=Path,
                        help="要检查的目录/文件（默认 mindforge/）")
    parser.add_argument("--warn-only", action="store_true",
                        help="只打印告警，不阻断（误报降级通道）")
    args = parser.parse_args(argv)

    targets: List[Path] = args.paths or [DEFAULT_SCAN_DIR]
    files: List[Path] = []
    for target in targets:
        if target.is_dir():
            files.extend(sorted(target.rglob("*.py")))
        elif target.is_file() and target.suffix == ".py":
            files.append(target)

    all_findings: List[Tuple[Path, int, str]] = []
    for path in files:
        for lineno, detail in check_file(path):
            all_findings.append((path.relative_to(ROOT), lineno, detail))

    if not all_findings:
        print("SQL f-string lint: PASS (%d files, 0 unsafe SQL expressions)"
              % len(files))
        return 0

    for path, lineno, detail in all_findings:
        level = "WARN " if args.warn_only else "ERROR"
        print("%s %s:%d: SQL f-string 拼接 [%s]" % (level, path, lineno, detail))
    if args.warn_only:
        print("SQL f-string lint: WARN ONLY (%d findings)" % len(all_findings))
        return 0
    print("SQL f-string lint: FAIL (%d findings)" % len(all_findings))
    return 1


if __name__ == "__main__":
    sys.exit(main())
