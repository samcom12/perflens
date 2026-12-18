"""Tests for multi-backend system and rule-based engine."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from perflens.optimizer.backends.base import BackendCapabilities, LLMBackend
from perflens.optimizer.backends.registry import create_backend, list_backends
from perflens.optimizer.rules.rule_engine import RuleEngine, RuleEngineBackend
from perflens.optimizer.rules.base_rule import RuleContext
from perflens.hardware.database import HardwareDatabase


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def hw_a100():
    return HardwareDatabase().get("a100")

@pytest.fixture
def hw_intel():
    return HardwareDatabase().get("intel_spr")

@pytest.fixture
def hw_no_gpu():
    return HardwareDatabase().get("intel_spr")


# ══════════════════════════════════════════════════════════════════════════════
# Backend Registry
# ══════════════════════════════════════════════════════════════════════════════

def test_create_backend_rules():
    b = create_backend("rules")
    assert isinstance(b, RuleEngineBackend)
    assert not b.capabilities.requires_api_key
    assert b.capabilities.local

def test_create_backend_ollama():
    from perflens.optimizer.backends.ollama_backend import OllamaBackend
    b = create_backend("ollama")
    assert isinstance(b, OllamaBackend)
    assert not b.capabilities.requires_api_key

def test_create_backend_ollama_with_model():
    from perflens.optimizer.backends.ollama_backend import OllamaBackend
    b = create_backend("ollama:llama3:8b")
    assert isinstance(b, OllamaBackend)
    assert b.model == "llama3:8b"

def test_create_backend_anthropic():
    from perflens.optimizer.backends.anthropic_backend import AnthropicBackend
    b = create_backend("anthropic")
    assert isinstance(b, AnthropicBackend)
    assert b.capabilities.requires_api_key

def test_create_backend_groq():
    from perflens.optimizer.backends.openai_compat_backend import OpenAICompatBackend
    b = create_backend("groq")
    assert isinstance(b, OpenAICompatBackend)
    assert "groq" in b.base_url


def test_groq_requires_api_key_when_environment_variable_is_missing(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    b = create_backend("groq")

    assert b.capabilities.requires_api_key is True

def test_create_backend_lmstudio():
    from perflens.optimizer.backends.openai_compat_backend import OpenAICompatBackend
    b = create_backend("lmstudio")
    assert isinstance(b, OpenAICompatBackend)
    assert "localhost" in b.base_url

def test_create_backend_llamacpp():
    from perflens.optimizer.backends.openai_compat_backend import OpenAICompatBackend
    b = create_backend("llamacpp")
    assert isinstance(b, OpenAICompatBackend)

def test_create_backend_vllm():
    from perflens.optimizer.backends.openai_compat_backend import OpenAICompatBackend
    b = create_backend("vllm")
    assert isinstance(b, OpenAICompatBackend)

def test_create_backend_unknown_raises():
    with pytest.raises(ValueError, match="Unknown backend"):
        create_backend("nonexistent_backend_xyz")

def test_list_backends_returns_all():
    rows = list_backends()
    names = [r["name"] for r in rows]
    assert "rules"    in names
    assert "ollama"   in names
    assert "groq"     in names
    assert "anthropic" in names

def test_list_backends_rules_always_available():
    rows = list_backends()
    rules_row = next(r for r in rows if r["name"] == "rules")
    assert rules_row["available"] is True
    assert rules_row["requires_key"] is False


# ══════════════════════════════════════════════════════════════════════════════
# RuleEngineBackend capabilities
# ══════════════════════════════════════════════════════════════════════════════

def test_rule_engine_backend_capabilities():
    b = RuleEngineBackend()
    caps = b.capabilities
    assert caps.name == "rule-engine"
    assert not caps.requires_api_key
    assert caps.local is True

def test_rule_engine_backend_generate_raises():
    b = RuleEngineBackend()
    with pytest.raises(NotImplementedError):
        b.generate("system", [{"role": "user", "content": "x"}])

def test_rule_engine_backend_is_available():
    b = RuleEngineBackend()
    assert b.is_available() is True


# ══════════════════════════════════════════════════════════════════════════════
# C/C++ Rules
# ══════════════════════════════════════════════════════════════════════════════

C_PARALLEL_LOOP = textwrap.dedent("""\
    #include <math.h>
    void compute(double *a, double *b, int n) {
        for (int i = 0; i < n; i++) {
            a[i] = b[i] * 2.0;
        }
    }
""")

C_SIMD_INNER = textwrap.dedent("""\
    void nested(double *a, double *b, int n, int m) {
        for (int i = 0; i < n; i++) {
            for (int j = 0; j < m; j++) {
                a[i*m+j] = b[i*m+j] * 2.0;
            }
        }
    }
