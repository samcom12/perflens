"""
Concrete C/C++ source-level transformation rules.

Each rule is a single-responsibility class that:
  - Has a cheap `applies()` check (regex / scanner findings)
  - Has an `apply()` that produces a concrete source diff

Rules are designed to be safe — they only add pragmas or hoist computations;
they never change algorithm logic.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

try:
    import clang.cindex as cx
    _CLANG_AVAILABLE = True
except Exception:
    cx = None
    _CLANG_AVAILABLE = False

from perflens.optimizer.models import Patch, TransformKind
from perflens.optimizer.rules.base_rule import RuleContext, TransformRule
from perflens.scanner.models import FindingKind


# ── Helper: insert line before a match ───────────────────────────────────────

def _insert_before_line(source: str, lineno: int, insertion: str) -> str:
    lines = source.splitlines(keepends=True)
    lines.insert(lineno - 1, insertion + "\n")
    return "".join(lines)


def _line_of(source: str, match: re.Match) -> int:
    return source[: match.start()].count("\n") + 1


# ═══════════════════════════════════════════════════════════════════════════════
# Rule 1 — OpenMP parallel for
# ═══════════════════════════════════════════════════════════════════════════════

_OMP_PARALLEL_ALREADY = re.compile(
    r"#\s*pragma\s+omp\s+parallel", re.MULTILINE
)

# Outer for-loop that updates a[i] — typical parallelisable pattern
_OUTER_LOOP = re.compile(
    r"^(?P<indent>\s*)for\s*\(\s*(?:int|long|size_t|uint\w*)\s+(?P<var>\w+)\s*=",
    re.MULTILINE,
)

# A scalar reduction like `sum += ...`, `acc *= ...`, `s = s + ...` inside a loop
# body makes naive parallelisation a data race. We detect the common forms.
_REDUCTION_OP = re.compile(
    r"\b(?P<var>\w+)\s*(?:\+=|\*=|-=|\|=|&=|\^=)"            # var += / *= ...
    r"|\b(?P<var2>\w+)\s*=\s*(?P=var2)\s*[-+*/]"             # var = var + ...
)


def _brace_block_after(source: str, open_brace_idx: int) -> tuple[int, str]:
    """Return (end_index, body_text) for the {...} block starting at open_brace_idx."""
    depth = 0
    i = open_brace_idx
    n = len(source)
    while i < n:
        c = source[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i, source[open_brace_idx : i + 1]
        i += 1
    return n, source[open_brace_idx:]


def _loop_body_after_header(source: str, header_match: re.Match) -> str:
    """Best-effort extraction of the loop body following a `for(...)` header."""
    brace = source.find("{", header_match.end())
    if brace == -1:
        # Single-statement body — take up to the next semicolon
        semi = source.find(";", header_match.end())
        return source[header_match.end(): semi + 1] if semi != -1 else ""
    _, body = _brace_block_after(source, brace)
    return body


def _has_reduction(body: str) -> bool:
    return bool(_REDUCTION_OP.search(body))


def _has_array_reduction(body: str, loop_var: str) -> bool:
    """Detect compound writes to an array element within this loop."""
    pattern = re.compile(
        r"\b(?P<array>[A-Za-z_]\w*)\s*\[\s*(?P<index>[^\]]+)\s*\]\s*"
        r"(?:\+=|-=|\|=|&=|\^=)"
    )
    for match in pattern.finditer(body):
        return True
    return False


_ARRAY_ACCESS = re.compile(
    r"\b(?P<array>[A-Za-z_]\w*)\s*\[\s*(?P<index>[^\]]+)\s*\]"
)
_ARRAY_ELEMENT_ASSIGNMENT = re.compile(
    r"\b(?P<array>[A-Za-z_]\w*)\s*\[\s*(?P<index>[^\]]+)\s*\]\s*"
    r"(?:[+\-*/%&|^]?=(?!=))"
)
_STREAM_DECLARATION = re.compile(
    r"\b(?:(?:std::)?(?:ofstream|ostream|ostringstream|fstream|iostream))"
    r"\s*(?:[*&]\s*)*(?P<name>[A-Za-z_]\w*)\b"
)
_STANDARD_STREAM_OUTPUT = re.compile(
    r"\b(?:std::)?(?:cout|cerr|clog)\s*<<"
)
_C_STREAM_OUTPUT = re.compile(
    r"\b(?:printf|fprintf|fwrite|fputs|puts|putchar)\s*\("
)
_SCALAR_DECLARATION = re.compile(
    r"\b(?:bool|char|short|int|long|float|double|size_t|auto)"
    r"\s+(?:[*&]\s*)*(?P<name>[A-Za-z_]\w*)\b"
)
_SCALAR_WRITE = re.compile(
    r"(?:(?:\+\+|--)\s*)?\b(?P<name>[A-Za-z_]\w*)\s*"
    r"(?:\+\+|--|[+\-*/%&|^]?=(?!=))"
)
_SIMPLE_LOOP_EXPR = r"(?:\d+|[A-Za-z_]\w*(?:(?:->|\.)[A-Za-z_]\w*)*)"
_PROCESS_COUNT_BOUND = re.compile(
    r"\b(?:m_size|world_size|num_procs|numprocs|nprocs|process_count)\b",
    re.IGNORECASE,
)
_MIN_PARALLEL_WORK = 1024


def _has_loop_carried_dependency(body: str, loop_var: str) -> bool:
    """Reject shifted reads that can carry dependencies across iterations."""
    for statement in body.split(";"):
        assignment = _ARRAY_ELEMENT_ASSIGNMENT.search(statement)
        if assignment is None:
            continue

        write_index = re.sub(r"\s+", "", assignment.group("index"))
        if not re.search(rf"\b{re.escape(loop_var)}\b", write_index):
            continue

        for access in _ARRAY_ACCESS.finditer(statement[assignment.end():]):
            read_index = re.sub(r"\s+", "", access.group("index"))
            if read_index != write_index:
                return True
    return False


def _has_shared_scalar_write(body: str, loop_var: str) -> bool:
    """Reject writes to scalars that are not declared inside the loop nest."""
    local_names = {
        declaration.group("name")
        for declaration in _SCALAR_DECLARATION.finditer(body)
    }
    for write in _SCALAR_WRITE.finditer(body):
        name = write.group("name")
        if name == loop_var or name in local_names:
            continue
        return True
    return False


def _has_stream_output(source: str, body: str) -> bool:
    if _STANDARD_STREAM_OUTPUT.search(body) or _C_STREAM_OUTPUT.search(body):
        return True
    stream_names = {
        declaration.group("name")
        for declaration in _STREAM_DECLARATION.finditer(source)
    }
    return any(
        re.search(rf"\b{re.escape(name)}\s*<<", body)
        for name in stream_names
    )


def _loop_trip_count(source: str, loop: re.Match) -> tuple[str, int | None, str] | None:
    """Return a simple loop's work expression, static count, and upper bound."""
    open_paren = source.find("(", loop.start())
    if open_paren == -1:
        return None

    depth = 0
    close_paren = -1
    for index in range(open_paren, len(source)):
        if source[index] == "(":
            depth += 1
        elif source[index] == ")":
            depth -= 1
            if depth == 0:
                close_paren = index
                break
    if close_paren == -1:
        return None

    variable = re.escape(loop.group("var"))
    header = source[open_paren + 1:close_paren]
    parsed = re.fullmatch(
        rf"\s*(?:int|long|size_t|uint\w*)\s+{variable}\s*=\s*"
        rf"(?P<start>{_SIMPLE_LOOP_EXPR})\s*;\s*{variable}\s*<\s*"
        rf"(?P<end>{_SIMPLE_LOOP_EXPR})\s*;\s*"
        rf"(?:\+\+\s*{variable}|{variable}\s*\+\+|{variable}\s*\+=\s*1)\s*",
        header,
    )
    if parsed is None:
        return None

    start = parsed.group("start")
    end = parsed.group("end")
    expression = end if start == "0" else f"(({end}) - ({start}))"
    static_count = None
    if start.isdecimal() and end.isdecimal():
        static_count = max(0, int(end) - int(start))
    return expression, static_count, end


