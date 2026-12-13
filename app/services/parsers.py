from __future__ import annotations
import os
import re
from dataclasses import dataclass
from tree_sitter_language_pack import Pack
pack = Pack.new()

MAX_CHUNK_CHARS = 3500
MAX_LINE_CHARS = 1000  
MIN_GAP_CHARS = 20  
FALLBACK_WINDOW_LINES = 60
FALLBACK_OVERLAP_LINES = 10

COMMENT_TYPES = {"comment", "line_comment", "block_comment"}
FUNCTION_VALUE_TYPES = {
    "arrow_function",
    "function_expression",
    "function",
    "generator_function",
}

EXTENSION_TO_LANGUAGE = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".h": "cpp",
}


def language_for_path(file_path: str) -> str | None:
    return EXTENSION_TO_LANGUAGE.get(os.path.splitext(file_path.lower())[1])


@dataclass
class CodeChunk:
    file_path: str
    language: str
    symbol_name: str
    node_type: str
    start_line: int
    end_line: int
    content: str
    parent: str = ""  
    qualified_name: str = ""  

    def __post_init__(self) -> None:
        if not self.qualified_name:
            self.qualified_name = self.symbol_name


class _Spec:
    def __init__(
        self,
        defs,
        containers=(),
        namespaces=(),
        wrappers=(),
        var_decls=(),
    ):
        self.defs = frozenset(defs)  # chunked as one unit (functions, methods, types)
        self.containers = frozenset(containers)  # classes: one chunk, or split into methods
        self.namespaces = frozenset(namespaces)  # never chunked, always recursed into
        self.wrappers = frozenset(wrappers)  # export / decorator / template wrappers
        self.var_decls = frozenset(var_decls)  # `const f = () => {}` style definitions
        self.all_defs = self.defs | self.containers | self.namespaces | self.var_decls


_JS_DEFS = {"function_declaration", "generator_function_declaration", "method_definition"}
_TS_DEFS = _JS_DEFS | {"interface_declaration", "type_alias_declaration", "enum_declaration"}

LANGUAGE_SPECS: dict[str, _Spec] = {
    "python": _Spec(
        defs={"function_definition"},
        containers={"class_definition"},
        wrappers={"decorated_definition"},
    ),
    "javascript": _Spec(
        defs=_JS_DEFS,
        containers={"class_declaration"},
        wrappers={"export_statement"},
        var_decls={"lexical_declaration", "variable_declaration"},
    ),
    "typescript": _Spec(
        defs=_TS_DEFS,
        containers={"class_declaration", "abstract_class_declaration"},
        wrappers={"export_statement"},
        var_decls={"lexical_declaration", "variable_declaration"},
    ),
    "tsx": _Spec(
        defs=_TS_DEFS,
        containers={"class_declaration", "abstract_class_declaration"},
        wrappers={"export_statement"},
        var_decls={"lexical_declaration", "variable_declaration"},
    ),
    "go": _Spec(
        defs={"function_declaration", "method_declaration", "type_declaration"},
    ),
    "cpp": _Spec(
        defs={"function_definition"},
        containers={"class_specifier", "struct_specifier"},
        namespaces={"namespace_definition"},
        wrappers={"template_declaration"},
    ),
}


class _Ctx:
    __slots__ = ("file_path", "language", "spec", "src", "lines", "chunks", "covered")

    def __init__(self, file_path: str, language: str, spec: _Spec | None, code: str):
        self.file_path = file_path
        self.language = language
        self.spec = spec
        self.src = code.encode("utf-8")
        self.lines = code.split("\n")
        self.chunks: list[CodeChunk] = []
        self.covered: set[int] = set()


def _text(ctx: _Ctx, node) -> str:
    return ctx.src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

def _join(parent: str, name: str) -> str:
    return f"{parent}.{name}" if parent and name else (name or parent)