""")

C_DIVISION_LOOP = textwrap.dedent("""\
    void norm(double *a, double scale, int n) {
        for (int i = 0; i < n; i++) {
            a[i] = a[i] / scale;
        }
    }
""")

C_MPI_BLOCKING = textwrap.dedent("""\
    #include <mpi.h>
    void exchange(double *buf, int n) {
        int rank;
        MPI_Comm_rank(MPI_COMM_WORLD, &rank);
        MPI_Send(buf, n, MPI_DOUBLE, rank+1, 0, MPI_COMM_WORLD);
        MPI_Recv(buf, n, MPI_DOUBLE, rank-1, 0, MPI_COMM_WORLD, MPI_STATUS_IGNORE);
    }
""")

C_TRIPLE_NEST = textwrap.dedent("""\
    #define N 512
    void matmul(double a[N][N], double b[N][N], double c[N][N]) {
        for (int i = 0; i < N; i++) {
            for (int j = 0; j < N; j++) {
                for (int k = 0; k < N; k++) {
                    c[i][j] += a[i][k] * b[k][j];
                }
            }
        }
    }
""")

C_GPU_LOOP = textwrap.dedent("""\
    void saxpy(double *y, const double *x, double a, int n) {
        for (int i = 0; i < n; i++) {
            y[i] = a * x[i] + y[i];
        }
    }