def _parallel_work_guard(
    source: str,
    outer_loop: tuple[int, re.Match, int, int],
    all_loops: list[tuple[int, re.Match, int, int]],
) -> tuple[bool, str | None]:
    """Skip tiny/process-count loops and guard dynamic work sizes."""
    outer_start, _outer_match, outer_brace, outer_end = outer_loop
    candidate_paths: list[tuple[int, str, int | None]] = []

    for start, loop, _brace, _end in all_loops:
        if start != outer_start and not (outer_brace < start < outer_end):
            continue

        ancestors = [
            item for item in all_loops
            if item[0] == outer_start
            or item[0] == start
            or item[2] < start < item[3]
        ]
        ancestors.sort(key=lambda item: item[0])
        parsed_path = [_loop_trip_count(source, ancestor[1]) for ancestor in ancestors]
        if not parsed_path or any(item is None for item in parsed_path):
            continue
        if any(_PROCESS_COUNT_BOUND.search(item[2]) for item in parsed_path if item):
            return False, None

        if len(parsed_path) == 1:
            expression = parsed_path[0][0]
        else:
            expression = " * ".join(
                f"({item[0]})" for item in parsed_path if item
            )
        static_count = (
            1
            if all(item[1] is not None for item in parsed_path if item)
            else None
        )
        if static_count is not None:
            for item in parsed_path:
                if item is not None:
                    static_count *= item[1] or 0
        candidate_paths.append((len(parsed_path), expression, static_count))

    if not candidate_paths:
        return False, None

    _, expression, static_count = max(candidate_paths, key=lambda item: item[0])
    if static_count is not None:
        return (static_count >= _MIN_PARALLEL_WORK), None
    return True, f"({expression}) >= {_MIN_PARALLEL_WORK}"


def _is_nested_inside(source: str, idx: int, outer_spans: list[tuple[int, int]]) -> bool:
    """True if character offset *idx* falls within any (start,end) outer-loop span."""
    return any(s < idx < e for s, e in outer_spans)


