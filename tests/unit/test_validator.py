"""Unit tests for perflens.validator."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from perflens.validator.checker import PatchValidator
from perflens.validator.models import CheckStatus, ValidationReport


def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


# ── Python compile check ──────────────────────────────────────────────────────

GOOD_PY = textwrap.dedent("""\
    import numpy as np

    def run():
        a = np.arange(1000, dtype=float)
        return np.sin(a) * 2.0
""")

BAD_PY_SYNTAX = textwrap.dedent("""\
    def run(
        return 42
""")


def test_python_compile_pass(tmp_path):
    orig = _write(tmp_path, "orig.py", GOOD_PY)
    patched = _write(tmp_path, "patched.py", GOOD_PY)
    v = PatchValidator()
    report = v.validate(orig, patched)
    compile_check = next(c for c in report.checks if "Compile" in c.name and "patched" in c.name.lower())
    assert compile_check.status == CheckStatus.PASS


def test_python_compile_fail(tmp_path):
    orig = _write(tmp_path, "orig.py", GOOD_PY)
    bad = _write(tmp_path, "bad.py", BAD_PY_SYNTAX)
    v = PatchValidator()
    report = v.validate(orig, bad)
    compile_check = next(c for c in report.checks if "patched" in c.name.lower())
    assert compile_check.status == CheckStatus.FAIL
    assert not report.passed


# ── Numerical diff ────────────────────────────────────────────────────────────

ORIG_PY_WITH_RUN = textwrap.dedent("""\
    import numpy as np

    def run():
        return np.arange(100, dtype=float)
""")

CLOSE_PY = textwrap.dedent("""\
    import numpy as np

    def run():
        # numerically identical
        return np.arange(100, dtype=float) * 1.0
""")

WRONG_PY = textwrap.dedent("""\
    import numpy as np

    def run():
        # wrong — adds 100 to every element
        return np.arange(100, dtype=float) + 100.0
""")


def test_numerical_diff_pass(tmp_path):
    orig    = _write(tmp_path, "orig.py", ORIG_PY_WITH_RUN)
    patched = _write(tmp_path, "close.py", CLOSE_PY)
    v = PatchValidator(tolerance=1e-9)
    report = v.validate(orig, patched)
    diff_check = next((c for c in report.checks if "numerical" in c.name.lower()), None)
    if diff_check and diff_check.status != CheckStatus.SKIP:
        assert diff_check.status == CheckStatus.PASS
        assert report.numerical_diff_max is not None
        assert report.numerical_diff_max < 1e-9


def test_numerical_diff_fail(tmp_path):
    orig    = _write(tmp_path, "orig.py", ORIG_PY_WITH_RUN)
    patched = _write(tmp_path, "wrong.py", WRONG_PY)
    v = PatchValidator(tolerance=1e-6)
    report = v.validate(orig, patched)
    diff_check = next((c for c in report.checks if "numerical" in c.name.lower()), None)
    if diff_check and diff_check.status != CheckStatus.SKIP:
        assert diff_check.status == CheckStatus.FAIL
        assert not report.passed


# ── Diff sanity check ─────────────────────────────────────────────────────────

SMALL_CHANGE = textwrap.dedent("""\
    import numpy as np

    def run():
        # added pragma comment
        a = np.arange(100, dtype=float)
        return np.sin(a)  # vectorised
""")

COMPLETE_REWRITE = "x = 1\n" * 200   # totally different


def test_diff_sanity_small_change(tmp_path):
    orig    = _write(tmp_path, "orig.py", GOOD_PY)
    patched = _write(tmp_path, "small.py", SMALL_CHANGE)
    v = PatchValidator()
    report = v.validate(orig, patched)
    sanity = next(c for c in report.checks if "sanity" in c.name.lower())
    assert sanity.status in (CheckStatus.PASS, CheckStatus.WARNING)


def test_diff_sanity_large_rewrite(tmp_path):
    orig    = _write(tmp_path, "orig.py", GOOD_PY)
    patched = _write(tmp_path, "rewrite.py", COMPLETE_REWRITE)
    v = PatchValidator()
    report = v.validate(orig, patched)
    sanity = next(c for c in report.checks if "sanity" in c.name.lower())
    # Large rewrites should be flagged as WARNING
    assert sanity.status == CheckStatus.WARNING


# ── C compile check ───────────────────────────────────────────────────────────

GOOD_C = textwrap.dedent("""\
    #include <math.h>
    void add(double *a, const double *b, int n) {
        for (int i = 0; i < n; i++) a[i] += b[i];
    }
""")

BAD_C = textwrap.dedent("""\
    void add(double *a, const double *b, int n) {
        SYNTAX ERROR HERE
    }
""")


def test_c_compile_pass(tmp_path):
    orig    = _write(tmp_path, "orig.c", GOOD_C)
    patched = _write(tmp_path, "patched.c", GOOD_C)
    v = PatchValidator()
    report = v.validate(orig, patched)
    compile_check = next(
        (c for c in report.checks if "patched" in c.name.lower()), None
    )
    if compile_check and compile_check.status != CheckStatus.SKIP:
        assert compile_check.status in (CheckStatus.PASS, CheckStatus.WARNING)


def test_numerical_harness_uses_original_header_paths(tmp_path):
    import shutil

    if not any(shutil.which(name) for name in ("gcc", "clang", "icx", "nvc")):
        pytest.skip("No C compiler available")

    source_dir = tmp_path / "source"
    candidate_dir = tmp_path / "patches" / "src"
    source_dir.mkdir()
    candidate_dir.mkdir(parents=True)

    (source_dir / "scale.h").write_text("#define SCALE 2.0\n")
    original = _write(
        source_dir,
        "solver.c",
        '#include "scale.h"\n'
        "void scale_values(double *a, const double *b, int n) {\n"
        "    for (int i = 0; i < n; i++) a[i] += SCALE * b[i];\n"
        "}\n",
    )
    patched = _write(
        candidate_dir,
        "solver.c",
        '#include "scale.h"\n'
        "void scale_values(double *a, const double *b, int n) {\n"
        "    for (int i = 0; i < n; i++) a[i] = a[i] + SCALE * b[i];\n"
        "}\n",
    )

    report = PatchValidator().validate(original, patched)

    numerical = next(
        check for check in report.checks
        if check.name == "Numerical diff"
    )
    assert numerical.status == CheckStatus.PASS
    assert report.passed


def test_c_compile_fail(tmp_path):
    orig    = _write(tmp_path, "orig.c", GOOD_C)
    patched = _write(tmp_path, "bad.c", BAD_C)
    v = PatchValidator()
    report = v.validate(orig, patched)
    compile_check = next(
        (c for c in report.checks if "patched" in c.name.lower()), None
    )
    if compile_check and compile_check.status != CheckStatus.SKIP:
        assert compile_check.status == CheckStatus.FAIL
        assert not report.passed


# ── ValidationReport.passed ───────────────────────────────────────────────────

def test_report_passes_when_all_pass():
    from perflens.validator.models import CheckResult
    r = ValidationReport(original=Path("a.py"), patched=Path("b.py"))
    r.checks = [
        CheckResult("Compile original", CheckStatus.PASS),
        CheckResult("Compile patched",  CheckStatus.PASS),
        CheckResult("Test suite",       CheckStatus.SKIP),
        CheckResult("Numerical diff",   CheckStatus.PASS),
        CheckResult("Diff sanity",      CheckStatus.PASS),
    ]
    assert r.passed is True


def test_report_fails_when_any_fail():
    from perflens.validator.models import CheckResult
    r = ValidationReport(original=Path("a.py"), patched=Path("b.py"))
    r.checks = [
        CheckResult("Compile patched", CheckStatus.FAIL, "syntax error"),
        CheckResult("Test suite",      CheckStatus.SKIP),
    ]
    assert r.passed is False


def test_project_compile_command_supplies_required_definitions_and_includes(
    tmp_path,
):
    import shutil

    from perflens.project.models import CompileCommand

    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("No C++ compiler available")

    root = tmp_path / "project"
    include_dir = root / "include"
    include_dir.mkdir(parents=True)
    (root / "patches").mkdir()
    (include_dir / "project_value.h").write_text("#define PROJECT_VALUE 4\n")
    (root / "private.h").write_text("#define PRIVATE_VALUE 5\n")
    original = _write(
        root,
        "solver.cpp",
        '#include "project_value.h"\n#include "private.h"\n'
        "int solve() { return PROJECT_VALUE + TARGET_VALUE + PRIVATE_VALUE; }\n",
    )
    patched = _write(
        root / "patches",
        "solver.cpp",
        '#include "project_value.h"\n#include "private.h"\n'
        "int solve() { return PROJECT_VALUE + TARGET_VALUE + PRIVATE_VALUE; }\n",
    )
    compile_command = CompileCommand(
        file=original.resolve(),
        directory=root.resolve(),
        command="",
        arguments=[
            compiler,
            "-DTARGET_VALUE=3",
            f"-I{include_dir}",
            "-fopenmp",
            "-c",
            "solver.cpp",
            "-o",
            "solver.o",
        ],
    )

    report = PatchValidator().validate(
        original,
        patched,
        compile_command=compile_command,
    )
    compile_check = next(
        check for check in report.checks
        if check.name == "Compile patched"
    )

    assert compile_check.status == CheckStatus.PASS


def test_project_compile_reports_missing_dependency_without_claiming_pass(
    tmp_path,
):
    import shutil

    from perflens.project.models import CompileCommand

    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("No C++ compiler available")

    root = tmp_path / "project"
    root.mkdir()
    (root / "patches").mkdir()
    source = _write(
        root,
        "solver.cpp",
        "#include <perflens_missing_dependency.hpp>\n"
        "int solve() { return 1; }\n",
    )
    patched = _write(
        root / "patches",
        "solver.cpp",
        source.read_text(),
    )
    compile_command = CompileCommand(
        file=source.resolve(),
        directory=root.resolve(),
        command="",
        arguments=[
            compiler, "-c", str(source.resolve()), "-o",
            str(root / "solver.o"),
        ],
    )

    report = PatchValidator().validate(
        source,
        patched,
        compile_command=compile_command,
    )
    compile_check = next(
        check for check in report.checks
        if check.name == "Compile patched"
    )

    assert compile_check.status == CheckStatus.SKIP
    assert "perflens_missing_dependency.hpp" in compile_check.message
    assert not report.passed


def test_cmake_target_run_compares_baseline_and_candidate(tmp_path):
    import shutil

    from perflens.project.models import BuildTarget, CompileCommand

    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("No C++ compiler available")

    root = tmp_path / "project"
    build_dir = root / "build"
    build_dir.mkdir(parents=True)
    (root / "patches").mkdir()
    original = _write(
        root,
        "main.cpp",
        '#include <fstream>\n'
        'int main() { std::ofstream out("result.txt"); out << "result=" << 2.0; }\n',
    )
    patched = _write(
        root / "patches",
        "main.cpp",
        '#include <fstream>\n'
        'int main() { std::ofstream out("result.txt"); out << "result=" << (1.0 + 1.0); }\n',
    )
    object_name = "CMakeFiles/app.dir/main.cpp.o"
    compile_command = CompileCommand(
        file=original.resolve(),
        directory=root.resolve(),
        command="",
        arguments=[
            compiler,
            "-std=c++17",
            "-c",
            str(original.resolve()),
            "-o",
            str((build_dir / object_name).resolve()),
        ],
        target="app",
        object_file=(build_dir / object_name).resolve(),
    )
    target = BuildTarget(
        name="app",
        directory=build_dir,
        link_command=[
            compiler,
            object_name,
            "-o",
            "app",
        ],
        compile_commands={original.resolve(): compile_command},
    )

    report = PatchValidator().validate(
        original,
        patched,
        compile_command=compile_command,
        build_targets={"app": target},
        run_config={
            "target": "app",
            "run_command": ["{binary}"],
            "compare_regex": r"result=([-+]?\d+(?:\.\d+)?)",
            "output_file": "result.txt",
        },
    )
    numerical = next(
        check for check in report.checks
        if check.name == "Numerical diff"
    )

    assert numerical.status == CheckStatus.PASS
    assert report.correctness_verified
    assert report.passed


def test_cmake_target_run_rejects_numerical_regression(tmp_path):
    import shutil

    from perflens.project.models import BuildTarget, CompileCommand

    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("No C++ compiler available")

    root = tmp_path / "project"
    build_dir = root / "build"
    build_dir.mkdir(parents=True)
    (root / "patches").mkdir()
    original = _write(
        root,
        "main.cpp",
        '#include <iostream>\n'
        'int main() { std::cout << "result=" << 2.0 << "\\n"; }\n',
    )
    patched = _write(
        root / "patches",
        "main.cpp",
        '#include <iostream>\n'
        'int main() { std::cout << "result=" << 4.0 << "\\n"; }\n',
    )
    object_name = "CMakeFiles/app.dir/main.cpp.o"
    compile_command = CompileCommand(
        file=original.resolve(),
        directory=root.resolve(),
        command="",
        arguments=[
            compiler, "-std=c++17", "-c", str(original.resolve()),
            "-o", str((build_dir / object_name).resolve()),
        ],
        target="app",
        object_file=(build_dir / object_name).resolve(),
    )
    target = BuildTarget(
        name="app",
        directory=build_dir,
        link_command=[compiler, object_name, "-o", "app"],
        compile_commands={original.resolve(): compile_command},
    )

    report = PatchValidator().validate(
        original,
        patched,
        compile_command=compile_command,
        build_targets={"app": target},
        run_config={
            "target": "app",
            "run_command": ["{binary}"],
            "compare_regex": r"result=([-+]?\d+(?:\.\d+)?)",
            "working_directory": build_dir,
        },
    )
    numerical = next(
        check for check in report.checks
        if check.name == "Numerical diff"
    )

    assert numerical.status == CheckStatus.FAIL
    assert not report.correctness_verified
    assert not report.passed


def test_standalone_project_source_runs_named_cases(tmp_path):
    import shutil

    from perflens.project.models import BuildTarget, CompileCommand

    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("No C++ compiler available")

    root = tmp_path / "project"
    build_dir = root / "build"
    build_dir.mkdir(parents=True)
    (root / "SerialSolver").mkdir()
    (root / "patches").mkdir()
    original = _write(
        root,
        "SerialSolver/serial.cpp",
        '#include <fstream>\n'
        'int main(int argc, char **argv) {'
        ' std::ofstream out("output.txt"); out << 1.0 << "\\n"; return 0; }\n',
    )
    patched = _write(
        root / "patches",
        "serial.cpp",
        '#include <fstream>\n'
        'int main(int argc, char **argv) {'
        ' std::ofstream out("output.txt"); out << 1.0000000001 << "\\n"; return 0; }\n',
    )
    template_object = build_dir / "CMakeFiles/test1.dir/template.cpp.o"
    template_object.parent.mkdir(parents=True)
    compile_command = CompileCommand(
        file=(root / "ParallelSolver/main.cpp").resolve(),
        directory=build_dir.resolve(),
        command="",
        arguments=[
            compiler, "-std=c++17", "-fopenmp", "-c",
            str((root / "ParallelSolver/main.cpp").resolve()),
            "-o", str(template_object),
        ],
        target="test1",
        object_file=template_object,
    )
    target = BuildTarget(
        name="test1",
        directory=build_dir,
        link_command=[compiler, "-fopenmp", str(template_object), "-o", "test1"],
        compile_commands={(root / "ParallelSolver/main.cpp").resolve(): compile_command},
    )

    report = PatchValidator(tolerance=1e-6).validate(
        original,
        patched,
        compile_command=compile_command,
        build_targets={"test1": target},
        run_config={
            "target": "test1",
            "source": "SerialSolver/serial.cpp",
            "standalone": True,
            "output_file": "output.txt",
            "cases": [
                {
                    "name": "small",
                    "run_command": ["{binary}", "--Nx", "100"],
                },
                {
                    "name": "large",
                    "run_command": ["{binary}", "--Nx", "500"],
                },
            ],
        },
    )

    numerical = next(
        check for check in report.checks
        if check.name == "Numerical diff"
    )
    assert numerical.status == CheckStatus.PASS
    assert report.correctness_verified


def test_cmake_project_without_run_configuration_is_unverified(tmp_path):
    import shutil

    from perflens.project.models import BuildTarget, CompileCommand

    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("No C++ compiler available")

    root = tmp_path / "project"
    build_dir = root / "build"
    build_dir.mkdir(parents=True)
    (root / "patches").mkdir()
    original = _write(root, "kernel.cpp", "int solve() { return 1; }\n")
    patched = _write(root / "patches", "kernel.cpp", "int solve() { return 2; }\n")
    object_name = "CMakeFiles/solver.dir/kernel.cpp.o"
    compile_command = CompileCommand(
        file=original.resolve(),
        directory=root.resolve(),
        command="",
        arguments=[
            compiler, "-c", str(original.resolve()), "-o",
            str((build_dir / object_name).resolve()),
        ],
        target="solver",
        object_file=(build_dir / object_name).resolve(),
    )
    target = BuildTarget(
        name="solver",
        directory=build_dir,
        link_command=[compiler, object_name, "-o", "solver"],
        compile_commands={original.resolve(): compile_command},
    )

    report = PatchValidator().validate(
        original,
        patched,
        compile_command=compile_command,
        build_targets={"solver": target},
    )

    assert report.verdict == "unverified"
    assert report.correctness_verified is False
    assert report.passed is False
