"""
CodeVis Analyzer
Parses Python and JS/TS files using AST (Python) and regex (JS/TS).
Outputs a graph JSON: { nodes: [...], edges: [...] }
"""

import ast
import os
import json
import sys
import re
import time
from pathlib import Path
from typing import Optional

IGNORE_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".next", ".cache", "coverage", ".pytest_cache",
}

PYTHON_EXTS = {".py"}
JS_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}


# ── Python Parser ─────────────────────────────────────────────────────────────

class PythonVisitor(ast.NodeVisitor):
    def __init__(self):
        self.functions: list[dict] = []
        self.imports: list[str] = []
        self._func_stack: list[str] = []
        self._calls: dict[str, list[str]] = {}

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            self.imports.append(alias.name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        if node.module:
            self.imports.append(node.module)
        self.generic_visit(node)

    def _enter_func(self, node):
        name = node.name
        self._func_stack.append(name)
        self._calls[name] = []
        self.generic_visit(node)
        self._func_stack.pop()
        args = [a.arg for a in node.args.args]
        self.functions.append({
            "name": name,
            "lineno": node.lineno,
            "args": args,
            "calls": list(dict.fromkeys(self._calls.get(name, []))),  # dedup, preserve order
        })

    visit_FunctionDef = _enter_func
    visit_AsyncFunctionDef = _enter_func

    def visit_Call(self, node: ast.Call):
        if self._func_stack:
            parent = self._func_stack[-1]
            if isinstance(node.func, ast.Name):
                call_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                call_name = node.func.attr
            else:
                call_name = None
            if call_name and call_name not in ("print", "len", "range", "str", "int", "list", "dict"):
                self._calls.setdefault(parent, []).append(call_name)
        self.generic_visit(node)


def parse_python(filepath: Path) -> Optional[dict]:
    try:
        source = filepath.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(filepath))
    except SyntaxError as e:
        return {"functions": [], "imports": [], "parse_error": str(e)}
    except Exception as e:
        return None

    visitor = PythonVisitor()
    visitor.visit(tree)
    return {
        "functions": visitor.functions,
        "imports": list(dict.fromkeys(visitor.imports)),
    }


# ── JS / TS Parser ────────────────────────────────────────────────────────────

_IMPORT_PATTERNS = [
    re.compile(r'''import\s+.*?\s+from\s+['"]([^'"]+)['"]'''),
    re.compile(r'''require\s*\(\s*['"]([^'"]+)['"]\s*\)'''),
    re.compile(r'''import\s*\(\s*['"]([^'"]+)['"]\s*\)'''),  # dynamic
]

_FUNC_PATTERNS = [
    # function foo(
    re.compile(r'\bfunction\s+(\w+)\s*\('),
    # const foo = (...) =>  or  const foo = async (...) =>
    re.compile(r'\b(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?\(?[^)]*\)?\s*=>'),
    # async foo(   or   foo(  as class method / object method
    re.compile(r'^\s*(?:async\s+)?(\w+)\s*\([^)]*\)\s*\{', re.MULTILINE),
    # export function foo(
    re.compile(r'\bexport\s+(?:default\s+)?(?:async\s+)?function\s+(\w+)\s*\('),
]

_SKIP_NAMES = frozenset([
    "if", "for", "while", "switch", "catch", "constructor",
    "get", "set", "return", "import", "export",
])


def parse_js_ts(filepath: Path) -> Optional[dict]:
    try:
        source = filepath.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None

    imports = []
    for pat in _IMPORT_PATTERNS:
        for m in pat.finditer(source):
            imports.append(m.group(1))

    seen_funcs = set()
    functions = []
    for pat in _FUNC_PATTERNS:
        for m in pat.finditer(source):
            name = m.group(1)
            if name and name not in _SKIP_NAMES and name not in seen_funcs:
                seen_funcs.add(name)
                lineno = source[: m.start()].count("\n") + 1
                functions.append({"name": name, "lineno": lineno, "args": [], "calls": []})

    return {
        "functions": sorted(functions, key=lambda f: f["lineno"]),
        "imports": list(dict.fromkeys(imports)),
    }


# ── Directory Analyzer ────────────────────────────────────────────────────────