class OpenMPParallelRule(TransformRule):
    """
    Insert ``#pragma omp parallel for`` before the OUTERMOST for-loop of each
    independent loop nest that doesn't already have one.

    Safety:
    - Only the outermost loop of a nest is annotated (never inner loops), to
      avoid nested-parallelism oversubscription.
    - Loops whose body contains a scalar reduction (sum += ...) are skipped,
      because parallelising them without a reduction clause is a data race.
    - Loops with output, shared scalar writes, direct same-array dependencies,
      or too little estimated work are skipped. Dynamic work sizes get an
      OpenMP ``if`` guard so small inputs stay serial.
    """

    supported_languages = {"c", "cpp"}

    @property
    def name(self) -> str:
        return "openmp_parallel_for"

    @property
    def transform_kind(self) -> TransformKind:
        return TransformKind.OPENMP_PARALLELISE

    def applies(self, ctx: RuleContext) -> bool:
        if ctx.language not in self.supported_languages:
            return False
        if ctx.hardware.total_cores < 2:
            return False
        # On a GPU target, the offload rule handles these loops with
        # `#pragma omp target teams distribute parallel for`. Adding a CPU
        # `#pragma omp parallel for` to the same loops would stack two
        # conflicting pragmas, so defer to the offload rule.
        if ctx.hardware.gpu:
            return False
        if _OMP_PARALLEL_ALREADY.search(ctx.source):
            return False
        return self.apply(ctx) is not None

    def apply(self, ctx: RuleContext) -> Optional[tuple[str, list[Patch]]]:
        # Keep direct calls safe too; callers may invoke apply() without applies().
        if ctx.language not in self.supported_languages:
            return None
        if ctx.hardware.total_cores < 2 or ctx.hardware.gpu:
            return None
        if _OMP_PARALLEL_ALREADY.search(ctx.source):
            return None

        source = ctx.source

        # 1. Find every for-loop header and the span of its body.
        all_loops: list[tuple[int, re.Match, int, int]] = []  # (start, match, body_start, body_end)
        for m in _OUTER_LOOP.finditer(source):
            brace = source.find("{", m.end())
            if brace == -1:
                continue
            end, _ = _brace_block_after(source, brace)
            all_loops.append((m.start(), m, brace, end))

        if not all_loops:
            return None

        # 2. Keep only OUTERMOST loops (not nested inside another loop's body).
        outer_spans = [(b, e) for (_s, _m, b, e) in all_loops]
        outermost: list[re.Match] = []
        for (start, m, brace, end) in all_loops:
            nested = any(bs < start < be for (bs, be) in outer_spans
                         if not (bs == brace and be == end))
            # A loop is nested if its header start lies within another loop's body
            is_inner = any(
                obrace < start < oend
                for (_os, _om, obrace, oend) in all_loops
                if obrace != brace
            )
            if not is_inner:
                outermost.append((m, brace, end))

        # 3. Annotate only loops with independent work and enough estimated work.
        patches: list[Patch] = []
        insertions: list[tuple[int, str]] = []   # (line_index, text)

        for (m, brace, end) in outermost:
            body = source[brace: end + 1]
            if (
                _has_reduction(body)
                or _has_loop_carried_dependency(body, m.group("var"))
                or _has_shared_scalar_write(body, m.group("var"))
                or _has_stream_output(source, body)
                or re.search(r"\breturn\b", body)
            ):
                continue
            outer_loop = next(item for item in all_loops if item[1] is m)
            enough_work, work_guard = _parallel_work_guard(
                source, outer_loop, all_loops
            )
            if not enough_work:
                continue

            lineno = _line_of(source, m)
            indent = m.group("indent")
            pragma = f"{indent}#pragma omp parallel for schedule(static)"
            if work_guard:
                pragma += f" if({work_guard})"
            insertions.append((lineno, pragma))
            patches.append(Patch(
                transform_kind=TransformKind.OPENMP_PARALLELISE,
                description=f"Add #pragma omp parallel for before outermost loop at line {lineno}",
                original_snippet=m.group(0).strip(),
                optimized_snippet=f"{pragma}\n" + m.group(0).strip(),
                start_line=lineno, end_line=lineno,
                rationale=(
                    "The outermost loop has independent iterations and estimated "
                    f"work above {_MIN_PARALLEL_WORK}; small dynamic workloads "
                    "remain serial through an OpenMP if clause."
                ),
                expected_speedup="Conditional; benchmark before acceptance",
            ))

        if not patches:
            return None

        # 4. Apply insertions bottom-up so line numbers stay valid.
        lines = source.splitlines(keepends=True)
        for lineno, text in sorted(insertions, key=lambda x: x[0], reverse=True):
            lines.insert(lineno - 1, text + "\n")

        return "".join(lines), patches


# ═══════════════════════════════════════════════════════════════════════════════
# Rule 2 — OpenMP SIMD on inner loops
# ═══════════════════════════════════════════════════════════════════════════════

_SIMD_DIRECTIVE = re.compile(
    r"^\s*#\s*pragma\s+(?:omp\b[^\n]*\bsimd\b|GCC\s+ivdep\b)",
    re.IGNORECASE | re.MULTILINE,
)
_OMP_DIRECTIVE = re.compile(r"^[ \t]*#\s*pragma\s+omp\b", re.IGNORECASE)


def _has_openmp_directive_before(source_lines: list[str], line_number: int) -> bool:
    """Return whether an OpenMP directive shares the loop's directive block."""
    index = line_number - 2
    while index >= 0:
        line = source_lines[index].strip()
        if not line:
            index -= 1
            continue
        if not line.startswith("#pragma"):
            break
        if _OMP_DIRECTIVE.match(source_lines[index]):
            return True
        index -= 1
    return False