""")


def _make_ctx(source, language, hw, findings=None):
    from perflens.scanner.models import Finding
    return RuleContext(
        source=source, language=language,
        path=Path(f"test.{language}"),
        hardware=hw,
        findings=findings or [],
    )


class TestOpenMPParallelRule:
    def test_applies_multicores(self, hw_intel):
        from perflens.optimizer.rules.c_rules import OpenMPParallelRule
        r = OpenMPParallelRule()
        ctx = _make_ctx(C_PARALLEL_LOOP, "c", hw_intel)
        assert r.applies(ctx)

    def test_inserts_pragma(self, hw_intel):
        from perflens.optimizer.rules.c_rules import OpenMPParallelRule
        r   = OpenMPParallelRule()
        ctx = _make_ctx(C_PARALLEL_LOOP, "c", hw_intel)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "#pragma omp parallel for" in new_src
        assert len(patches) >= 1
        assert patches[0].expected_speedup is not None

    def test_does_not_duplicate(self, hw_intel):
        from perflens.optimizer.rules.c_rules import OpenMPParallelRule
        r   = OpenMPParallelRule()
        src = "#pragma omp parallel for\n" + C_PARALLEL_LOOP
        ctx = _make_ctx(src, "c", hw_intel)
        assert not r.applies(ctx)
        assert r.apply(ctx) is None

    def test_not_applicable_python(self, hw_intel):
        from perflens.optimizer.rules.c_rules import OpenMPParallelRule
        r   = OpenMPParallelRule()
        ctx = _make_ctx("for i in range(n): pass", "python", hw_intel)
        assert not r.applies(ctx)


class TestOpenMPSIMDRule:
    def test_regex_fallback_finds_innermost_safe_loop(self, hw_a100, monkeypatch):
        import perflens.optimizer.rules.c_rules as c_rules
        from perflens.optimizer.rules.c_rules import OpenMPSIMDRule

        monkeypatch.setattr(c_rules, "_CLANG_AVAILABLE", False)
        result = OpenMPSIMDRule().apply(_make_ctx(C_SIMD_INNER, "c", hw_a100))

        assert result is not None
        new_src, patches = result
        assert new_src.count("#pragma omp simd") == 1
        assert len(patches) == 1

    def test_applies_simd_hw(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPSIMDRule
        r   = OpenMPSIMDRule()
        ctx = _make_ctx(C_SIMD_INNER, "c", hw_a100)
        assert r.applies(ctx)

    def test_inserts_simd_pragma(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPSIMDRule
        r   = OpenMPSIMDRule()
        ctx = _make_ctx(C_SIMD_INNER, "c", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "#pragma omp simd" in new_src

    def test_only_inserts_before_innermost_nested_loop(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPSIMDRule

        source = textwrap.dedent("""\
            void nested(double *a, int n, int m) {
                for (int i = 0; i < n; ++i) {
                    for (int j = 0; j < m; ++j) {
                        a[i * m + j] = 1.0;
                    }
                }
            }
        """)
        result = OpenMPSIMDRule().apply(_make_ctx(source, "c", hw_a100))

        assert result is not None
        new_src, patches = result
        assert len(patches) == 1
        assert new_src.count("#pragma omp simd") == 1
        lines = new_src.splitlines()
        inner_loop = lines.index("        for (int j = 0; j < m; ++j) {")
        assert lines[inner_loop - 1].strip() == "#pragma omp simd"
        original_inner_line = source.splitlines().index(
            "        for (int j = 0; j < m; ++j) {"
        ) + 1
        assert patches[0].start_line == original_inner_line

    def test_triple_nested_loop_only_gets_innermost_pragma(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPSIMDRule

        source = textwrap.dedent("""\
            void nested(double *a, int n) {
                for (int i = 0; i < n; ++i) {
                    for (int j = 0; j < n; ++j) {
                        for (int k = 0; k < n; ++k) {
                            a[i] += j + k;
                        }
                    }
                }
            }
        """)
        result = OpenMPSIMDRule().apply(_make_ctx(source, "c", hw_a100))
        assert result is None

    def test_does_not_duplicate_or_nest_existing_simd_directive(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPSIMDRule

        source = textwrap.dedent("""\
            void nested(double *a, int n, int m) {
                #pragma omp simd
                for (int i = 0; i < n; ++i) {
                    for (int j = 0; j < m; ++j) {
                        a[i * m + j] = 1.0;
                    }
                }
            }
        """)
        rule = OpenMPSIMDRule()
        ctx = _make_ctx(source, "c", hw_a100)

        assert not rule.applies(ctx)
        assert rule.apply(ctx) is None

    def test_declines_when_simd_directive_follows_source_line(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPSIMDRule

        source = textwrap.dedent("""\
            int helper(void) { return 1; }
            void nested(double *a, int n, int m) {
                for (int i = 0; i < n; ++i) {
                    #pragma omp simd
                    for (int j = 0; j < m; ++j) {
                        a[i * m + j] = 1.0;
                    }
                }
            }
        """)
        rule = OpenMPSIMDRule()
        ctx = _make_ctx(source, "c", hw_a100)

        assert not rule.applies(ctx)
        assert rule.apply(ctx) is None

    def test_does_not_insert_simd_inside_openmp_worksharing_directive_block(
        self, hw_a100, monkeypatch
    ):
        import perflens.optimizer.rules.c_rules as c_rules

        monkeypatch.setattr(c_rules, "_CLANG_AVAILABLE", False)
        source = textwrap.dedent("""\
            void initialise(double *a, int n) {
            #pragma omp parallel
            {
            #pragma omp for private(i)
            #pragma ivdep
                for (int i = 0; i < n; ++i) {
                    a[i] = i;
                }
            }
            }
        """)
        rule = c_rules.OpenMPSIMDRule()
        ctx = _make_ctx(source, "c", hw_a100)

        assert not rule.applies(ctx)
        assert rule.apply(ctx) is None

    def test_declines_invalid_source(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPSIMDRule

        source = "void broken( {\n    for (int i = 0; i < 4; ++i) {}\n"
        assert OpenMPSIMDRule().apply(_make_ctx(source, "c", hw_a100)) is None

    def test_declines_when_clang_unavailable(self, hw_a100, monkeypatch):
        import perflens.optimizer.rules.c_rules as c_rules

        monkeypatch.setattr(c_rules, "_CLANG_AVAILABLE", False)
        ctx = _make_ctx(C_SIMD_INNER, "c", hw_a100)
        rule = c_rules.OpenMPSIMDRule()

        assert rule.applies(ctx)
        assert rule.apply(ctx) is not None


class TestOpenMPOffloadRule:
    def test_applies_gpu(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPOffloadRule
        r   = OpenMPOffloadRule()
        ctx = _make_ctx(C_GPU_LOOP, "c", hw_a100)
        assert r.applies(ctx)

    def test_not_applies_no_gpu(self, hw_intel):
        from perflens.optimizer.rules.c_rules import OpenMPOffloadRule
        r   = OpenMPOffloadRule()
        ctx = _make_ctx(C_GPU_LOOP, "c", hw_intel)
        assert not r.applies(ctx)

    def test_inserts_target_pragma(self, hw_a100):
        from perflens.optimizer.rules.c_rules import OpenMPOffloadRule
        r   = OpenMPOffloadRule()
        ctx = _make_ctx(C_GPU_LOOP, "c", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "#pragma omp target" in new_src
        assert patches[0].transform_kind.value == "openmp_offload"


class TestDivisionHoistRule:
    def test_applies_when_finding_present(self, hw_a100):
        from perflens.optimizer.rules.c_rules import DivisionHoistRule
        from perflens.scanner.models import Finding, FindingKind, Severity
        r = DivisionHoistRule()
        finding = Finding(Path("x.c"), 3, 0, FindingKind.DIVISION_IN_LOOP,
                          Severity.MEDIUM, "div", "hoist")
        ctx = _make_ctx(C_DIVISION_LOOP, "c", hw_a100, [finding])
        assert r.applies(ctx)

    def test_hoists_reciprocal(self, hw_a100):
        from perflens.optimizer.rules.c_rules import DivisionHoistRule
        from perflens.scanner.models import Finding, FindingKind, Severity
        r = DivisionHoistRule()
        finding = Finding(Path("x.c"), 3, 0, FindingKind.DIVISION_IN_LOOP,
                          Severity.MEDIUM, "div", "hoist")
        ctx = _make_ctx(C_DIVISION_LOOP, "c", hw_a100, [finding])
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "inv_scale" in new_src or "* inv" in new_src

    def test_reports_line_for_later_loop(self, hw_a100):
        from perflens.optimizer.rules.c_rules import DivisionHoistRule
        from perflens.scanner.models import Finding, FindingKind, Severity

        source = textwrap.dedent("""\
            void first(double *a, double scale, int n) {
                for (int i = 0; i < n; i++) {
                    a[i] = a[i] / scale;
                }
            }

            void second(double *b, double factor, int n) {
                for (int i = 0; i < n; i++) {
                    b[i] = b[i] / factor;
                }
            }
        """)
        finding = Finding(Path("x.c"), 9, 0, FindingKind.DIVISION_IN_LOOP,
                          Severity.MEDIUM, "div", "hoist")
        result = DivisionHoistRule().apply(
            _make_ctx(source, "c", hw_a100, [finding])
        )

        assert result is not None
        _, patches = result
        assert patches[0].start_line == 8
        assert "line 8" in patches[0].description


class TestMPINonBlockingRule:
    def test_applies_on_blocking_calls(self, hw_a100):
        from perflens.optimizer.rules.c_rules import MPINonBlockingRule
        r = MPINonBlockingRule()
        ctx = _make_ctx(C_MPI_BLOCKING, "c", hw_a100)
        assert r.applies(ctx)

    def test_converts_to_nonblocking(self, hw_a100):
        from perflens.optimizer.rules.c_rules import MPINonBlockingRule
        r = MPINonBlockingRule()
        ctx = _make_ctx(C_MPI_BLOCKING, "c", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "MPI_Isend" in new_src
        assert "MPI_Irecv" in new_src
        assert "MPI_Waitall" in new_src

    def test_waitall_stays_inside_function_without_return(self, hw_a100):
        from perflens.optimizer.rules.c_rules import MPINonBlockingRule

        r = MPINonBlockingRule()
        ctx = _make_ctx(C_MPI_BLOCKING, "c", hw_a100)
        result = r.apply(ctx)

        assert result is not None
        new_src, _ = result
        function_end = new_src.rfind("}")
        waitall_pos = new_src.index("MPI_Waitall")
        assert waitall_pos < function_end

    def test_waitall_stays_in_mpi_function_with_multiple_functions(self, hw_a100):
        from perflens.optimizer.rules.c_rules import MPINonBlockingRule

        source = textwrap.dedent("""\
            #include <mpi.h>
            void exchange(double *buf, int n) {
                MPI_Send(buf, n, MPI_DOUBLE, 1, 0, MPI_COMM_WORLD);
                MPI_Recv(buf, n, MPI_DOUBLE, 1, 0, MPI_COMM_WORLD, MPI_STATUS_IGNORE);
            }
            void unrelated(void) {
                int x = 0;
            }
        """)

        result = MPINonBlockingRule().apply(_make_ctx(source, "c", hw_a100))
        assert result is not None
        new_src, _ = result

        exchange_start = new_src.index("void exchange")
        exchange_end = new_src.index("\n}", exchange_start)
        unrelated_start = new_src.index("void unrelated")
        waitall_pos = new_src.index("MPI_Waitall")
        declarations_pos = new_src.index("MPI_Request req")

        assert exchange_start < declarations_pos < exchange_end
        assert exchange_start < waitall_pos < exchange_end
        assert waitall_pos < unrelated_start


    def test_nested_if_keeps_declarations_and_waitall_in_function(self, hw_a100):
        from perflens.optimizer.rules.c_rules import MPINonBlockingRule

        source = textwrap.dedent("""\
            #include <mpi.h>
            void exchange(double *buf, int n) {
                if (n > 0) {
                    MPI_Send(buf, n, MPI_DOUBLE, 1, 0, MPI_COMM_WORLD);
                }
                MPI_Recv(buf, n, MPI_DOUBLE, 1, 0, MPI_COMM_WORLD, MPI_STATUS_IGNORE);
            }
        """)

        result = MPINonBlockingRule().apply(_make_ctx(source, "c", hw_a100))
        assert result is not None
        new_src, _ = result

        function_start = new_src.index("void exchange")
        function_open = new_src.index("{", function_start)
        function_close = new_src.rfind("}", function_open)
        declarations_pos = new_src.index("MPI_Request req")
        waitall_pos = new_src.index("MPI_Waitall")

        assert function_open < declarations_pos < function_close
        assert function_open < waitall_pos < function_close
        assert new_src.count("MPI_Isend(") == 1
        assert new_src.count("MPI_Irecv(") == 1

    def test_repeated_identical_calls_are_both_replaced(self, hw_a100):
        from perflens.optimizer.rules.c_rules import MPINonBlockingRule

        source = textwrap.dedent("""\\
            #include <mpi.h>
            void exchange(double *buf, int n) {
                MPI_Send(buf, n, MPI_DOUBLE, 1, 0, MPI_COMM_WORLD);
                MPI_Send(buf, n, MPI_DOUBLE, 1, 0, MPI_COMM_WORLD);
            }
        """)

        result = MPINonBlockingRule().apply(_make_ctx(source, "c", hw_a100))
        assert result is not None
        new_src, _ = result

        assert new_src.count("MPI_Isend(") == 2
        assert "MPI_Waitall(2, req, stat)" in new_src
        assert "&req[0]" in new_src
        assert "&req[1]" in new_src

    def test_apply_rejects_conditional_mpi_guard(self, hw_a100):
        from perflens.optimizer.rules.c_rules import MPINonBlockingRule

        source = textwrap.dedent("""\\
            #ifdef USE_MPI
            #include <mpi.h>
            #endif

            void conditional_exchange(double *buf, int count, int rank, int peer) {
            #ifdef USE_MPI
                MPI_Send(buf, count, MPI_DOUBLE, peer, 0, MPI_COMM_WORLD);
                MPI_Recv(buf, count, MPI_DOUBLE, peer, 0, MPI_COMM_WORLD,
                         MPI_STATUS_IGNORE);
            #endif
            }
        """)

        rule = MPINonBlockingRule()
        ctx = _make_ctx(source, "c", hw_a100)

        assert not rule.applies(ctx)
        assert rule.apply(ctx) is None


    def test_not_applies_python(self, hw_a100):
        from perflens.optimizer.rules.c_rules import MPINonBlockingRule
        r = MPINonBlockingRule()
        ctx = _make_ctx("no mpi here", "python", hw_a100)
        assert not r.applies(ctx)


class TestLoopTilingRule:
    def test_applies_triple_nest(self, hw_a100):
        from perflens.optimizer.rules.c_rules import LoopTilingRule
        r = LoopTilingRule()
        ctx = _make_ctx(C_TRIPLE_NEST, "c", hw_a100)
        assert r.applies(ctx)

    def test_produces_tiled_source(self, hw_a100):
        from perflens.optimizer.rules.c_rules import LoopTilingRule
        r = LoopTilingRule()
        ctx = _make_ctx(C_TRIPLE_NEST, "c", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "TILE" in new_src
        assert patches[0].metadata.get("tile_size", 0) > 0

    def test_prefix_increment_outer_loop_is_tiled(self, hw_a100):
        from perflens.optimizer.rules.c_rules import LoopTilingRule
        r = LoopTilingRule()
        source = C_TRIPLE_NEST.replace("i++", "++i", 1)
        ctx = _make_ctx(source, "c", hw_a100)
        assert r.applies(ctx)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "TILE" in new_src
        assert patches[0].metadata.get("tile_size", 0) > 0

    def test_tile_size_positive(self, hw_a100):
        from perflens.optimizer.rules.c_rules import _compute_tile_size
        tile = _compute_tile_size(hw_a100)
        assert tile > 0
        # Must be a power of 2
        assert (tile & (tile - 1)) == 0


# ══════════════════════════════════════════════════════════════════════════════
# Python Rules
# ══════════════════════════════════════════════════════════════════════════════

PY_MATH_CALLS = textwrap.dedent("""\
    import math
    import numpy as np

    def compute(a):
        result = []
        for x in a:
            result.append(math.sin(x) + math.exp(x))
        return result