def analyze_directory(directory: str) -> dict:
    root = Path(directory).resolve()

    # Collect files
    file_paths: list[Path] = []
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
        for fname in files:
            fp = Path(dirpath) / fname
            if fp.suffix in PYTHON_EXTS | JS_EXTS:
                file_paths.append(fp)

    # Build nodes
    nodes: list[dict] = []
    stem_to_id: dict[str, str] = {}  # basename stem → node id (for import resolution)
    path_to_id: dict[Path, str] = {}

    now = time.time()

    for fp in file_paths:
        rel = fp.relative_to(root)
        node_id = rel.as_posix()

        if fp.suffix in PYTHON_EXTS:
            parsed = parse_python(fp)
            lang = "python"
        else:
            parsed = parse_js_ts(fp)
            lang = "js" if fp.suffix in {".js", ".jsx", ".mjs", ".cjs"} else "typescript"

        try:
            mtime = fp.stat().st_mtime
        except OSError:
            mtime = 0

        # Heat: seconds since last modification (capped at 10 min = 600s)
        age_secs = now - mtime
        heat = max(0.0, 1.0 - age_secs / 600.0)  # 1.0 = just modified, 0.0 = older than 10 min

        node = {
            "id": node_id,
            "label": fp.name,
            "path": node_id,
            "lang": lang,
            "functions": parsed["functions"] if parsed else [],
            "imports": parsed["imports"] if parsed else [],
            "parse_error": parsed.get("parse_error") if parsed else "failed to read",
            "mtime": mtime,
            "heat": round(heat, 3),
        }
        nodes.append(node)
        path_to_id[fp] = node_id
        stem_to_id[fp.stem] = node_id
        stem_to_id[fp.name] = node_id

    # Build edges (file-to-file import resolution)
    edges: list[dict] = []
    seen_edges: set[tuple] = set()

    for node in nodes:
        src = node["id"]
        node_path = root / node["path"]

        for imp in node["imports"]:
            target_id = _resolve_import(imp, node_path, root, stem_to_id, path_to_id)
            if target_id and target_id != src:
                edge_key = (src, target_id)
                if edge_key not in seen_edges:
                    seen_edges.add(edge_key)
                    edges.append({
                        "id": f"{src}→{target_id}",
                        "source": src,
                        "target": target_id,
                        "label": "imports",
                    })

    return {
        "nodes": nodes,
        "edges": edges,
        "meta": {
            "root": str(root),
            "file_count": len(nodes),
            "edge_count": len(edges),
            "timestamp": now,
        },
    }


_SRC_EXTS = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}


def _resolve_import(
    imp: str,
    from_file: Path,
    root: Path,
    stem_to_id: dict,
    path_to_id: dict,
) -> Optional[str]:
    """Try to resolve an import string to a node id."""
    # Relative import: starts with . or ..
    if imp.startswith("."):
        base = from_file.parent
        # Walk the path segments to handle ./foo, ../bar, ../../baz/qux etc.
        imp_parts = imp.split("/")
        for part in imp_parts[:-1]:
            if part == "..":
                base = base.parent
            elif part and part != ".":
                base = base / part
        last = imp_parts[-1]
        candidate = base / last if last else base

        # TypeScript projects import .ts files as .js (e.g. `import './auth.js'`).
        # Strip any known source extension so we can probe all alternatives.
        if candidate.suffix in _SRC_EXTS:
            stem = candidate.with_suffix("")
        else:
            stem = candidate

        for ext in [".ts", ".tsx", ".js", ".jsx", ".py"]:
            if stem.with_suffix(ext) in path_to_id:
                return path_to_id[stem.with_suffix(ext)]

        # Exact match for unusual extensions (.mjs etc.)
        if candidate in path_to_id:
            return path_to_id[candidate]

        # Directory index (e.g. `./tools` → tools/index.ts)
        for ext in [".ts", ".tsx", ".js", ".jsx"]:
            idx = stem / f"index{ext}"
            if idx in path_to_id:
                return path_to_id[idx]

        # Python package __init__
        if (stem / "__init__.py") in path_to_id:
            return path_to_id[stem / "__init__.py"]

        return None

    # Absolute / package import
    # Strip to local part (e.g. "src/utils" → try "utils" stem)
    slug = imp.replace(".", "/").replace("-", "_")
    stem = slug.split("/")[-1]

    # Try full slug match first
    if slug in stem_to_id:
        return stem_to_id[slug]
    if stem in stem_to_id:
        return stem_to_id[stem]

    # Try resolving as path within root
    for ext in [".py", ".ts", ".tsx", ".js", ".jsx"]:
        candidate = root / (slug + ext)
        if candidate in path_to_id:
            return path_to_id[candidate]

    return None  # external package — ignore


# ── Variable Tracer ───────────────────────────────────────────────────────────