def _innermost_for_loops(ctx: RuleContext) -> Optional[list[tuple[int, str]]]:
    """Return safe innermost for-loop insertion points from an in-memory AST."""
    def regex_fallback() -> list[tuple[int, str]]:
        if _SIMD_DIRECTIVE.search(ctx.source):
            return []
        if ctx.source.count("{") != ctx.source.count("}") or ctx.source.count("(") != ctx.source.count(")") :
            return []

        loops: list[tuple[int, re.Match, int, int]] = []
        for match in re.finditer(
            r"^(?P<indent>[ \t]*)for\s*\([^;]+;[^;]+;[^)]*\)",
            ctx.source,
            re.MULTILINE,
        ):
            brace = ctx.source.find("{", match.end())
            if brace == -1:
                continue
            end, body = _brace_block_after(ctx.source, brace)
            loops.append((match.start(), match, brace, end))

        source_lines = ctx.source.splitlines()
        eligible: list[tuple[int, str]] = []
        for start, match, brace, end in loops:
            has_nested_loop = any(
                start != other_start and brace < other_start < end
                for other_start, _other_match, _other_brace, _other_end in loops
            )
            if has_nested_loop:
                continue
            body = ctx.source[brace:end + 1]
            var_match = re.search(r"\b(?:int|long|size_t|uint\w*)\s+(?P<var>\w+)\s*=", match.group(0))
            loop_var = var_match.group("var") if var_match else ""
            if _has_reduction(body) or _has_loop_carried_dependency(body, loop_var):
                continue
            if _has_array_reduction(body, loop_var):
                continue
            if _has_stream_output(ctx.source, body):
                continue
            lineno = ctx.source[:match.start()].count("\n") + 1
            if _has_openmp_directive_before(source_lines, lineno):
                continue
            eligible.append((lineno, match.group("indent")))
        return eligible

    if not _CLANG_AVAILABLE or cx is None:
        return regex_fallback()

    # Conservative safety policy: don't add SIMD directives to a file that
    # already contains a SIMD-related directive. Its nesting scope may be
    # difficult to establish reliably from source text alone.
    if _SIMD_DIRECTIVE.search(ctx.source):
        return []

    try:
        index = cx.Index.create()
        language = "c++" if ctx.language == "cpp" else "c"
        translation_unit = index.parse(
            str(ctx.path),
            args=[
                "-x", language,
                "-std=c++17" if language == "c++" else "-std=c11",
                "-fopenmp",
            ],
            unsaved_files=[(str(ctx.path), ctx.source)],
        )
        error_severity = getattr(cx.Diagnostic, "Error", 3)
        if any(diagnostic.severity >= error_severity for diagnostic in translation_unit.diagnostics):
            return regex_fallback()
    except Exception:
        return regex_fallback()

    try:
        main_file = translation_unit.get_file(str(ctx.path))
    except Exception:
        return None

    def is_main_file(cursor) -> bool:
        location_file = cursor.location.file
        return location_file is not None and (
            location_file == main_file or location_file.name == main_file.name
        )

    loops: list[tuple[int, tuple[object, ...], bool]] = []

    def collect(cursor, ancestors: tuple[object, ...] = ()) -> bool:
        is_for = cursor.kind == cx.CursorKind.FOR_STMT and is_main_file(cursor)
        child_ancestors = ancestors + (cursor,) if is_for else ancestors
        has_for_descendant = False
        for child in cursor.get_children():
            has_for_descendant = collect(child, child_ancestors) or has_for_descendant
        if is_for:
            loops.append((cursor.extent.start.line, ancestors, has_for_descendant))
        return is_for or has_for_descendant

    collect(translation_unit.cursor)
    if not loops:
        return []

    source_lines = ctx.source.splitlines()

    def has_directive_before(line_number: int) -> bool:
        index = line_number - 2
        while index >= 0 and not source_lines[index].strip():
            index -= 1
        return index >= 0 and _SIMD_DIRECTIVE.match(source_lines[index]) is not None

    existing_simd_lines = {
        line_number for line_number, _, _ in loops
        if has_directive_before(line_number)
    }
    eligible: list[tuple[int, str]] = []
    for line_number, ancestors, has_for_descendant in loops:
        if has_for_descendant:
            continue
        if _has_openmp_directive_before(source_lines, line_number):
            continue
        if line_number in existing_simd_lines:
            continue
        if any(ancestor.extent.start.line in existing_simd_lines for ancestor in ancestors):
            continue
        line = source_lines[line_number - 1]
        loop_var_match = re.search(
            r"\b(?:int|long|size_t|uint\w*)\s+(?P<var>\w+)\s*=",
            line,
        )
        loop_var = loop_var_match.group("var") if loop_var_match else ""
        header_pos = sum(len(source_line) + 1 for source_line in source_lines[:line_number - 1])
        brace = ctx.source.find("{", header_pos)
        if brace != -1:
            end, body = _brace_block_after(ctx.source, brace)
            if (
                _has_reduction(body)
                or _has_loop_carried_dependency(body, loop_var)
                or _has_stream_output(ctx.source, body)
                or _has_array_reduction(body, loop_var)
            ):
                continue
        eligible.append((line_number, line[: len(line) - len(line.lstrip())]))
    return eligible


class OpenMPSIMDRule(TransformRule):
    """
    Insert ``#pragma omp simd`` before innermost loops where SIMD is beneficial.
    Requires AVX2 / AVX-512 / SVE hardware.
    """

    supported_languages = {"c", "cpp"}

    @property
    def name(self) -> str:
        return "openmp_simd"

    @property
    def transform_kind(self) -> TransformKind:
        return TransformKind.OPENMP_SIMD

    def applies(self, ctx: RuleContext) -> bool:
        if ctx.language not in self.supported_languages:
            return False
        if not ctx.hardware.simd:
            return False
        return bool(_innermost_for_loops(ctx))

    def apply(self, ctx: RuleContext) -> Optional[tuple[str, list[Patch]]]:
        loops = _innermost_for_loops(ctx)
        if loops is None:
            return None

        patches: list[Patch] = []
        simd_w = ctx.hardware.simd.vector_width_bits if ctx.hardware.simd else 256
        lines  = ctx.source.splitlines(keepends=True)

        candidates = loops[:5]
        for lineno, indent in candidates:
            loop_line = lines[lineno - 1].rstrip("\r\n")
            insert = f"{indent}#pragma omp simd"

            patches.append(Patch(
                transform_kind=TransformKind.OPENMP_SIMD,
                description=f"Add #pragma omp simd at line {lineno}",
                original_snippet=loop_line.strip(),
                optimized_snippet=insert + "\n" + loop_line.strip(),
                start_line=lineno, end_line=lineno,
                rationale=(
                    f"Target SIMD: {ctx.hardware.simd.instruction_set if ctx.hardware.simd else 'SSE'} "
                    f"({simd_w}-bit). Pragma hints vectorizer to emit SIMD instructions."
                ),
                expected_speedup=f"{simd_w // 64}–{simd_w // 32}×",
            ))
        for lineno, indent in reversed(candidates):
            lines.insert(lineno - 1, f"{indent}#pragma omp simd\n")

        if not patches:
            return None
        return "".join(lines), patches


# ═══════════════════════════════════════════════════════════════════════════════
# Rule 3 — OpenMP target offload (GPU)
# ═══════════════════════════════════════════════════════════════════════════════

_OMP_TARGET_ALREADY = re.compile(r"#\s*pragma\s+omp\s+target", re.MULTILINE)

_OFFLOAD_LOOP = re.compile(
    r"^(?P<indent>\s*)for\s*\(\s*(?:int|long)\s+(?P<var>\w+)\s*=\s*0\s*;\s*"
    r"(?P=var)\s*<\s*(?P<bound>\w+)\s*;",
    re.MULTILINE,
)