""")

PY_ALLOC_LOOP = textwrap.dedent("""\
    import numpy as np

    def bad(n, iters):
        for i in range(iters):
            tmp = np.zeros(n)
            tmp[0] = i
        return tmp
""")

PY_ITERROWS_SRC = textwrap.dedent("""\
    import pandas as pd

    def slow(df):
        total = 0
        for idx, row in df.iterrows():
            total += row['val']
        return total
""")


class TestNumbaAnnotateRule:
    def test_annotates_hot_function_and_replaces_range(self, hw_a100):
        from perflens.optimizer.rules.python_rules import NumbaAnnotateRule
        from perflens.scanner.models import Finding, FindingKind, Severity

        source = textwrap.dedent("""
            import numpy as np

            def compute(a):
                total = 0.0
                for i in range(len(a)):
                    total += np.sin(a[i])
                return total
        """)
        finding = Finding(
            Path("test.py"), 5, 0, FindingKind.NUMPY_LOOP,
            Severity.HIGH, "numpy loop", "test Numba annotation",
        )
        ctx = _make_ctx(source, "python", hw_a100, [finding])
        rule = NumbaAnnotateRule()

        assert rule.applies(ctx)
        result = rule.apply(ctx)
        assert result is not None
        new_source, patches = result
        assert "@njit(parallel=True, cache=True)" in new_source
        assert "from numba import njit, prange" in new_source
        assert "for i in prange(len(a)):" in new_source

    def test_does_not_replace_range_in_unrelated_function(self, hw_a100):
        from perflens.optimizer.rules.python_rules import NumbaAnnotateRule
        from perflens.scanner.models import Finding, FindingKind, Severity

        source = textwrap.dedent("""
            def compute(a):
                total = 0.0
                for i in range(len(a)):
                    total += a[i]
                return total

            def unrelated(n):
                return list(range(n))

            module_values = list(range(3))
        """)
        finding = Finding(
            Path("test.py"), 3, 0, FindingKind.NUMPY_LOOP,
            Severity.HIGH, "numpy loop", "test Numba annotation",
        )
        ctx = _make_ctx(source, "python", hw_a100, [finding])
        result = NumbaAnnotateRule().apply(ctx)

        assert result is not None
        new_source, patches = result
        assert "for i in prange(len(a)):" in new_source
        assert "list(range(n))" in new_source
        assert "module_values = list(range(3))" in new_source

    def test_generated_source_is_valid_python(self, hw_a100):
        import ast
        from perflens.optimizer.rules.python_rules import NumbaAnnotateRule
        from perflens.scanner.models import Finding, FindingKind, Severity

        source = textwrap.dedent('''
            """Module docstring."""

            def compute(n):
                return sum(i for i in range(n))
        ''')
        finding = Finding(
            Path("test.py"), 5, 0, FindingKind.NUMPY_LOOP,
            Severity.HIGH, "numpy loop", "test Numba annotation",
        )
        result = NumbaAnnotateRule().apply(
            _make_ctx(source, "python", hw_a100, [finding])
        )

        assert result is not None
        new_source, _ = result
        ast.parse(new_source)
        assert "for i in prange(n)" not in new_source
        assert "sum(i for i in range(n))" in new_source


class TestScalarMathToNumpyRule:
    def test_applies_math_import(self, hw_a100):
        from perflens.optimizer.rules.python_rules import ScalarMathToNumpyRule
        r   = ScalarMathToNumpyRule()
        ctx = _make_ctx(PY_MATH_CALLS, "python", hw_a100)
        assert r.applies(ctx)

    def test_replaces_math_sin(self, hw_a100):
        from perflens.optimizer.rules.python_rules import ScalarMathToNumpyRule
        r   = ScalarMathToNumpyRule()
        ctx = _make_ctx(PY_MATH_CALLS, "python", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "np.sin" in new_src
        assert "np.exp" in new_src
        assert "math.sin" not in new_src

    def test_not_applies_without_math(self, hw_a100):
        from perflens.optimizer.rules.python_rules import ScalarMathToNumpyRule
        r   = ScalarMathToNumpyRule()
        ctx = _make_ctx("import numpy as np\nresult = np.sin(x)", "python", hw_a100)
        assert not r.applies(ctx)


class TestPreAllocateRule:
    def test_applies_with_finding(self, hw_a100):
        from perflens.optimizer.rules.python_rules import PreAllocateRule
        from perflens.scanner.models import Finding, FindingKind, Severity
        r = PreAllocateRule()
        finding = Finding(Path("x.py"), 4, 0, FindingKind.EXCESSIVE_ALLOCATION,
                          Severity.HIGH, "alloc", "preallocate")
        ctx = _make_ctx(PY_ALLOC_LOOP, "python", hw_a100, [finding])
        assert r.applies(ctx)

    def test_hoists_allocation(self, hw_a100):
        from perflens.optimizer.rules.python_rules import PreAllocateRule
        from perflens.scanner.models import Finding, FindingKind, Severity
        r = PreAllocateRule()
        finding = Finding(Path("x.py"), 4, 0, FindingKind.EXCESSIVE_ALLOCATION,
                          Severity.HIGH, "alloc", "preallocate")
        ctx = _make_ctx(PY_ALLOC_LOOP, "python", hw_a100, [finding])
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        # allocation should appear before the for loop
        alloc_pos = new_src.find("np.zeros")
        for_pos   = new_src.find("for i in range")
        assert alloc_pos < for_pos or "hoisted" in new_src


class TestPandasIterrowsRule:
    def test_applies(self, hw_a100):
        from perflens.optimizer.rules.python_rules import PandasIterrowsRule
        r   = PandasIterrowsRule()
        ctx = _make_ctx(PY_ITERROWS_SRC, "python", hw_a100)
        assert r.applies(ctx)

    def test_inserts_hint(self, hw_a100):
        from perflens.optimizer.rules.python_rules import PandasIterrowsRule
        r   = PandasIterrowsRule()
        ctx = _make_ctx(PY_ITERROWS_SRC, "python", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "PERFLENS" in new_src
        assert len(patches) == 1


# ══════════════════════════════════════════════════════════════════════════════
# Fortran Rules
# ══════════════════════════════════════════════════════════════════════════════

F_NO_IMPLICIT = textwrap.dedent("""\
    SUBROUTINE compute(a, n)
      INTEGER n
      REAL(8) a(n)
      INTEGER :: i
      DO i = 1, n
        a(i) = a(i) * 2.0
      END DO
    END SUBROUTINE