def _raw_name(ctx: _Ctx, node) -> str:
    if node.type == "type_declaration":  
        for child in node.named_children:
            n = child.child_by_field_name("name")
            if n is not None:
                return _text(ctx, n)

    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return _text(ctx, name_node)
    d = node.child_by_field_name("declarator")
    while d is not None:
        inner = d.child_by_field_name("declarator")
        if inner is None:
            m = re.match(r"[\s*&]*([~\w:]+)", _text(ctx, d))
            return m.group(1) if m else "anonymous"
        d = inner

    for child in node.children: 
        if child.type in {"identifier", "type_identifier"}:
            return _text(ctx, child)
    return "anonymous"


def _go_receiver(ctx: _Ctx, node) -> str:
    recv = node.child_by_field_name("receiver")
    if recv is None:
        return ""
    idents = re.findall(r"[A-Za-z_]\w*", _text(ctx, recv))
    return idents[-1] if idents else ""


def _resolve_name(ctx: _Ctx, node, parent: str) -> tuple[str, str, str]:
    raw = _raw_name(ctx, node).replace("::", ".")
    if node.type == "method_declaration":
        parent = _join(parent, _go_receiver(ctx, node))
    symbol = raw.rsplit(".", 1)[-1] or "anonymous"
    return symbol, _join(parent, raw), parent


def _function_valued_name(ctx: _Ctx, decl) -> str | None:
    for child in decl.named_children:
        if child.type != "variable_declarator":
            continue
        value = child.child_by_field_name("value")
        if value is not None and value.type in FUNCTION_VALUE_TYPES:
            n = child.child_by_field_name("name")
            return _text(ctx, n) if n is not None else "anonymous"
    return None

def _clip(line: str) -> str:
    if len(line) > MAX_LINE_CHARS:
        return line[:MAX_LINE_CHARS] + " ...[truncated]"
    return line


def _emit_chunk(
    ctx: _Ctx,
    start: int,
    end: int,
    symbol: str,
    qualified: str,
    parent: str,
    node_type: str,
) -> None:
    body = "\n".join(_clip(line) for line in ctx.lines[start : end + 1])
    header = (
        f"# File: {ctx.file_path} | Symbol: {qualified} "
        f"| Lines: {start + 1}-{end + 1}\n"
    )
    ctx.chunks.append(
        CodeChunk(
            file_path=ctx.file_path,
            language=ctx.language,
            symbol_name=symbol,
            node_type=node_type,
            start_line=start + 1,
            end_line=end + 1,
            content=header + body,
            parent=parent,
            qualified_name=qualified,
        )
    )
    ctx.covered.update(range(start, end + 1))


def _emit_windows(
    ctx: _Ctx,
    start: int,
    end: int,
    symbol: str,
    qualified: str,
    parent: str,
) -> None:
    row = start
    while row <= end:
        taken = 0
        chars = 0
        r = row
        while r <= end and taken < FALLBACK_WINDOW_LINES:
            size = len(_clip(ctx.lines[r])) + 1
            if taken and chars + size > MAX_CHUNK_CHARS:
                break
            chars += size
            taken += 1
            r += 1
        last = row + taken - 1
        if "".join(ctx.lines[row : last + 1]).strip():
            _emit_chunk(ctx, row, last, symbol, qualified, parent, "window")
        if last >= end:
            break
        row = max(last - FALLBACK_OVERLAP_LINES + 1, row + 1)


def _emit_range(
    ctx: _Ctx,
    start: int,
    end: int,
    symbol: str,
    qualified: str,
    parent: str,
    node_type: str,
) -> None:
    size = sum(len(ctx.lines[r]) + 1 for r in range(start, end + 1))
    if size <= MAX_CHUNK_CHARS:
        _emit_chunk(ctx, start, end, symbol, qualified, parent, node_type)
    else:
        _emit_windows(ctx, start, end, symbol, qualified, parent)


def _emit_gaps(
    ctx: _Ctx,
    lo: int,
    hi: int,
    symbol: str,
    qualified: str,
    parent: str,
    node_type: str,
) -> None:
    def flush(run: list[int]) -> None:
        while run and not ctx.lines[run[0]].strip():
            run.pop(0)
        while run and not ctx.lines[run[-1]].strip():
            run.pop()
        if not run:
            return
        text = "\n".join(ctx.lines[r] for r in run)
        if len(text.strip()) < MIN_GAP_CHARS:
            return
        _emit_range(ctx, run[0], run[-1], symbol, qualified, parent, node_type)

    run: list[int] = []
    for row in range(lo, hi + 1):
        if row in ctx.covered:
            flush(run)
            run = []
        else:
            run.append(row)
    flush(run)