class OpenMPOffloadRule(TransformRule):
    """
    Insert ``#pragma omp target teams distribute parallel for`` for GPU offload.
    Only fires when hardware profile has a GPU.
    """

    supported_languages = {"c", "cpp"}

    @property
    def name(self) -> str:
        return "openmp_offload"

    @property
    def transform_kind(self) -> TransformKind:
        return TransformKind.OPENMP_OFFLOAD

    def applies(self, ctx: RuleContext) -> bool:
        if ctx.language not in self.supported_languages:
            return False
        if not ctx.hardware.gpu:
            return False
        if _OMP_TARGET_ALREADY.search(ctx.source):
            return False
        return bool(_OFFLOAD_LOOP.search(ctx.source))

    def apply(self, ctx: RuleContext) -> Optional[tuple[str, list[Patch]]]:
        patches: list[Patch] = []
        cc      = ctx.hardware.gpu.compute_capability if ctx.hardware.gpu else "8.0"
        lines   = ctx.source.splitlines(keepends=True)
        offset  = 0

        for m in list(_OFFLOAD_LOOP.finditer(ctx.source))[:2]:   # first 2 loops only
            lineno = _line_of(ctx.source, m)
            indent = m.group("indent")
            bound  = m.group("bound")

            # The regex stops at the loop condition; advance past the rest of
            # the `for(...)` clause to its closing ')'. The body must then be a
            # brace block that immediately follows. If a '{' does not appear
            # before the next ';' or other statement, this is a single-statement
            # loop and searching further would wrongly grab another function's
            # body, so we skip it.
            after = ctx.source[m.end():]
            close_paren = after.find(")")
            if close_paren == -1:
                continue
            rest = after[close_paren + 1:]
            stripped = rest.lstrip()
            if not stripped.startswith("{"):
                continue
            brace = m.end() + close_paren + 1 + (len(rest) - len(stripped))
            depth, i, n = 0, brace, len(ctx.source)
            while i < n:
                if ctx.source[i] == "{":
                    depth += 1
                elif ctx.source[i] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            body = ctx.source[brace: i + 1]

            # Never offload memory-management or I/O loops to a GPU — these are
            # not compute kernels and mapping their pointers is invalid/unsafe.
            if re.search(r"\b(malloc|calloc|realloc|free|fopen|fwrite|fread|"
                         r"fclose|fprintf|printf|memcpy|memset)\s*\(", body):
                continue

            # Arrays = identifiers used with subscript `name[...]`.
            arrays = sorted(set(re.findall(r"\b([A-Za-z_]\w*)\s*\[", body)))
            # Drop the induction variable if it somehow appears.
            arrays = [a for a in arrays if a != m.group("var")]
            if not arrays:
                # No array accesses → cannot build a valid map clause; skip.
                continue

            # Build a valid map clause. We don't know exact extents statically,
            # so we map each array over [0:bound] which is the common 1-D case
            # and is valid OpenMP (bound is the loop trip count).
            map_clause = " ".join(f"map(tofrom:{a}[0:{bound}])" for a in arrays)
            pragma = (
                f"{indent}#pragma omp target teams distribute parallel for "
                f"{map_clause} thread_limit(128)"
            )

            idx = lineno - 1 + offset
            prev = lines[idx - 1].strip() if idx > 0 else ""
            if "pragma omp target" in prev:
                continue

            lines.insert(idx, pragma + "\n")
            offset += 1

            patches.append(Patch(
                transform_kind=TransformKind.OPENMP_OFFLOAD,
                description=f"Add OpenMP target offload at line {lineno}",
                original_snippet=m.group(0).strip(),
                optimized_snippet=pragma + "\n" + m.group(0).strip(),
                start_line=lineno, end_line=lineno,
                rationale=(
                    f"Target GPU: {ctx.hardware.gpu.name if ctx.hardware.gpu else 'unknown'} "
                    f"(CC {cc}). Offloads loop to "
                    f"{ctx.hardware.gpu.sm_count if ctx.hardware.gpu else '?'} SMs. "
                    f"Arrays mapped: {', '.join(arrays)}. Verify array extents "
                    "match the loop trip count for multi-dimensional access."
                ),
                expected_speedup="5–50× (data-transfer dependent)",
            ))

        if not patches:
            return None
        return "".join(lines), patches


# ═══════════════════════════════════════════════════════════════════════════════
# Rule 4 — Hoist loop-invariant division → reciprocal
# ═══════════════════════════════════════════════════════════════════════════════

# Pattern: `/ <identifier>` or `/ (expression)` inside a loop body
_DIV_LOOP = re.compile(
    r"(?P<loop>for\s*\([^{]+\)\s*\{(?:[^{}]|\{[^{}]*\})*\})",
    re.DOTALL,
)
# A divisor we can safely hoist must be a plain scalar identifier that is NOT:
#   - a C keyword / type name (double, float, int, ...)
#   - immediately followed by '[' (array subscript → not loop-invariant)
#   - immediately followed by '(' (function call)
#   - the loop induction variable
# We deliberately do NOT match expressions, casts, or member access.
_C_KEYWORDS = {
    "double", "float", "int", "long", "short", "char", "void", "const",
    "unsigned", "signed", "size_t", "static", "struct", "union", "enum",
    "return", "sizeof", "if", "else", "for", "while", "do",
}
_DIV_BY_SCALAR = re.compile(
    r"/\s*(?P<divisor>[A-Za-z_]\w*)\b(?!\s*[\[\(=*/.])"
)