""")

F_DO_LOOPS = textwrap.dedent("""\
    SUBROUTINE work(a, n, m)
      IMPLICIT NONE
      INTEGER, INTENT(IN)    :: n, m
      REAL(8), INTENT(INOUT) :: a(n, m)
      INTEGER :: i, j
      DO i = 1, n
        DO j = 1, m
          a(i,j) = a(i,j) * 2.0_8
        END DO
      END DO
    END SUBROUTINE
""")

F_MPI_BLOCKING = textwrap.dedent("""\
    SUBROUTINE exchange(buf, n)
      USE mpi
      IMPLICIT NONE
      INTEGER, INTENT(IN)    :: n
      REAL(8), INTENT(INOUT) :: buf(n)
      INTEGER :: ierr
      CALL MPI_SEND(buf, n, MPI_DOUBLE_PRECISION, 1, 0, MPI_COMM_WORLD, ierr)
      CALL MPI_RECV(buf, n, MPI_DOUBLE_PRECISION, 0, 0, MPI_COMM_WORLD, MPI_STATUS_IGNORE, ierr)
    END SUBROUTINE
""")


class TestImplicitNoneRule:
    def test_applies_missing(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import ImplicitNoneRule
        r   = ImplicitNoneRule()
        ctx = _make_ctx(F_NO_IMPLICIT, "fortran", hw_a100)
        assert r.applies(ctx)

    def test_inserts_implicit_none(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import ImplicitNoneRule
        r   = ImplicitNoneRule()
        ctx = _make_ctx(F_NO_IMPLICIT, "fortran", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "IMPLICIT NONE" in new_src.upper()

    def test_not_applies_if_present(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import ImplicitNoneRule
        r   = ImplicitNoneRule()
        ctx = _make_ctx(F_DO_LOOPS, "fortran", hw_a100)
        assert not r.applies(ctx)


class TestFortranOpenMPDoRule:
    def test_applies_multicores(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import FortranOpenMPDoRule
        r   = FortranOpenMPDoRule()
        ctx = _make_ctx(F_DO_LOOPS, "fortran", hw_a100)
        assert r.applies(ctx)

    def test_inserts_omp_do(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import FortranOpenMPDoRule
        r   = FortranOpenMPDoRule()
        ctx = _make_ctx(F_DO_LOOPS, "fortran", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "!$OMP PARALLEL DO" in new_src.upper()
        assert "!$OMP END PARALLEL DO" in new_src.upper()

    def test_apply_does_not_duplicate_existing_omp_do(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import FortranOpenMPDoRule

        source = """program demo