class _VarFinder(ast.NodeVisitor):
    """Finds all usages of a target variable name in a Python AST."""
    def __init__(self, target: str):
        self.target = target
        self.usages: list[dict] = []
        self._func_stack: list[tuple[str, int]] = []  # (name, lineno)

    def visit_FunctionDef(self, node):
        # Check if variable is a parameter
        for arg in node.args.args:
            if arg.arg == self.target:
                self.usages.append({
                    "function": node.name,
                    "lineno": arg.lineno,
                    "context": "param",
                })
        self._func_stack.append((node.name, node.lineno))
        self.generic_visit(node)
        self._func_stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node):
        for tgt in node.targets:
            if isinstance(tgt, ast.Name) and tgt.id == self.target:
                func = self._func_stack[-1][0] if self._func_stack else "<module>"
                self.usages.append({
                    "function": func,
                    "lineno": tgt.lineno,
                    "context": "assign",
                })
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        if isinstance(node.target, ast.Name) and node.target.id == self.target:
            func = self._func_stack[-1][0] if self._func_stack else "<module>"
            self.usages.append({
                "function": func,
                "lineno": node.target.lineno,
                "context": "assign",
            })
        self.generic_visit(node)

    def visit_Name(self, node):
        if node.id == self.target and isinstance(node.ctx, ast.Load):
            func = self._func_stack[-1][0] if self._func_stack else "<module>"
            # Avoid duplicating entries already recorded as param/assign
            self.usages.append({
                "function": func,
                "lineno": node.lineno,
                "context": "use",
            })
        self.generic_visit(node)


def _find_variable_python(filepath: Path, variable: str) -> list[dict]:
    try:
        source = filepath.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(filepath))
    except Exception:
        return []
    finder = _VarFinder(variable)
    finder.visit(tree)
    # Deduplicate: keep only the most specific context per (function, lineno)
    seen: dict[tuple, str] = {}  # (func, lineno) -> context
    priority = {"param": 0, "assign": 1, "use": 2}
    for u in finder.usages:
        key = (u["function"], u["lineno"])
        existing = seen.get(key)
        if existing is None or priority[u["context"]] < priority[existing]:
            seen[key] = u["context"]
    result = [{"function": k[0], "lineno": k[1], "context": v} for k, v in seen.items()]
    return sorted(result, key=lambda x: x["lineno"])


def _build_func_ranges(functions: list[dict], total_lines: int) -> list[tuple[int, int, str]]:
    """Return [(start_line, end_line, func_name), ...] sorted by start."""
    if not functions:
        return []
    sorted_fns = sorted(functions, key=lambda f: f["lineno"])
    ranges = []
    for i, fn in enumerate(sorted_fns):
        start = fn["lineno"]
        end = sorted_fns[i + 1]["lineno"] - 1 if i + 1 < len(sorted_fns) else total_lines
        ranges.append((start, end, fn["name"]))
    return ranges


def _find_variable_js_ts(filepath: Path, variable: str, functions: list[dict]) -> list[dict]:
    try:
        source = filepath.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    lines = source.splitlines()
    total = len(lines)
    func_ranges = _build_func_ranges(functions, total)
    pattern = re.compile(r'\b' + re.escape(variable) + r'\b')
    usages = []
    seen_lines: set[int] = set()
    for lineno_0, line in enumerate(lines):
        lineno = lineno_0 + 1
        if not pattern.search(line):
            continue
        if lineno in seen_lines:
            continue
        seen_lines.add(lineno)
        # Determine enclosing function
        func_name = "<module>"
        for start, end, name in func_ranges:
            if start <= lineno <= end:
                func_name = name
                break
        # Rough context detection
        stripped = line.strip()
        if re.match(r'(const|let|var)\s+' + re.escape(variable) + r'\b', stripped):
            context = "assign"
        elif re.match(r'function\s+\S+\s*\([^)]*\b' + re.escape(variable) + r'\b', stripped):
            context = "param"
        elif re.search(r'\b' + re.escape(variable) + r'\s*=[^=>]', stripped):
            # [^=>] excludes == (equality) and => (arrow function)
            context = "assign"
        else:
            context = "use"
        usages.append({"function": func_name, "lineno": lineno, "context": context})
    return usages


def trace_variable(directory: str, variable_name: str) -> dict:
    """Find all usages of variable_name across the workspace.

    Returns:
        {
          "variable": str,
          "nodes": [node_id, ...],
          "usages": { node_id: [{ "function", "lineno", "context" }, ...] }
        }
    """
    root = Path(directory).resolve()
    nodes_hit: list[str] = []
    usages_map: dict[str, list[dict]] = {}

    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
        for fname in files:
            fp = Path(dirpath) / fname
            if fp.suffix not in PYTHON_EXTS | JS_EXTS:
                continue
            node_id = fp.relative_to(root).as_posix()
            if fp.suffix in PYTHON_EXTS:
                hits = _find_variable_python(fp, variable_name)
            else:
                parsed = parse_js_ts(fp)
                fns = parsed["functions"] if parsed else []
                hits = _find_variable_js_ts(fp, variable_name, fns)
            if hits:
                nodes_hit.append(node_id)
                usages_map[node_id] = hits

    return {
        "variable": variable_name,
        "nodes": nodes_hit,
        "usages": usages_map,
    }


# ── CLI entry point ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    directory = sys.argv[1] if len(sys.argv) > 1 else "."
    result = analyze_directory(directory)
    print(json.dumps(result, indent=2))