class DivisionHoistRule(TransformRule):
    """
    Hoist ``/ divisor`` in a loop to ``inv_divisor = 1.0 / divisor; … * inv_divisor``.

    Only applies when the divisor is loop-invariant (an identifier, not a
    loop-variable-dependent expression).
    """

    supported_languages = {"c", "cpp"}

    @property
    def name(self) -> str:
        return "division_hoist"

    @property
    def transform_kind(self) -> TransformKind:
        return TransformKind.STRENGTH_REDUCTION

    def applies(self, ctx: RuleContext) -> bool:
        if ctx.language not in self.supported_languages:
            return False
        return any(f.kind == FindingKind.DIVISION_IN_LOOP for f in ctx.findings)

    def apply(self, ctx: RuleContext) -> Optional[tuple[str, list[Patch]]]:
        patches: list[Patch] = []
        source = ctx.source

        for loop_m in reversed(list(_DIV_LOOP.finditer(source))):
            raw_loop_body = loop_m.group("loop")
            # Strip comments and string/char literals so we never treat tokens
            # inside `/* I/O */` or "a/b" as real division divisors.
            loop_body = re.sub(r"/\*.*?\*/", " ", raw_loop_body, flags=re.DOTALL)
            loop_body = re.sub(r"//[^\n]*", " ", loop_body)
            loop_body = re.sub(r'"(?:[^"\\]|\\.)*"', '""', loop_body)
            loop_body = re.sub(r"'(?:[^'\\]|\\.)'", "' '", loop_body)
            loop_lineno = _line_of(source, loop_m)

            # Identify the loop induction variable.
            loop_var_m = re.search(r"for\s*\(\s*\w+\s+(\w+)\s*=", loop_body)
            loop_var = loop_var_m.group(1) if loop_var_m else None

            # Collect candidate scalar divisors.
            divisors: set[str] = set()
            for div_m in _DIV_BY_SCALAR.finditer(loop_body):
                d = div_m.group("divisor").strip()
                if d == loop_var:
                    continue
                if d in _C_KEYWORDS:                 # never a real variable
                    continue
                if d.isdigit():
                    continue
                # Reject if it's assigned anywhere in the loop body (not invariant)
                if re.search(rf"\b{re.escape(d)}\s*(?:=|\+\+|--|\+=|-=|\*=|/=)", loop_body):
                    continue
                # Reject if it ever appears subscripted/called (so `h[i]` / `f()`)
                if re.search(rf"\b{re.escape(d)}\s*[\[\(]", loop_body):
                    continue
                divisors.add(d)

            if not divisors:
                continue

            # Determine indentation of the loop for clean insertion.
            line_start = source.rfind("\n", 0, loop_m.start()) + 1
            indent = source[line_start: loop_m.start()]
            if indent.strip():        # loop not at line start; default indent
                indent = ""

            # Build reciprocal declarations (valid C: divisor is a scalar).
            inv_decls = "".join(
                f"{indent}const double inv_{d} = 1.0 / {d};\n"
                for d in sorted(divisors)
            )

            # Apply the substitution to the RAW body so comments/strings are
            # preserved. We only rewrite `/ divisor` where divisor was validated
            # above as a loop-invariant scalar. To avoid touching occurrences
            # inside comments, we rewrite on a comment-masked copy and splice.
            new_body = raw_loop_body
            for d in sorted(divisors):
                new_body = re.sub(
                    rf"/\s*{re.escape(d)}\b(?!\s*[\[\(=*/.])",
                    f"* inv_{d}",
                    new_body,
                )

            new_loop = inv_decls + new_body

            source = source[:loop_m.start()] + new_loop + source[loop_m.end():]

            patches.append(Patch(
                transform_kind=TransformKind.STRENGTH_REDUCTION,
                description=f"Hoist division by {sorted(divisors)} before loop at line {loop_lineno}",
                original_snippet=loop_body[:200],
                optimized_snippet=new_loop[:200],
                start_line=loop_lineno,
                end_line=loop_lineno + loop_body.count("\n"),
                rationale=(
                    "Division is 4–30× slower than multiplication on modern FPUs. "
                    "Precomputing the reciprocal of a loop-invariant scalar divisor "
                    "eliminates the per-iteration division."
                ),
                expected_speedup="1.2–3×",
            ))
            break   # one loop per pass to keep diffs readable

        if not patches:
            return None
        return source, patches


# ═══════════════════════════════════════════════════════════════════════════════
# Rule 5 — MPI blocking → non-blocking
# ═══════════════════════════════════════════════════════════════════════════════

_MPI_SEND = re.compile(
    r"(MPI_Send\s*\((?:[^;]+)\);)",
    re.DOTALL,
)
_MPI_RECV = re.compile(
    r"(MPI_Recv\s*\((?:[^;]+)\);)",
    re.DOTALL,
)


def _matching_brace(source: str, opening: int) -> int:
    """Return the matching closing brace, ignoring comments and literals."""
    depth = 0
    i = opening
    state = "code"

    while i < len(source):
        ch = source[i]
        nxt = source[i + 1] if i + 1 < len(source) else ""

        if state == "code":
            if ch == "/" and nxt == "/":
                state = "line_comment"
                i += 2
                continue
            if ch == "/" and nxt == "*":
                state = "block_comment"
                i += 2
                continue
            if ch == '"':
                state = "string"
            elif ch == "'":
                state = "char"
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i
        elif state == "line_comment":
            if ch == "\n":
                state = "code"
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                state = "code"
                i += 2
                continue
        elif state in ("string", "char"):
            if ch == "\\":
                i += 2
                continue
            if (state == "string" and ch == '"') or (
                state == "char" and ch == "'"
            ):
                state = "code"

        i += 1

    return -1