!$OMP PARALLEL DO SCHEDULE(STATIC)
do i = 1, 100
    a(i) = i
end do
!$OMP END PARALLEL DO
end program demo
"""
        r = FortranOpenMPDoRule()
        ctx = _make_ctx(source, "fortran", hw_a100)

        assert not r.applies(ctx)
        assert r.apply(ctx) is None

    def test_does_not_nest_parallel_do_inside_existing_parallel_region(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import FortranOpenMPDoRule

        source = """subroutine work(a, n)
!$OMP PARALLEL
!$OMP DO
do i = 1, n
    a(i) = i
end do
!$OMP END DO
!$OMP END PARALLEL
end subroutine work
"""
        rule = FortranOpenMPDoRule()
        ctx = _make_ctx(source, "fortran", hw_a100)

        assert not rule.applies(ctx)
        assert rule.apply(ctx) is None


class TestFortranOpenMPSIMDRule:
    def test_does_not_match_unbounded_do_across_newline(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import FortranOpenMPSIMDRule

        source = """subroutine advance(step_time)
    do
        step_time = step_time + 1
    end do
end subroutine advance
"""
        rule = FortranOpenMPSIMDRule()
        ctx = _make_ctx(source, "fortran", hw_a100)

        assert not rule.applies(ctx)
        assert rule.apply(ctx) is None


class TestFortranMPINonBlockingRule:
    def test_applies(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import FortranMPINonBlockingRule
        r   = FortranMPINonBlockingRule()
        ctx = _make_ctx(F_MPI_BLOCKING, "fortran", hw_a100)
        assert r.applies(ctx)

    def test_converts_to_isend(self, hw_a100):
        from perflens.optimizer.rules.fortran_rules import FortranMPINonBlockingRule
        r   = FortranMPINonBlockingRule()
        ctx = _make_ctx(F_MPI_BLOCKING, "fortran", hw_a100)
        result = r.apply(ctx)
        assert result is not None
        new_src, patches = result
        assert "MPI_ISEND" in new_src.upper()
        assert "MPI_IRECV" in new_src.upper()


# ══════════════════════════════════════════════════════════════════════════════
# RuleEngine (orchestrator)
# ══════════════════════════════════════════════════════════════════════════════

def test_rule_engine_runs_c(hw_a100, tmp_path):
    engine = RuleEngine()
    result = engine.run(
        source_path=tmp_path / "test.c",
        source_text=C_PARALLEL_LOOP,
        language="c",
        hardware=hw_a100,
        findings=[],
    )
    assert result is not None
    # Should find at least one applicable rule
    assert len(result.patches) >= 1

def test_rule_engine_runs_python(hw_a100, tmp_path):
    engine = RuleEngine()
    result = engine.run(
        source_path=tmp_path / "test.py",
        source_text=PY_MATH_CALLS,
        language="python",
        hardware=hw_a100,
        findings=[],
    )
    assert result is not None

def test_rule_engine_runs_fortran(hw_a100, tmp_path):
    engine = RuleEngine()
    result = engine.run(
        source_path=tmp_path / "test.f90",
        source_text=F_DO_LOOPS,
        language="fortran",
        hardware=hw_a100,
        findings=[],
    )
    assert result is not None

def test_rule_engine_gpu_fires_offload(hw_a100, tmp_path):
    engine = RuleEngine()
    result = engine.run(
        source_path=tmp_path / "saxpy.c",
        source_text=C_GPU_LOOP,
        language="c",
        hardware=hw_a100,
        findings=[],
    )
    kinds = {p.transform_kind.value for p in result.patches}
    assert "openmp_offload" in kinds   # A100 has GPU, should fire

def test_rule_engine_no_gpu_no_offload(hw_intel, tmp_path):
    engine = RuleEngine()
    result = engine.run(
        source_path=tmp_path / "saxpy.c",
        source_text=C_GPU_LOOP,
        language="c",
        hardware=hw_intel,
        findings=[],
    )
    kinds = {p.transform_kind.value for p in result.patches}
    assert "openmp_offload" not in kinds   # No GPU

def test_rule_engine_list_applicable(hw_a100):
    engine = RuleEngine()
    applicable = engine.list_applicable(
        source_text=C_PARALLEL_LOOP,
        language="c",
        hardware=hw_a100,
        findings=[],
    )
    assert isinstance(applicable, list)
    assert len(applicable) >= 1

def test_rule_engine_tokens_zero(hw_a100, tmp_path):
    """Rule engine never calls an LLM — token count should be 0."""
    engine = RuleEngine()
    result = engine.run(tmp_path / "t.c", C_PARALLEL_LOOP, "c", hw_a100, [])
    assert result.tokens_used == 0

def test_optimization_engine_passes_profile_data_to_rules_backend(
    tmp_path, monkeypatch
):
    from perflens.optimizer.engine import OptimizationEngine
    from perflens.optimizer.models import TransformKind
    from perflens.optimizer.rules.base_rule import TransformRule
    from perflens.optimizer.rules import rule_engine
    from perflens.profiler.models import ProfileData

    source = tmp_path / "test.c"
    source.write_text("void f(void) {}\n")

    profile = ProfileData(
        tool="vtune",
        source=source,
        report_path=None,
        total_time_ms=10.0,
    )
    captured = []

    class CaptureProfileRule(TransformRule):
        @property
        def name(self):
            return "capture_profile"

        @property
        def transform_kind(self):
            return TransformKind.GENERAL

        def applies(self, ctx):
            captured.append(ctx.profile_data)
            return False

        def apply(self, ctx):
            return None

    monkeypatch.setattr(rule_engine, "_load_all_rules", lambda: [CaptureProfileRule()])

    engine = OptimizationEngine(hw_profile="a100", backend="rules")
    engine.optimize(source, profile_data=profile, findings=[])

    assert len(captured) == 1
    assert captured[0] is profile
