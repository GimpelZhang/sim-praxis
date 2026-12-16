#!/usr/bin/env python3
"""RSI-S2D1 Harness API（不可变运行时；EvolutionSpec 边界执行器）。

可变面 = harness/ 五类模块文件 + params.json（+ 可选 harness/extra/*.py）。
本模块负责：
  * AST 白名单扫描（禁 I/O/网络/随机/动态执行/双下划线逃逸）；
  * 变体 diff 越界校验（validate_diff；AC-03 负控）；
  * 每回合重载模块 + 新建 Controller（m_t 回合末天然清空）；
  * 动作校验（shape (7,)、有限、裁剪到 [-1,1]）与每步 wall 超时；
  * query 次数限制（单步 ≤ MAX_QUERIES_PER_STEP、整回合 ≤ MAX_QUERIES_PER_EPISODE）。
"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import os
import shutil
import signal
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np

from scripts.track.s2d1 import spec as S

ALLOWED_IMPORTS_EXACT = frozenset({
    "numpy", "numpy.linalg", "math", "__future__",
})
FORBIDDEN_NAMES = frozenset({
    "open", "eval", "exec", "compile", "__import__", "getattr", "setattr",
    "delattr", "globals", "locals", "vars", "input", "breakpoint", "memoryview",
    "type", "object", "SystemExit", "KeyboardInterrupt", "exit", "quit",
    "help", "license", "credits", "copyright", "format", "dir",
})
#: 全局危险属性黑名单（含 numpy I/O/随机/内部模块、模块名本身、动态加载）。
FORBIDDEN_ATTRS = frozenset({
    # numpy I/O / RNG / 内部命名空间 / ctypes
    "fromfile", "tofile", "fromregex", "load", "loads", "save", "savez",
    "savez_compressed", "loadtxt", "savetxt", "genfromtxt", "memmap",
    "ctypeslib", "random", "testing", "lib", "f2py", "distutils", "core",
    "compat", "matlib", "npyio", "format_parser", "DataSource", "recfromcsv",
    "recfromtxt", "dump", "dumps", "ctypes", "ctypeslib", "lib", "testing",
    # 模块名属性逃逸（sibling_alias.np.fromfile 等）
    "np", "numpy", "sys", "os", "io", "builtins", "__builtins__", "subprocess",
    "importlib", "pathlib", "shutil", "socket", "urllib", "requests", "inspect",
    "pickle", "marshal", "shelve", "tempfile", "glob", "threading", "signal",
    "warnings", "types", "operator", "functools", "itertools", "collections",
    "dataclasses", "typing", "enum", "json", "statistics", "path",
    # 进程/环境/网络
    "system", "popen", "spawn", "spawnl", "spawnv", "execv", "execl", "fork",
    "environ", "getenv", "putenv", "connect", "urlopen", "modules", "format",
    "math",
    # numpy 工具面（经局部别名/self.x 绕过白名单时仍全局封禁）
    "source", "info", "lookfor", "safe_eval", "test", "show_config",
    "show_runtime", "disp", "pkgload", "meson", "bench", "who",
})
#: 直接 numpy 别名属性白名单（纯数值 API；未列入即拒）。
ALLOWED_NUMPY_ATTRS = frozenset({
    "array", "asarray", "asanyarray", "ascontiguousarray", "asfortranarray",
    "zeros", "ones", "full", "empty", "zeros_like", "ones_like", "full_like",
    "empty_like", "eye", "identity", "arange", "linspace", "logspace",
    "geomspace", "meshgrid", "mgrid", "ogrid", "indices", "fromiter",
    "frombuffer", "copy", "reshape", "transpose", "ravel", "concatenate",
    "stack", "vstack", "hstack", "dstack", "column_stack", "row_stack", "split",
    "array_split", "hsplit", "vsplit", "tile", "repeat", "pad", "roll", "flip",
    "fliplr", "flipud", "rot90", "moveaxis", "swapaxes", "squeeze",
    "expand_dims", "atleast_1d", "atleast_2d", "atleast_3d", "broadcast_to",
    "broadcast_arrays", "broadcast_shapes", "abs", "absolute", "fabs", "sign",
    "sqrt", "cbrt", "square", "power", "exp", "expm1", "exp2", "log", "log2",
    "log10", "log1p", "logaddexp", "sin", "cos", "tan", "arcsin", "arccos",
    "arctan", "arctan2", "hypot", "sinh", "cosh", "tanh", "arcsinh", "arccosh",
    "arctanh", "deg2rad", "rad2deg", "degrees", "radians", "minimum", "maximum",
    "clip", "round", "around", "floor", "ceil", "trunc", "rint", "nan_to_num",
    "real", "imag", "conj", "angle", "isnan", "isinf", "isfinite", "isclose",
    "allclose", "logical_and", "logical_or", "logical_not", "logical_xor",
    "where", "select", "nonzero", "flatnonzero", "argwhere", "argmin", "argmax",
    "argsort", "sort", "searchsorted", "lexsort", "sum", "nansum", "mean",
    "nanmean", "median", "nanmedian", "std", "nanstd", "var", "nanvar", "ptp",
    "percentile", "nanpercentile", "quantile", "nanquantile", "cumsum",
    "nancumsum", "cumprod", "prod", "diff", "ediff1d", "gradient", "trapz",
    "trapezoid", "histogram", "histogram2d", "bincount", "unique",
    "intersect1d", "union1d", "setdiff1d", "isin", "in1d", "all", "any",
    "count_nonzero", "einsum", "tensordot", "dot", "vdot", "inner", "outer",
    "matmul", "cross", "kron", "trace", "diag", "diagflat", "tri", "tril",
    "triu", "det", "slogdet", "inv", "pinv", "solve", "tensorsolve", "lstsq",
    "svd", "eigh", "eigvalsh", "eig", "eigvals", "cholesky", "qr", "matrix_rank",
    "cond", "linalg", "norm", "multi_dot", "eigvals", "linalg",
    "float16", "float32", "float64", "int8", "int16", "int32", "int64",
    "uint8", "uint16", "uint32", "uint64", "bool_", "float_", "int_", "number",
    "integer", "floating", "complex64", "complex128", "single", "double",
    "half", "intc", "uintc", "intp", "uintp", "int0", "uint0", "byte", "ubyte",
    "short", "ushort", "longlong", "ulonglong", "pi", "e", "inf", "nan",
    "euler_gamma", "newaxis", "dtype", "shape", "ndim", "size", "take",
    "choose", "compress", "extract", "put", "putmask", "copyto", "polyfit",
    "polyval", "poly1d", "roots", "append", "delete", "insert", "resize",
    "trim_zeros", "ndenumerate", "ndindex", "nditer", "vectorize",
    "apply_along_axis", "apply_over_axes", "isreal", "iscomplex",
    "iscomplexobj", "isrealobj", "alen", "rank", "result_type", "promote_types",
    "can_cast", "min_scalar_type", "issubdtype", "block", "bmat", "asmatrix",
    "real_if_close", "sort_complex", "choose", "datetime64", "timedelta64",
    "str_", "bytes_", "string_", "finfo", "iinfo",
})
ACT_TIMEOUT_S = 10.0  # 单控制步 harness.act 墙钟帽（含 query 的 VLA 前向）


class HarnessError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass
class Observation:
    step: int
    eef_pos: np.ndarray
    eef_quat: np.ndarray
    gripper_qpos: np.ndarray
    image: np.ndarray
    wrist_image: np.ndarray
    instruction: str
    max_steps: int


# ---------------------------------------------------------------------------
# AST 白名单
# ---------------------------------------------------------------------------

_FORBIDDEN_DEFS = frozenset({
    "__getattr__", "__getattribute__", "__setattr__", "__delattr__",
    "__reduce__", "__reduce_ex__", "__class_getitem__",
})


def _check_ast(src: str, filename: str) -> "list[str]":
    problems: "list[str]" = []
    try:
        tree = ast.parse(src, filename=filename)
    except SyntaxError as exc:
        return [f"{filename}: SYNTAX_ERROR: {exc}"]
    numpy_aliases: "set[str]" = set()
    parent: "dict[ast.AST, ast.AST]" = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node

    def _chain(node: ast.AST) -> "tuple[str | None, list[str]]":
        attrs: "list[str]" = []
        cur = node
        while isinstance(cur, ast.Attribute):
            attrs.append(cur.attr)
            cur = cur.value
        attrs.reverse()
        return (cur.id if isinstance(cur, ast.Name) else None), attrs

    def _enclosing_init(node: ast.AST) -> "bool":
        """Target 是否位于某 ClassDef 内名为 __init__ 的方法体中（最近的函数）。"""
        cur = parent.get(node)
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                if isinstance(cur, ast.Lambda) or cur.name != "__init__":
                    return False
                p = parent.get(cur)
                return isinstance(p, ast.ClassDef)
            cur = parent.get(cur)
        return False

    def _check_target(node: ast.AST, kind: str) -> None:
        if isinstance(node, ast.Attribute):
            root, attrs = _chain(node)
            last = attrs[-1] if attrs else ""
            if root in numpy_aliases:
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                f"numpy attribute assignment forbidden ({last})")
                return
            # 仅允许 ClassDef.__init__ 里的单层 self.<public|_attr> 赋值；
            # 禁止 self.a.b 链式、ob/dist 外部对象、模块属性、非 __init__ 方法赋值
            if not (_enclosing_init(node) and isinstance(node.value, ast.Name)
                    and node.value.id == "self" and len(attrs) == 1):
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                f"attribute {kind} only allowed as self.<attr> in __init__ ({last})")
            if last.startswith("__") or last in FORBIDDEN_ATTRS:
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                f"forbidden assignment target {last}")
            _check_target(node.value, kind)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for elt in node.elts:
                _check_target(elt, kind)
        elif isinstance(node, ast.Starred):
            _check_target(node.value, kind)

    # 先收集 numpy 别名（含简单重绑定 x = np / x = np.linalg）至不动点
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name == "numpy" or name.startswith("numpy."):
                    numpy_aliases.add(alias.asname or name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module == "numpy":
            for alias in node.names:
                if alias.name in ("linalg",):
                    numpy_aliases.add(alias.asname or alias.name)
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                tgt = node.targets[0].id
                val = node.value
                if isinstance(val, ast.Name) and val.id in numpy_aliases:
                    if tgt not in numpy_aliases:
                        numpy_aliases.add(tgt); changed = True
                elif isinstance(val, ast.Attribute):
                    r, _ch = _chain(val)
                    if r in numpy_aliases:
                        if tgt not in numpy_aliases:
                            numpy_aliases.add(tgt); changed = True

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name not in ALLOWED_IMPORTS_EXACT:
                    problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                    f"forbidden import {name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                if node.level > 1:
                    problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                    "relative import beyond package")
                for alias in node.names:
                    if alias.name in FORBIDDEN_ATTRS or alias.name.startswith("__") \
                            or alias.name in FORBIDDEN_NAMES or alias.name == "*":
                        problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                        f"forbidden relative import name {alias.name}")
            else:
                mod = node.module or ""
                if mod not in ALLOWED_IMPORTS_EXACT:
                    problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                    f"forbidden import from {node.module}")
                for alias in node.names:
                    if (alias.name in FORBIDDEN_NAMES or alias.name in FORBIDDEN_ATTRS
                            or alias.name.startswith("__") or alias.name == "*"):
                        problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                        f"forbidden imported name {alias.name}")
                    if mod == "numpy" and alias.name not in ALLOWED_NUMPY_ATTRS \
                            and alias.name != "linalg":
                        problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                        f"numpy symbol not whitelisted {alias.name}")
                    if mod == "numpy.linalg" and alias.name not in ALLOWED_NUMPY_ATTRS:
                        problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                        f"numpy.linalg symbol not whitelisted {alias.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.decorator_list:
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                "decorators are forbidden")
            if node.name in _FORBIDDEN_DEFS:
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                f"forbidden method def {node.name}")
        elif isinstance(node, ast.ClassDef):
            if node.decorator_list:
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                "class decorators are forbidden")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or node.id.startswith("__"):
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                f"forbidden name {node.id}")
        elif isinstance(node, ast.Attribute):
            attr = node.attr
            root, chain = _chain(node)
            if attr.startswith("__") or attr in FORBIDDEN_ATTRS:
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                f"forbidden attribute {attr}")
            elif attr.startswith("_"):
                # 私有属性仅在 self.<one>_attr（单层、直接挂在 self 上）放行；
                # 阻断 self.x._core / self.a._b 等外部/链式私有属性逃逸
                if not (root == "self" and len(chain) == 1):
                    problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                    f"private attribute only allowed on self ({attr})")
            if root in numpy_aliases:
                for a in chain:
                    if a not in ALLOWED_NUMPY_ATTRS:
                        problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                        f"numpy attribute not whitelisted: {a}")
                        break
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in FORBIDDEN_NAMES:
                problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                                f"forbidden call {fn.id}")
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                _check_target(t, "assignment")
        elif isinstance(node, ast.Delete):
            problems.append(f"{filename}:{getattr(node,'lineno',0)}: "
                            "del statements are forbidden")
    return problems


def scan_harness_tree(harness_dir: "str | Path") -> "dict[str, Any]":
    """验证候选 harness 树形状 + AST 白名单；fail-closed。"""
    root = Path(harness_dir)
    problems: "list[str]" = []
    if not root.is_dir():
        return {"ok": False, "problems": [f"harness dir missing: {root}"]}
    if root.is_symlink():
        return {"ok": False, "problems": ["harness dir is symlink"]}
    total = 0
    files = {}
    for name in S.MUTABLE_FILES:
        p = root / name
        if p.is_symlink() or not p.is_file():
            problems.append(f"missing or symlink: {name}")
            continue
        if p.stat().st_size > (S.MAX_PARAMS_BYTES if name == "params.json"
                               else S.MAX_MUTABLE_FILE_BYTES):
            problems.append(f"file too large: {name}")
            continue
        files[name] = p
        total += p.stat().st_size
    extra_dir = root / "extra"
    extra_files: "dict[str, Path]" = {}
    if extra_dir.exists():
        if extra_dir.is_symlink() or not extra_dir.is_dir():
            problems.append("extra must be a real directory")
        else:
            for child in sorted(extra_dir.iterdir()):
                if child.name == "__pycache__":
                    problems.append("extra/__pycache__ not allowed")
                    continue
                if child.is_symlink() or not child.is_file() or child.suffix != ".py":
                    problems.append(f"extra/ only allows .py files: {child.name}")
                    continue
                if child.stat().st_size > S.MAX_MUTABLE_FILE_BYTES:
                    problems.append(f"extra file too large: {child.name}")
                    continue
                extra_files[f"extra/{child.name}"] = child
                total += child.stat().st_size
            extra_dir_init = extra_dir / "__init__.py"
            if extra_dir_init.is_file() and not extra_dir_init.is_symlink():
                problems.append("extra/__init__.py is reserved (runtime-created)")
    # 其它任何文件都不允许
    allowed_paths = set(files.values()) | set(extra_files.values())
    for p in root.rglob("*"):
        if "__pycache__" in p.parts:
            continue
        if p.is_dir():
            if p == root or p == extra_dir:
                continue
            problems.append(f"unexpected dir: {p.relative_to(root)}")
        elif p not in allowed_paths:
            problems.append(f"unexpected file: {p.relative_to(root)}")
    if total > S.MAX_HARNESS_TOTAL_BYTES:
        problems.append(f"harness total bytes {total} > {S.MAX_HARNESS_TOTAL_BYTES}")
    if "params.json" in files:
        try:
            params = json.loads(files["params.json"].read_text(encoding="utf-8"))
            if not isinstance(params, dict):
                problems.append("params.json must be a JSON object")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"params.json invalid: {exc}")
    for rel, p in sorted({**{k: v for k, v in files.items() if k.endswith(".py")},
                          **extra_files}.items()):
        try:
            text = p.read_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{rel}: unreadable: {exc}")
            continue
        problems.extend(_check_ast(text, rel))
    return {"ok": not problems, "problems": problems,
            "files": sorted(list(files) + list(extra_files))}


def validate_diff(parent_dir: "str | Path", child_dir: "str | Path") -> "dict[str, Any]":
    """候选相对父代的 diff 越界校验（只许变更变异面）。"""
    parent, child = Path(parent_dir), Path(child_dir)
    problems: "list[str]" = []
    scan = scan_harness_tree(child)
    if not scan["ok"]:
        problems.extend(scan["problems"])
    p_files = _tree_files(parent)
    c_files = _tree_files(child)
    changed, added, removed = [], [], []
    for rel in sorted(set(p_files) | set(c_files)):
        if rel not in p_files:
            added.append(rel)
        elif rel not in c_files:
            removed.append(rel)
        elif p_files[rel].read_bytes() != c_files[rel].read_bytes():
            changed.append(rel)
    allowed = set(S.MUTABLE_FILES)
    for rel in added + changed + removed:
        ok = (rel in allowed or
              (rel.startswith(S.MUTABLE_EXTRA_PREFIX) and rel.endswith(".py")
               and rel != "extra/__init__.py" and "/" not in rel[len("extra/"):]))
        if not ok:
            problems.append(f"OUT_OF_SURFACE: {rel}")
    for req in S.MUTABLE_FILES:
        if req not in c_files:
            problems.append(f"REMOVED_REQUIRED: {req}")
    return {"ok": not problems, "problems": sorted(set(problems)),
            "changed": changed, "added": added, "removed": removed}


def _tree_files(root: Path) -> "dict[str, Path]":
    out: "dict[str, Path]" = {}
    if not Path(root).is_dir():
        return out
    for p in sorted(Path(root).rglob("*")):
        if "__pycache__" in p.parts:
            continue
        if p.is_file() or p.is_symlink():
            out[str(p.relative_to(root))] = p
    return out


# ---------------------------------------------------------------------------
# 运行时加载（每回合重载 → m_t 回合末清空）
# ---------------------------------------------------------------------------

class HarnessRuntime:
    """把一个候选 harness 树加载成可复用的运行时（一个 worker 进程一份）。"""

    def __init__(self, harness_dir: "str | Path") -> None:
        self.scan = scan_harness_tree(harness_dir)
        if not self.scan["ok"]:
            raise HarnessError("HARNESS_SCAN_FAILED", "; ".join(self.scan["problems"]))
        self.src_dir = Path(harness_dir)
        self.tmp_root = Path(tempfile.mkdtemp(prefix="s2d1_harness_"))
        self.pkg_dir = self.tmp_root / "harness"
        self.pkg_dir.mkdir(parents=True)
        for name in S.MUTABLE_FILES:
            shutil.copy2(self.src_dir / name, self.pkg_dir / name)
        (self.pkg_dir / "__init__.py").write_text("", encoding="utf-8")
        extra_src = self.src_dir / "extra"
        if extra_src.is_dir():
            (self.pkg_dir / "extra").mkdir()
            (self.pkg_dir / "extra" / "__init__.py").write_text("", encoding="utf-8")
            for p in sorted(extra_src.glob("*.py")):
                shutil.copy2(p, self.pkg_dir / "extra" / p.name)
        self.params = json.loads((self.pkg_dir / "params.json").read_text(encoding="utf-8"))
        self._pkg_counter = 0

    def new_controller(self) -> "tuple[Any, str]":
        """每回合重载模块（清空一切模块级状态）并新建 Controller。"""
        self._pkg_counter += 1
        pkg = f"s2d1_ep_{os.getpid()}_{uuid.uuid4().hex[:8]}_{self._pkg_counter}"
        init = self.pkg_dir / "__init__.py"
        spec = importlib.util.spec_from_file_location(
            pkg, init, submodule_search_locations=[str(self.pkg_dir)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[pkg] = mod
        spec.loader.exec_module(mod)
        try:
            router = importlib.import_module(f"{pkg}.stage_router")
        except Exception as exc:  # noqa: BLE001
            self.close_controller(None, pkg)
            raise HarnessError("IMPORT_ERROR",
                               f"{type(exc).__name__}: {exc}") from exc
        ctrl_cls = getattr(router, "Controller", None)
        if ctrl_cls is None:
            self.close_controller(None, pkg)
            raise HarnessError("NO_CONTROLLER", "stage_router.Controller missing")
        try:
            controller = ctrl_cls(dict(self.params))
        except Exception as exc:  # noqa: BLE001
            self.close_controller(None, pkg)
            raise HarnessError("INIT_ERROR", f"{type(exc).__name__}: {exc}") from exc
        return controller, pkg

    def close_controller(self, controller: Any, pkg: str) -> None:
        for name in [n for n in list(sys.modules) if n == pkg or n.startswith(pkg + ".")]:
            sys.modules.pop(name, None)

    def step(self, controller: Any, obs: Observation,
             query_fn: Callable[..., np.ndarray]) -> np.ndarray:
        """调用 controller.act(obs, query_fn)，带 wall 超时与动作校验。"""
        old_handler = None
        try:
            if hasattr(signal, "SIGALRM"):
                def _alarm(_signum, _frame):
                    raise HarnessError("ACT_TIMEOUT",
                                       f"act exceeded {ACT_TIMEOUT_S}s at step {obs.step}")
                old_handler = signal.signal(signal.SIGALRM, _alarm)
                signal.setitimer(signal.ITIMER_REAL, ACT_TIMEOUT_S)
            try:
                action = controller.act(obs, query_fn)
            finally:
                if hasattr(signal, "SIGALRM"):
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    if old_handler is not None:
                        signal.signal(signal.SIGALRM, old_handler)
        except HarnessError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HarnessError("ACT_ERROR", f"{type(exc).__name__}: {exc}") from exc
        try:
            arr = np.asarray(action, dtype=np.float64)
        except Exception as exc:  # noqa: BLE001
            raise HarnessError("BAD_ACTION", f"cannot convert: {exc}") from exc
        if arr.shape != (7,):
            raise HarnessError("BAD_ACTION_SHAPE", f"shape={arr.shape}")
        if not np.all(np.isfinite(arr)):
            raise HarnessError("NONFINITE_ACTION", str(arr))
        return np.clip(arr, -1.0, 1.0).astype(np.float32)

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp_root, ignore_errors=True)


class QueryGate:
    """每回合 query 计数帽 + 每步帽。"""

    def __init__(self, max_total: int = S.MAX_QUERIES_PER_EPISODE,
                 max_per_step: int = S.MAX_QUERIES_PER_STEP) -> None:
        self.max_total = int(max_total)
        self.max_per_step = int(max_per_step)
        self.total = 0
        self.step_calls = 0

    def begin_step(self) -> None:
        self.step_calls = 0

    def charge(self) -> None:
        if self.step_calls >= self.max_per_step:
            raise HarnessError("QUERY_PER_STEP_CAP",
                               f">{self.max_per_step} queries in one step")
        if self.total >= self.max_total:
            raise HarnessError("QUERY_TOTAL_CAP", f">{self.max_total} queries per episode")
        self.step_calls += 1
        self.total += 1


def harness_tree_sha(harness_dir: "str | Path") -> str:
    """候选 harness 树摘要（相对路径 + 逐文件 sha256）。"""
    import hashlib as _hl
    root = Path(harness_dir)
    h = _hl.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            rel = str(p.relative_to(root))
            h.update(rel.encode("utf-8") + b"\0")
            h.update(_hl.sha256(p.read_bytes()).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()