def _make_nonblocking_c(source: str) -> tuple[str, int]:
    """Convert MPI_Send/Recv calls in one unambiguous function to non-blocking calls."""
    calls = []
    for pattern, old_name, new_name, remove_status in (
        (_MPI_SEND, "MPI_Send(", "MPI_Isend(", False),
        (_MPI_RECV, "MPI_Recv(", "MPI_Irecv(", True),
    ):
        calls.extend(
            (match.start(), match.end(), match.group(1), old_name, new_name, remove_status)
            for match in pattern.finditer(source)
        )

    if not calls:
        return source, 0

    first_call = min(calls, key=lambda item: item[0])[0]

    # Find brace pairs and select the smallest enclosing scope that contains
    # the first MPI call. Refuse ambiguous or multi-function transformations.
    stack = []
    enclosing = []
    state = "code"
    i = 0
    while i < len(source):
        ch = source[i]
        nxt = source[i + 1] if i + 1 < len(source) else ""
        if state == "code":
            if ch == "/" and nxt == "/":
                state = "line_comment"
                i += 2
                continue
            if ch == "/" and nxt == "*":
                state = "block_comment"
                i += 2
                continue
            if ch == '"':
                state = "string"
            elif ch == "'":
                state = "char"
            elif ch == "{":
                stack.append(i)
            elif ch == "}":
                if stack:
                    opening = stack.pop()
                    if opening < first_call < i:
                        enclosing.append((opening, i))
        elif state == "line_comment":
            if ch == "\n":
                state = "code"
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                state = "code"
                i += 2
                continue
        elif state in ("string", "char"):
            if ch == "\\":
                i += 2
                continue
            if (state == "string" and ch == '"') or (state == "char" and ch == "'"):
                state = "code"
        i += 1

    if not enclosing:
        return source, 0

    # Find the nearest enclosing brace that looks like a function body,
    # skipping nested control-flow blocks such as if/for/while.
    signature_pattern = re.compile(
        r"\b([A-Za-z_]\w*)\s*\([^;{}]*\)\s*(?:const\s*)?$"
    )
    control_words = {"if", "for", "while", "switch", "catch"}
    function_scope = None

    for candidate_opening, candidate_closing in sorted(
        enclosing, key=lambda pair: pair[0], reverse=True
    ):
        prefix = source[:candidate_opening].rstrip()
        match = signature_pattern.search(prefix)
        if match and match.group(1) not in control_words:
            function_scope = (candidate_opening, candidate_closing)
            break

    if function_scope is None:
        return source, 0

    opening, closing = function_scope
    # Refuse partial transformations if calls span different function scopes.
    if any(not (opening < item[0] < closing) for item in calls):
        return source, 0

    request_count = len(calls)
    decl = (
        f"\n    MPI_Request req[{request_count}];"
        f"\n    MPI_Status  stat[{request_count}];\n"
    )
    waitall = f"\n    MPI_Waitall({request_count}, req, stat);\n"

    # Replace by original offsets, right to left, so identical call text
    # cannot redirect a replacement to a different occurrence.
    new_source = source
    for index, (start, end, call, old_name, new_name, remove_status) in enumerate(
        sorted(calls, key=lambda item: item[0], reverse=True)
    ):
        new_call = call.replace(old_name, new_name, 1)
        if remove_status:
            new_call = re.sub(r",\s*MPI_STATUS_IGNORE", "", new_call)
        new_call = re.sub(r"\)\s*;$", f", &req[{index}]);", new_call)
        new_source = new_source[:start] + new_call + new_source[end:]

    # Insert declarations and wait at safe positions in the selected function.
    opening = source.find("{", opening, opening + 1)
    if opening == -1:
        return source, 0
    new_opening = opening
    closing = _matching_brace(new_source, new_opening)
    if closing == -1:
        return source, 0

    new_source = new_source[:new_opening + 1] + decl + new_source[new_opening + 1:]
    closing = _matching_brace(new_source, new_opening)
    if closing == -1:
        return source, 0

    body_start = new_opening + 1
    body = new_source[body_start:closing]
    return_matches = list(re.finditer(r"\breturn\b", body))
    return_lines = list(re.finditer(r"(?m)^([ \t]*)return\b", body))

    # Fail closed if any return is not a standalone statement line.
    # This avoids inserting waits into ambiguous control flow.
    if len(return_matches) != len(return_lines):
        return source, 0

    # Wait before every explicit return, processing bottom-up so offsets
    # remain valid. Preserve the indentation of each return statement.
    for match in reversed(return_lines):
        indent = match.group(1)
        line_start = match.start()
        insertion = f"{indent}MPI_Waitall({request_count}, req, stat);\n"
        body = body[:line_start] + insertion + body[line_start:]

    # Also wait on normal fall-through paths.
    body = body.rstrip() + f"\n    MPI_Waitall({request_count}, req, stat);\n"
    new_source = new_source[:body_start] + body + new_source[closing:]
    return new_source, request_count


class MPINonBlockingRule(TransformRule):
    """
    Replace ``MPI_Send/MPI_Recv`` with ``MPI_Isend/MPI_Irecv`` + ``MPI_Waitall``.

    This allows the CPU to do useful work while communication is in flight.
    """

    supported_languages = {"c", "cpp"}

    @property
    def name(self) -> str:
        return "mpi_nonblocking"

    @property
    def transform_kind(self) -> TransformKind:
        return TransformKind.MPI_NONBLOCKING

    def applies(self, ctx: RuleContext) -> bool:
        if ctx.language not in self.supported_languages:
            return False
        if not (_MPI_SEND.search(ctx.source) or _MPI_RECV.search(ctx.source)):
            return False
        # Only transform when mpi.h is unconditionally included. If MPI calls
        # are inside an #ifdef USE_MPI block but the declaration injected by
        # _make_nonblocking_c (MPI_Request/MPI_Status) lands outside it, the
        # resulting code won't compile without the USE_MPI define. Detect this
        # by checking that the #include <mpi.h> is not preceded by an #ifdef on
        # the same or immediately prior line.
        mpi_include = re.search(
            r'^[ \t]*#\s*include\s*[<"]mpi\.h[>"]',
            ctx.source,
            re.MULTILINE,
        )
        if not mpi_include:
            return False
        # Reject includes that are actually nested inside a conditional block.
        directives = re.findall(
            r'^\s*#\s*(if|ifdef|ifndef|endif)\b[^\n]*',
            ctx.source[:mpi_include.start()],
            re.MULTILINE,
        )
        conditional_depth = 0
        for keyword in directives:
            if keyword in {"if", "ifdef", "ifndef"}:
                conditional_depth += 1
            elif conditional_depth:
                conditional_depth -= 1
        if conditional_depth:
            return False
        return True

    def apply(self, ctx: RuleContext) -> Optional[tuple[str, list[Patch]]]:
        # Direct callers must obey the same safety checks as rule selection.
        if not self.applies(ctx):
            return None

        new_source, n_replaced = _make_nonblocking_c(ctx.source)
        if n_replaced == 0 or new_source == ctx.source:
            return None
        patches = [Patch(
            transform_kind=TransformKind.MPI_NONBLOCKING,
            description=f"Convert {n_replaced} blocking MPI call(s) to non-blocking",
            original_snippet="MPI_Send/MPI_Recv calls",
            optimized_snippet="MPI_Isend/MPI_Irecv + MPI_Waitall",
            start_line=1, end_line=len(ctx.source.splitlines()),
            rationale=(
                "Non-blocking MPI allows CPU compute to overlap with network transfer. "
                "Typical overlap ratio: 40–80% of communication latency hidden."
            ),
            expected_speedup="1.3–2× on communication-bound codes",
        )]
        return new_source, patches