def _unwrap(node, spec: _Spec):
    while node.type in spec.wrappers:
        inner = next((c for c in node.named_children if c.type in spec.all_defs), None)
        if inner is None:
            return None
        node = inner
    return node


def _leading_start(ctx: _Ctx, node) -> int:
    row = node.start_point[0]
    prev = node.prev_sibling
    while prev is not None and prev.type in COMMENT_TYPES:
        if prev.end_point[0] < row - 1: 
            break
        col = prev.start_point[1]
        if col and ctx.lines[prev.start_point[0]][:col].strip():  
            break
        row = prev.start_point[0]
        prev = prev.prev_sibling
    return row


def _span(ctx: _Ctx, outer) -> tuple[int, int]:
    start = _leading_start(ctx, outer)
    end = outer.end_point[0]
    if outer.end_point[1] == 0 and end > outer.start_point[0]:
        end -= 1 
    return start, min(end, len(ctx.lines) - 1)


def _walk(ctx: _Ctx, nodes, parent: str) -> None:
    spec = ctx.spec
    for node in nodes:
        if not node.is_named:
            continue
        inner = _unwrap(node, spec)
        if inner is None:
            continue
        kind = inner.type

        if kind in spec.namespaces:
            body = inner.child_by_field_name("body")
            if body is not None:
                name = _raw_name(ctx, inner).replace("::", ".")
                _walk(ctx, body.named_children, _join(parent, name if name != "anonymous" else ""))
            continue

        if kind in spec.var_decls:
            name = _function_valued_name(ctx, inner)
            if name is None:
                continue 
            start, end = _span(ctx, node)
            _emit_range(ctx, start, end, name, _join(parent, name), parent, kind)
            continue

        if kind in spec.containers:
            body = inner.child_by_field_name("body")
            if body is None:  
                continue
            symbol, qualified, owner = _resolve_name(ctx, inner, parent)
            start, end = _span(ctx, node)
            size = sum(len(ctx.lines[r]) + 1 for r in range(start, end + 1))
            if size <= MAX_CHUNK_CHARS:
                _emit_chunk(ctx, start, end, symbol, qualified, owner, kind)
                continue
            before = len(ctx.chunks)
            _walk(ctx, body.named_children, qualified)
            if len(ctx.chunks) == before:
                _emit_windows(ctx, start, end, symbol, qualified, owner)
            else:
                _emit_gaps(ctx, start, end, symbol, qualified, owner, "class_header")
            continue

        if kind in spec.defs:
            symbol, qualified, owner = _resolve_name(ctx, inner, parent)
            start, end = _span(ctx, node)
            _emit_range(ctx, start, end, symbol, qualified, owner, kind)


def parse_file_to_chunks(
    file_path: str,
    language: str | None,
    code: str,
) -> list[CodeChunk]:
    """Split one source file into logical chunks (see module docstring)."""
    if not code.strip():
        return []

    language = language or language_for_path(file_path) or "text"
    code = code.replace("\r\n", "\n")
    spec = LANGUAGE_SPECS.get(language)
    ctx = _Ctx(file_path, language, spec, code)
    last_row = len(ctx.lines) - 1

    if spec is None:
        _emit_windows(ctx, 0, last_row, "module", "module", "")
        return ctx.chunks

    try:
        tree = pack.parser(language).parse(ctx.src)
    except Exception:
        _emit_windows(ctx, 0, last_row, "module", "module", "")
        return ctx.chunks

    _walk(ctx, tree.root_node.children, "")
    _emit_gaps(ctx, 0, last_row, "<module>", "<module>", "", "module_code")

    if not ctx.chunks:  
        _emit_windows(ctx, 0, last_row, "module", "module", "")

    ctx.chunks.sort(key=lambda c: (c.start_line, c.end_line))
    return ctx.chunks