# ═══════════════════════════════════════════════════════════════════════════════
# Rule 6 — Loop tiling for triple-nested loops
# ═══════════════════════════════════════════════════════════════════════════════

_TRIPLE_NEST = re.compile(
    r"(?P<indent1>\s*)for\s*\([^;]+;\s*\w+\s*<\s*(?P<N1>\w+)\s*;[^)]+\)\s*\{"
    r"\s*(?P<indent2>)for\s*\([^;]+;\s*\w+\s*<\s*(?P<N2>\w+)\s*;[^)]+\)\s*\{"
    r"\s*(?P<indent3>)for\s*\([^;]+;\s*\w+\s*<\s*(?P<N3>\w+)\s*;[^)]+\)\s*\{",
    re.DOTALL,
)


def _compute_tile_size(hw: "HardwareProfile") -> int:
    """Estimate a good tile size from L1 cache size."""
    # Tile so that 3 tiles fit in L1d: tile = floor(cbrt(L1d_bytes / sizeof(double)))
    import math
    l1_bytes  = hw.l1d_kb * 1024
    tile_fp64 = int(math.floor((l1_bytes / 8) ** (1 / 3)))
    # Round down to power of 2
    return max(8, 1 << (tile_fp64.bit_length() - 1))


class LoopTilingRule(TransformRule):
    """
    Add loop tiling (blocking) to the first triple-nested loop found.

    Generates a tiled version with configurable TILE size derived from L1 cache.
    """

    supported_languages = {"c", "cpp"}

    @property
    def name(self) -> str:
        return "loop_tiling"

    @property
    def transform_kind(self) -> TransformKind:
        return TransformKind.LOOP_TILING

    def applies(self, ctx: RuleContext) -> bool:
        if ctx.language not in self.supported_languages:
            return False
        has_finding = any(
            f.kind == FindingKind.LOOP_TILING_OPPORTUNITY for f in ctx.findings
        )
        return has_finding or bool(_TRIPLE_NEST.search(ctx.source))

    def apply(self, ctx: RuleContext) -> Optional[tuple[str, list[Patch]]]:
        m = _TRIPLE_NEST.search(ctx.source)
        if not m:
            return None

        tile = _compute_tile_size(ctx.hardware)
        lineno = _line_of(ctx.source, m)

        loops = re.findall(r"for\s*\(\s*\w+\s+(\w+)\s*=", m.group(0))
        if len(loops) < 3:
            return None
        i = loops[0]
        n1 = m.group("N1")

        # Strip-mine ONLY the outermost loop. This converts
        #     for (i = 0; i < N1; i++) { <nest> }
        # into
        #     for (ii = 0; ii < N1; ii += TILE)
        #     for (i = ii; i < ii+TILE && i < N1; i++) { <nest> }
        # This adds exactly ONE new loop header and NO extra braces, so brace
        # balance is preserved exactly (the original body/braces are untouched).
        # Tiling the inner loops too would require restructuring the body, which
        # cannot be done safely by text rewriting, so we keep this conservative
        # and correct rather than aggressive and broken.
        outer_re = re.compile(
            rf"for\s*\(\s*(?:int|long|size_t)\s+{re.escape(i)}\s*=\s*0\s*;\s*"
            rf"{re.escape(i)}\s*<\s*{re.escape(n1)}\s*;\s*(?:{re.escape(i)}\s*\+\+|\+\+\s*{re.escape(i)})\s*\)"
        )
        om = outer_re.search(ctx.source)
        if not om:
            return None

        line_start = ctx.source.rfind("\n", 0, om.start()) + 1
        lead = ctx.source[line_start:om.start()]
        indent = lead if not lead.strip() else ""

        replacement = (
            f"/* PerfLens loop tiling (strip-mine outer loop): "
            f"L1d={ctx.hardware.l1d_kb}KB -> TILE={tile} */\n"
            f"{indent}for (int {i}i = 0; {i}i < {n1}; {i}i += TILE)\n"
            f"{indent}for (int {i} = {i}i; {i} < {i}i + TILE && {i} < {n1}; {i}++)"
        )

        new_source = ctx.source[:om.start()] + replacement + ctx.source[om.end():]

        # TILE macro must be a top-level directive on its own line.
        if "#define TILE" not in new_source:
            define_line = f"#define TILE {tile}\n"
            inc = list(re.finditer(r"^#\s*include[^\n]*\n", new_source, re.MULTILINE))
            if inc:
                pos = inc[-1].end()
                new_source = new_source[:pos] + define_line + new_source[pos:]
            else:
                new_source = define_line + new_source

        if new_source == ctx.source:
            return None

        return new_source, [Patch(
            transform_kind=TransformKind.LOOP_TILING,
            description=f"Strip-mine outer loop at line {lineno} with TILE={tile}",
            original_snippet=om.group(0)[:200],
            optimized_snippet=replacement[:200],
            start_line=lineno,
            end_line=lineno,
            rationale=(
                f"L1d={ctx.hardware.l1d_kb}KB -> tile={tile}. Strip-mining the "
                "outer loop improves cache locality while preserving loop "
                "semantics and brace structure exactly."
            ),
            expected_speedup="1.5–4×",
            metadata={"tile_size": tile},
        )]
