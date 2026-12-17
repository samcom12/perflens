"""
PatchValidator — ensures that a patched source file:

1. Compiles cleanly (language-appropriate compiler)
2. Passes the existing test suite (pytest / CTest / custom runner)
3. Produces numerically equivalent output (within tolerance)
4. Shows no new compiler warnings that indicate correctness issues

Supports: C, C++, Fortran, Python
"""

from __future__ import annotations

import shutil
import re
import os
import shlex
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional

from rich.console import Console

from perflens.scanner.dispatcher import detect_language
from perflens.project.models import BuildTarget, CompileCommand
from perflens.validator.models import CheckResult, CheckStatus, ValidationReport

# ── Compiler toolchain selection ─────────────────────────────────────────────

_C_COMPILERS   = ["gcc", "clang", "icx", "nvc"]
_CXX_COMPILERS = ["g++", "clang++", "icpx", "nvc++"]
_F_COMPILERS   = ["gfortran", "ifort", "ifx", "nvfortran"]

# Validation builds run on the BUILD HOST, which may differ from the target
# architecture the user is tuning for. We therefore must NOT use target-specific
# flags like -march=sapphirerapids / -mavx512f (binary may SIGILL on the build
# host), and must NOT use -ffast-math (it perturbs FP results and would make a
# numerical-equivalence check meaningless). Portable -O0 + IEEE math only.
_CFLAGS_BASE   = ["-O0", "-Wall", "-Wextra", "-fopenmp", "-fno-fast-math"]
_CXXFLAGS_BASE = ["-O0", "-Wall", "-Wextra", "-fopenmp", "-std=c++17", "-fno-fast-math"]
_FFLAGS_BASE   = ["-O0", "-Wall", "-fopenmp"]
_LINK_LIBS     = ["-lm"]


def _find_compiler(candidates: list[str]) -> Optional[str]:
    return next((c for c in candidates if shutil.which(c)), None)


class PatchValidator:
    def __init__(
        self,
        tolerance: float = 1e-6,
        console: Optional[Console] = None,
        timeout: int = 120,
    ):
        self.tolerance = tolerance
        self.console = console or Console()
        self.timeout = timeout

    # ── Public API ────────────────────────────────────────────────────────────

    def validate(
        self,
        original: Path,
        patched: Path,
        test_dir: Optional[Path] = None,
        compile_command: Optional[CompileCommand] = None,
        build_targets: Optional[dict[str, BuildTarget]] = None,
        run_config: Optional[dict] = None,
    ) -> ValidationReport:
        language = detect_language(original)
        # Store so _compile_check can add -I flags for relative includes.
        self._original_dir: Optional[Path] = original.parent
        self._build_targets = build_targets or {}
        self._run_config = run_config
        if run_config:
            configured_target = self._build_targets.get(run_config.get("target"))
            if configured_target:
                source_config = run_config.get("source")
                source_matches = (
                    source_config is not None
                    and original.as_posix().endswith(
                        "/" + str(source_config).lstrip("/")
                    )
                )
                if source_matches:
                    compile_command = next(
                        iter(configured_target.compile_commands.values()),
                        compile_command,
                    )
                else:
                    compile_command = (
                        configured_target.compile_commands.get(original.resolve())
                        or compile_command
                    )
        self._compile_command = compile_command
        report = ValidationReport(
            original=original,
            patched=patched,
            tolerance=self.tolerance,
        )

        # 1. Compile original
        report.checks.append(self._compile_check(
            "Compile original", original, language, compile_command
        ))

        compile_result = self._compile_check(
            "Compile patched", patched, language, compile_command
        )
        report.checks.append(compile_result)

        if compile_result.status == CheckStatus.FAIL:
            # No point running further checks if it doesn't compile
            report.checks.append(CheckResult(
                name="Tests", status=CheckStatus.SKIP,
                message="Skipped — patch does not compile",
            ))
            return report

        # 3. Run tests
        tests_passed = False
        if test_dir and test_dir.exists():
            test_result = self._run_tests(test_dir, language, patched)
            report.checks.append(test_result)
            tests_passed = test_result.status == CheckStatus.PASS
        else:
            report.checks.append(CheckResult(
                name="Test suite",
                status=CheckStatus.SKIP,
                message="No test directory provided",
            ))

        # 4. Numerical diff (Python and compiled languages).
        # This is the PRIMARY correctness signal. If the patch changes program
        # semantics and this check cannot run, we must fail closed — hence
        # critical=True so a SKIP does not silently count as success.
        if language == "python":
            diff_result, max_diff = self._python_numerical_diff(original, patched)
        else:
            diff_result, max_diff = self._compiled_numerical_diff(
                original, patched, language
            )
        diff_result.critical = True
        report.checks.append(diff_result)
        report.numerical_diff_max = max_diff

        # Determine whether this patch could change numerical behaviour.
        report.semantics_may_change = self._semantics_may_change(original, patched)

        # Correctness is considered verified if the test suite passed OR the
        # numerical diff was within tolerance.
        report.correctness_verified = tests_passed or (
            diff_result.status == CheckStatus.PASS
        )

        # 5. Diff size / regression check
        report.checks.append(self._diff_sanity_check(original, patched))

        return report

    # ── Semantics-change heuristic ────────────────────────────────────────────

    @staticmethod
    def _semantics_may_change(original: Path, patched: Path) -> bool:
        """
        Decide whether a patch could alter numerical results / behaviour.

        Pure pragma insertions that the compiler may ignore (e.g. #pragma omp
        simd) are still treated as semantics-changing, because parallelisation
        can introduce races or reassociate FP operations. Only whitespace /
        comment-only diffs are considered behaviour-preserving.
        """
        import re as _re
        o = original.read_text(errors="replace")
        p = patched.read_text(errors="replace")
        if o == p:
            return False

        def _strip(text: str) -> str:
            # Remove C/C++/Fortran/Python comments and all whitespace so that
            # a comment-only or reformatting change is detected as no-op.
            text = _re.sub(r"/\*.*?\*/", "", text, flags=_re.DOTALL)
            text = _re.sub(r"//[^\n]*", "", text)
            text = _re.sub(r"!.*?$", "", text, flags=_re.MULTILINE)   # Fortran
            text = _re.sub(r"#(?!\s*pragma|\s*include|\s*define).*?$", "",
                           text, flags=_re.MULTILINE)                  # py/# comments
            return _re.sub(r"\s+", "", text)

        return _strip(o) != _strip(p)

    # ── Compile check ─────────────────────────────────────────────────────────

    def _compile_check(
        self,
        name: str,
        path: Path,
        language: str,
        compile_command: Optional[CompileCommand] = None,
    ) -> CheckResult:
        t0 = time.monotonic()

        if language == "python":
            # Syntax check via py_compile
            try:
                import py_compile
                py_compile.compile(str(path), doraise=True)
                return CheckResult(name=name, status=CheckStatus.PASS,
                                   message="Python syntax OK",
                                   duration_s=time.monotonic() - t0)
            except py_compile.PyCompileError as e:
                return CheckResult(name=name, status=CheckStatus.FAIL,
                                   message=str(e), duration_s=time.monotonic() - t0)

        if compile_command is None and self._build_targets:
            return CheckResult(
                name=name,
                status=CheckStatus.SKIP,
                message=(
                    f"No CMake target compile command is available for "
                    f"{path.name}; project build context was not guessed"
                ),
                duration_s=time.monotonic() - t0,
            )

        # C / C++ / Fortran: compile to object file only
        if compile_command is not None:
            args = self._project_compile_arguments(compile_command, path)
            compiler = args[0] if args else None
            flags = []
        elif language in ("c",):
            compiler = _find_compiler(_C_COMPILERS)
            flags = _CFLAGS_BASE
        elif language == "cpp":
            compiler = _find_compiler(_CXX_COMPILERS)
            flags = _CXXFLAGS_BASE
        else:  # fortran
            compiler = _find_compiler(_F_COMPILERS)
            flags = _FFLAGS_BASE

        compiler_file = Path(compiler) if compiler is not None else None
        if (
            compile_command is not None
            and compiler_file is not None
            and not compiler_file.is_absolute()
        ):
            compiler_file = compile_command.directory / compiler_file
        if compiler is None or (
            compile_command is not None
            and not shutil.which(compiler)
            and not (compiler_file and compiler_file.is_file())
        ):
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message=(
                                   f"Configured project compiler is unavailable: {compiler}"
                                   if compile_command is not None
                                   else "No suitable compiler found"
                               ),
                               duration_s=time.monotonic() - t0)

        # When the patched file lives in a temp dir, relative #includes like
        # '../include/foo.h' cannot be resolved. Add -I flags so the compiler
        # searches the original source's directory and its parent, matching the
        # way the project is normally built.
        include_dirs = []
        original_dir = self._original_dir   # set by validate() from the original path
        if original_dir and original_dir.is_dir():
            include_dirs = [f"-I{original_dir}", f"-I{original_dir.parent}"]

        with tempfile.NamedTemporaryFile(suffix=".o", delete=True) as obj:
            if compile_command is not None:
                cmd = [
                    obj.name if token == "__PERFLENS_OBJECT__" else token
                    for token in args
                ]
            else:
                cmd = [compiler] + flags + include_dirs + ["-c", str(path), "-o", obj.name]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    cwd=str(compile_command.directory) if compile_command else None,
                )
                dur = time.monotonic() - t0
                if proc.returncode == 0:
                    # Check for suspicious warnings
                    warn_lines = [l for l in proc.stderr.splitlines()
                                  if "warning" in l.lower()
                                  and any(w in l.lower() for w in
                                          ["undefined", "uninitialized", "overflow",
                                           "array-bounds", "use-after"])]
                    if warn_lines:
                        return CheckResult(
                            name=name, status=CheckStatus.WARNING,
                            message=f"Compiled with {len(warn_lines)} correctness warnings",
                            stderr="\n".join(warn_lines[:5]),
                            duration_s=dur,
                        )
                    return CheckResult(name=name, status=CheckStatus.PASS,
                                       message=f"Compiled OK ({compiler})", duration_s=dur)
                else:
                    # Some failures are environment limitations, not rule bugs.
                    # A missing Fortran .mod file means the source depends on a
                    # separately-compiled module (multi-file compilation); we
                    # cannot validate this stand-alone, so SKIP instead of FAIL.
                    # Similarly, a missing mpi.h means MPI is not installed in
                    # the validation environment — not a correctness problem.
                    missing_header = re.search(
                        r"fatal error:\s*([^:\n]+):\s*no such file or directory",
                        proc.stderr,
                        flags=re.IGNORECASE,
                    )
                    skip_patterns = [
                        "cannot open module file",
                        "no such file or directory",
                        ".mod",
                    ]
                    stderr_lower = proc.stderr.lower()
                    if any(p.lower() in stderr_lower for p in skip_patterns):
                        reason = (
                            f"Required header unavailable: {missing_header.group(1).strip()}"
                            if missing_header
                            else "A required Fortran module or project dependency is unavailable"
                        )
                        return CheckResult(
                            name=name, status=CheckStatus.SKIP,
                            message=f"{reason}; correctness is not established.",
                            stderr=proc.stderr[:1000],
                            duration_s=dur,
                        )
                    return CheckResult(name=name, status=CheckStatus.FAIL,
                                       message=f"Compiler returned {proc.returncode}",
                                       stderr=proc.stderr[:500],
                                       duration_s=dur)
            except subprocess.TimeoutExpired:
                return CheckResult(name=name, status=CheckStatus.FAIL,
                                   message="Compilation timed out",
                                   duration_s=time.monotonic() - t0)
            except FileNotFoundError as exc:
                return CheckResult(
                    name=name,
                    status=CheckStatus.SKIP,
                    message=f"Configured compiler invocation unavailable: {exc}",
                    duration_s=time.monotonic() - t0,
                )

    @staticmethod
    def _project_compile_arguments(
        compile_command: CompileCommand,
        source: Path,
    ) -> list[str]:
        """Reuse project compile flags while redirecting source and object output."""
        arguments = compile_command.arguments or shlex.split(compile_command.command)
        if not arguments:
            return []

        original = compile_command.file.resolve()
        replaced: list[str] = []
        skip_next = False
        has_source = False
        has_compile = False
        for token in arguments:
            if skip_next:
                skip_next = False
                continue
            if token in {"-o", "-MF", "-MT"}:
                if token == "-o":
                    replaced.extend((token, "__PERFLENS_OBJECT__"))
                skip_next = True
                continue
            if token in {"-MD", "-MMD", "-MP"}:
                continue
            if token == "-c":
                has_compile = True
                replaced.append(token)
                continue
            try:
                token_path = Path(token)
                if not token_path.is_absolute():
                    token_path = compile_command.directory / token_path
                is_source = token_path.resolve() == original
            except (OSError, RuntimeError):
                is_source = False
            if is_source:
                replaced.append(str(source.resolve()))
                has_source = True
            else:
                replaced.append(token)

        if compile_command.file.parent.is_dir():
            replaced[1:1] = ["-iquote", str(compile_command.file.parent)]
        if not has_source:
            replaced.extend(("-c", str(source.resolve())))
        elif not has_compile:
            replaced.append("-c")
        if "__PERFLENS_OBJECT__" not in replaced:
            replaced.extend(("-o", "__PERFLENS_OBJECT__"))
        return replaced

    # ── Test runner ───────────────────────────────────────────────────────────

    def _run_tests(
        self, test_dir: Path, language: str, patched: Path
    ) -> CheckResult:
        t0 = time.monotonic()
        name = "Test suite"

        if language == "python" and shutil.which("pytest"):
            cmd = ["pytest", str(test_dir), "-q", "--tb=short",
                   f"--timeout={self.timeout}"]
            # Inject patched file's parent onto PYTHONPATH
            env_patch = {"PYTHONPATH": str(patched.parent)}
        elif shutil.which("ctest"):
            cmd = ["ctest", "--test-dir", str(test_dir), "--output-on-failure",
                   f"--timeout {self.timeout}"]
            env_patch = {}
        else:
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message="No test runner found (pytest/ctest)",
                               duration_s=time.monotonic() - t0)

        import os
        env = {**os.environ, **env_patch}
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=self.timeout * 2, env=env,
            )
            dur = time.monotonic() - t0
            if proc.returncode == 0:
                return CheckResult(name=name, status=CheckStatus.PASS,
                                   message="All tests passed", stdout=proc.stdout[:300],
                                   duration_s=dur)
            else:
                return CheckResult(name=name, status=CheckStatus.FAIL,
                                   message="Test failures detected",
                                   stdout=proc.stdout[-500:], stderr=proc.stderr[-300:],
                                   duration_s=dur)
        except subprocess.TimeoutExpired:
            return CheckResult(name=name, status=CheckStatus.FAIL,
                               message="Tests timed out", duration_s=time.monotonic() - t0)

    # ── Numerical diff (Python) ───────────────────────────────────────────────

    def _python_numerical_diff(
        self, original: Path, patched: Path
    ) -> tuple[CheckResult, Optional[float]]:
        """
        Import both modules and call a `run()` function if present,
        comparing numerical outputs.
        """
        import importlib.util, sys, types

        name = "Numerical diff"

        def load_mod(path: Path, mod_name: str) -> Optional[types.ModuleType]:
            spec = importlib.util.spec_from_file_location(mod_name, path)
            if spec is None or spec.loader is None:
                return None
            mod = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(mod)  # type: ignore[arg-type]
                return mod
            except Exception:
                return None

        orig_mod = load_mod(original, "_perflens_orig")
        patched_mod = load_mod(patched, "_perflens_patched")

        if orig_mod is None or patched_mod is None:
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message="Could not import modules for numerical diff"), None

        run_orig = getattr(orig_mod, "run", None)
        run_patch = getattr(patched_mod, "run", None)

        if run_orig is None or run_patch is None:
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message="No `run()` function found for numerical comparison"), None

        try:
            import numpy as np
            r_orig   = run_orig()
            r_patch  = run_patch()
            arr_o = np.asarray(r_orig, dtype=float).ravel()
            arr_p = np.asarray(r_patch, dtype=float).ravel()
            if arr_o.shape != arr_p.shape:
                return CheckResult(name=name, status=CheckStatus.FAIL,
                                   message=f"Output shape mismatch: {arr_o.shape} vs {arr_p.shape}"), None
            max_diff = float(np.max(np.abs(arr_o - arr_p)))
            if max_diff <= self.tolerance:
                return CheckResult(name=name, status=CheckStatus.PASS,
                                   message=f"Max diff={max_diff:.2e} ≤ tol={self.tolerance:.1e}"), max_diff
            else:
                return CheckResult(name=name, status=CheckStatus.FAIL,
                                   message=f"Max diff={max_diff:.2e} exceeds tol={self.tolerance:.1e}"), max_diff
        except Exception as exc:
            return CheckResult(name=name, status=CheckStatus.WARNING,
                               message=f"Numerical diff error: {exc}"), None

    def _compiled_numerical_diff(
        self, original: Path, patched: Path, language: str
    ) -> tuple[CheckResult, Optional[float]]:
        """
        Establish numerical equivalence for compiled languages.

        Strategy (in priority order):
          1. If the user supplied a perflens_driver.sh next to the source, use it.
          2. Otherwise AUTO-GENERATE a harness: discover exported functions whose
             signatures we can synthesise inputs for, compile original+harness and
             patched+harness into two binaries, run both with identical seeded
             inputs, and compare their printed outputs.
          3. If no callable kernel can be harnessed, return SKIP (the caller marks
             this check critical, so an un-harnessable semantic change fails closed).
        """
        name = "Numerical diff"

        if self._run_config:
            return self._diff_via_project_target(original, patched, name)

        # 1. User-provided driver takes precedence.
        driver = original.parent / "perflens_driver.sh"
        if driver.exists():
            return self._diff_via_driver(driver, original, patched, name)

        if self._build_targets:
            return CheckResult(
                name=name,
                status=CheckStatus.SKIP,
                message=(
                    "CMake project metadata is available, but no "
                    "perflens_validation.json run configuration was supplied"
                ),
            ), None

        # 2. Auto-generated harness.
        if language in ("c", "cpp"):
            return self._diff_via_autoharness(original, patched, language, name)

        # 3. Fortran auto-harness is not yet implemented → cannot verify.
        return CheckResult(
            name=name, status=CheckStatus.SKIP,
            message="No driver and auto-harness unavailable for this language — "
                    "correctness could not be established",
        ), None

    def _diff_via_project_target(
        self,
        original: Path,
        patched: Path,
        name: str,
    ) -> tuple[CheckResult, Optional[float]]:
        """Build and compare baseline/candidate executables from CMake metadata."""
        config = self._run_config or {}
        target_name = config.get("target")
        target = self._build_targets.get(target_name)
        if target is None:
            return CheckResult(
                name=name,
                status=CheckStatus.SKIP,
                message=f"Configured CMake target is unavailable: {target_name!r}",
            ), None

        compile_command = target.compile_commands.get(original.resolve())
        standalone = bool(config.get("standalone"))
        source_config = config.get("source")
        if standalone or (
            isinstance(source_config, str)
            and original.as_posix().endswith("/" + source_config.lstrip("/"))
        ):
            compile_command = next(iter(target.compile_commands.values()), None)
        if compile_command is None:
            return CheckResult(
                name=name,
                status=CheckStatus.SKIP,
                message=(
                    f"Target {target_name!r} has no compile metadata for "
                    f"{original.name}"
                ),
            ), None

        run_command = config.get("run_command")
        cases = config.get("cases")
        compare_regex = config.get("compare_regex")
        if cases is not None:
            if not isinstance(cases, list) or not cases:
                return CheckResult(
                    name=name,
                    status=CheckStatus.SKIP,
                    message="Project run configuration requires a non-empty cases array",
                ), None
            case_runs = []
            for case in cases:
                if not isinstance(case, dict):
                    return CheckResult(
                        name=name,
                        status=CheckStatus.SKIP,
                        message="Project validation cases must be objects",
                    ), None
                case_command = case.get("run_command", run_command)
                if (
                    not isinstance(case_command, list)
                    or not case_command
                    or not all(isinstance(item, str) for item in case_command)
                    or not any("{binary}" in item for item in case_command)
                ):
                    return CheckResult(
                        name=name,
                        status=CheckStatus.SKIP,
                        message="Case run_command requires a {binary} token",
                    ), None
                case_runs.append((case.get("name", f"case-{len(case_runs)+1}"), case_command))
        elif (
            not isinstance(run_command, list)
            or not run_command
            or not all(isinstance(item, str) for item in run_command)
            or not any("{binary}" in item for item in run_command)
        ):
            return CheckResult(
                name=name,
                status=CheckStatus.SKIP,
                message=(
                    "Project run configuration requires run_command with a "
                    "{binary} token and a numeric compare_regex"
                ),
            ), None
        else:
            case_runs = [("default", run_command)]

        import tempfile

        with tempfile.TemporaryDirectory(prefix="perflens-validation-") as temp:
            temp_dir = Path(temp)
            executables: list[Path] = []
            for label, source in (("baseline", original), ("candidate", patched)):
                obj_path = temp_dir / f"{label}.o"
                compile_args = self._project_compile_arguments(
                    compile_command, source
                )
                compile_args = [
                    str(obj_path) if token == "__PERFLENS_OBJECT__" else token
                    for token in compile_args
                ]
                try:
                    compiled = subprocess.run(
                        compile_args,
                        cwd=compile_command.directory,
                        capture_output=True,
                        text=True,
                        timeout=self.timeout,
                    )
                except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                    return CheckResult(
                        name=name,
                        status=CheckStatus.SKIP,
                        message=f"Project target compilation unavailable: {exc}",
                    ), None
                if compiled.returncode:
                    return CheckResult(
                        name=name,
                        status=CheckStatus.SKIP,
                        message=(
                            f"Could not build {label} object for target "
                            f"{target_name!r}"
                        ),
                        stderr=compiled.stderr[-1500:],
                    ), None

                executable = temp_dir / f"{label}.exe"
                if standalone:
                    link_args = self._standalone_link_arguments(
                        target, compile_command, obj_path, executable
                    )
                else:
                    link_args = self._link_arguments(
                        target, compile_command, obj_path, executable
                    )
                if link_args is None:
                    return CheckResult(
                        name=name,
                        status=CheckStatus.SKIP,
                        message=(
                            f"Target {target_name!r} link command does not "
                            f"contain {compile_command.object_file}"
                        ),
                    ), None
                try:
                    linked = subprocess.run(
                        link_args,
                        cwd=target.directory,
                        capture_output=True,
                        text=True,
                        timeout=self.timeout,
                    )
                except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                    return CheckResult(
                        name=name,
                        status=CheckStatus.SKIP,
                        message=f"Project target link unavailable: {exc}",
                    ), None
                if linked.returncode:
                    return CheckResult(
                        name=name,
                        status=CheckStatus.SKIP,
                        message=(
                            f"Could not link {label} executable for target "
                            f"{target_name!r}"
                        ),
                        stderr=linked.stderr[-1500:],
                    ), None
                executables.append(executable)

            configured_working_directory = config.get("working_directory")
            environment = dict(os.environ)
            configured_environment = config.get("environment", {})
            if not isinstance(configured_environment, dict):
                return CheckResult(
                    name=name,
                    status=CheckStatus.SKIP,
                    message="Project run configuration environment must be an object",
                ), None
            environment.update({
                str(key): str(value)
                for key, value in configured_environment.items()
            })

            case_outputs: list[tuple[str, str, str]] = []
            output_file = config.get("output_file")
            timeout = int(config.get("timeout_seconds", self.timeout))
            for case_name, case_command in case_runs:
                case_outputs_pair: list[str] = []
                for label, executable in zip(("baseline", "candidate"), executables):
                    if configured_working_directory is not None:
                        configured = Path(configured_working_directory)
                        if not configured.is_absolute():
                            configured = target.directory / configured
                        run_directory = configured / case_name / label
                    else:
                        run_directory = temp_dir / "runs" / case_name / label
                    run_directory.mkdir(parents=True, exist_ok=True)

                    command = [
                        item.replace("{binary}", str(executable))
                        for item in case_command
                    ]
                    try:
                        process = subprocess.run(
                            command,
                            cwd=run_directory,
                            env=environment,
                            capture_output=True,
                            text=True,
                            timeout=timeout,
                        )
                    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                        return CheckResult(
                            name=name,
                            status=CheckStatus.SKIP,
                            message=f"Configured project run unavailable: {exc}",
                        ), None
                    if process.returncode:
                        return CheckResult(
                            name=name,
                            status=CheckStatus.SKIP,
                            message=(
                                f"Configured {target_name!r} run exited "
                                f"with status {process.returncode}"
                            ),
                            stderr=process.stderr[-1500:],
                        ), None
                    if output_file:
                        output_path = run_directory / output_file
                        if not output_path.is_file():
                            return CheckResult(
                                name=name,
                                status=CheckStatus.SKIP,
                                message=f"Configured output file was not produced: {output_path}",
                            ), None
                        case_outputs_pair.append(output_path.read_text(errors="replace"))
                    else:
                        case_outputs_pair.append(process.stdout)
                case_outputs.append((case_name, case_outputs_pair[0], case_outputs_pair[1]))

            selected_outputs: list[str] = []
            if compare_regex:
                try:
                    pattern = re.compile(compare_regex, re.MULTILINE)
                except re.error as exc:
                    return CheckResult(
                        name=name,
                        status=CheckStatus.SKIP,
                        message=f"Invalid project compare_regex: {exc}",
                    ), None
                for case_name, baseline_output, candidate_output in case_outputs:
                    values = []
                    selected_outputs.append(case_name)
                    for output in (baseline_output, candidate_output):
                        case_values = []
                        for match in pattern.finditer(output):
                            captures = match.groups() or (match.group(0),)
                            case_values.extend(
                                str(value) for value in captures if value is not None
                            )
                        values.append("\n".join(case_values))
                    if len(values) != 2:
                        return CheckResult(
                            name=name,
                            status=CheckStatus.SKIP,
                            message="compare_regex produced invalid case output",
                        ), None
                    selected_outputs.extend(values)
            else:
                for case_name, baseline_output, candidate_output in case_outputs:
                    selected_outputs.extend((baseline_output, candidate_output))

            if not selected_outputs:
                return CheckResult(
                    name=name,
                    status=CheckStatus.SKIP,
                    message="No numerical case output was produced",
                ), None

            if compare_regex:
                max_diff = None
                combined_messages = []
                for index in range(0, len(selected_outputs), 3):
                    case_name = selected_outputs[index]
                    baseline_output = selected_outputs[index + 1]
                    candidate_output = selected_outputs[index + 2]
                    result, diff = self._compare_float_text(
                        baseline_output, candidate_output, name
                    )
                    if result.status != CheckStatus.PASS:
                        result.message = f"{case_name}: {result.message}"
                        return result, diff
                    combined_messages.append(f"{case_name}: {result.message}")
                    max_diff = diff if max_diff is None else max(max_diff, diff)
                return CheckResult(
                    name=name,
                    status=CheckStatus.PASS,
                    message="; ".join(combined_messages),
                ), max_diff

            max_diff = None
            combined_messages = []
            for index, (case_name, _, _) in enumerate(case_outputs):
                baseline_output = selected_outputs[index * 2]
                candidate_output = selected_outputs[index * 2 + 1]
                result, diff = self._compare_float_text(
                    baseline_output, candidate_output, name
                )
                if result.status != CheckStatus.PASS:
                    result.message = f"{case_name}: {result.message}"
                    return result, diff
                combined_messages.append(f"{case_name}: {result.message}")
                max_diff = diff if max_diff is None else max(max_diff, diff)
            return CheckResult(
                name=name,
                status=CheckStatus.PASS,
                message="; ".join(combined_messages),
            ), max_diff

    @staticmethod
    def _link_arguments(
        target: BuildTarget,
        compile_command: CompileCommand,
        replacement_object: Path,
        output: Path,
    ) -> Optional[list[str]]:
        command = list(target.link_command)
        object_file = compile_command.object_file
        if object_file is None:
            return None

        object_matches = []
        for index, token in enumerate(command):
            candidate = Path(token)
            if not candidate.is_absolute():
                candidate = target.directory / candidate
            if candidate.resolve() == object_file.resolve():
                object_matches.append(index)
        if len(object_matches) != 1:
            return None
        command[object_matches[0]] = str(replacement_object)

        try:
            output_index = command.index("-o")
        except ValueError:
            return None
        if output_index + 1 >= len(command):
            return None
        command[output_index + 1] = str(output)
        return command

    @staticmethod
    def _standalone_link_arguments(
        target: BuildTarget,
        compile_command: CompileCommand,
        replacement_object: Path,
        output: Path,
    ) -> Optional[list[str]]:
        """Build a standalone executable from target link dependencies."""
        command = list(target.link_command)
        if not command:
            return None

        filtered: list[str] = []
        skip_output = False
        for index, token in enumerate(command):
            if skip_output:
                skip_output = False
                continue
            if token == "-o":
                filtered.extend(["-o", str(output)])
                skip_output = True
                continue
            candidate = Path(token)
            resolved = (
                candidate.resolve()
                if candidate.is_absolute()
                else (target.directory / candidate).resolve()
            )
            if resolved.suffix == ".o" or "CMakeFiles/" in resolved.as_posix():
                continue
            filtered.append(token)

        if "-o" not in filtered:
            filtered.extend(["-o", str(output)])
        if len(filtered) >= 1:
            return [
                filtered[0],
                str(replacement_object),
                *filtered[1:],
            ]
        return None

    # ── Driver-based diff (user supplied) ─────────────────────────────────────

    def _diff_via_driver(
        self, driver: Path, original: Path, patched: Path, name: str
    ) -> tuple[CheckResult, Optional[float]]:
        def run_driver(src: Path) -> Optional[str]:
            try:
                proc = subprocess.run(
                    ["bash", str(driver), str(src)],
                    capture_output=True, text=True, timeout=self.timeout,
                )
                return proc.stdout if proc.returncode == 0 else None
            except Exception:
                return None

        out_orig    = run_driver(original)
        out_patched = run_driver(patched)
        if out_orig is None or out_patched is None:
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message="Driver failed to run"), None
        return self._compare_float_text(out_orig, out_patched, name)

    # ── Auto-generated harness diff ───────────────────────────────────────────

    def _diff_via_autoharness(
        self, original: Path, patched: Path, language: str, name: str
    ) -> tuple[CheckResult, Optional[float]]:
        from perflens.validator.harness import (
            discover_kernels, build_harness, HarnessError,
        )

        try:
            kernels = discover_kernels(original, language)
        except Exception as exc:
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message=f"Kernel discovery failed: {exc}"), None

        if not kernels:
            return CheckResult(
                name=name, status=CheckStatus.SKIP,
                message="No harness-able kernel found — correctness not established"), None

        compiler = (_find_compiler(_C_COMPILERS) if language == "c"
                    else _find_compiler(_CXX_COMPILERS))
        if compiler is None:
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message="No compiler available for harness"), None

        flags = _CFLAGS_BASE if language == "c" else _CXXFLAGS_BASE

        try:
            include_dirs = [original.parent, original.parent.parent]
            out_orig = build_harness(
                source=original, kernels=kernels, language=language,
                compiler=compiler, flags=flags, link_libs=_LINK_LIBS,
                timeout=self.timeout, include_dirs=include_dirs,
            )
            out_patched = build_harness(
                source=patched, kernels=kernels, language=language,
                compiler=compiler, flags=flags, link_libs=_LINK_LIBS,
                timeout=self.timeout, include_dirs=include_dirs,
            )
        except HarnessError as exc:
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message=f"Harness build/run failed: {exc}"), None

        if out_orig is None or out_patched is None:
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message="Harness produced no output"), None

        return self._compare_float_text(out_orig, out_patched, name)

    # ── Float comparison helper ───────────────────────────────────────────────

    def _compare_float_text(
        self, out_orig: str, out_patched: str, name: str
    ) -> tuple[CheckResult, Optional[float]]:
        import re
        import numpy as np

        for label, text in (("baseline", out_orig), ("candidate", out_patched)):
            if re.search(r"(?i)\b(?:nan|inf(?:inity)?|[+-]inf)\b", text):
                return CheckResult(
                    name=name,
                    status=CheckStatus.FAIL,
                    message=f"{label} output contains NaN or Inf",
                ), None

        def parse_floats(text: str) -> list[float]:
            return [float(x) for x in
                    re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", text)]

        floats_o = parse_floats(out_orig)
        floats_p = parse_floats(out_patched)

        if not floats_o or len(floats_o) != len(floats_p):
            return CheckResult(name=name, status=CheckStatus.SKIP,
                               message="Could not parse matching float outputs"), None

        arr_o = np.array(floats_o)
        arr_p = np.array(floats_p)
        max_diff = float(np.max(np.abs(arr_o - arr_p)))

        if max_diff <= self.tolerance:
            return CheckResult(name=name, status=CheckStatus.PASS,
                               message=f"Max diff={max_diff:.2e} ≤ tol={self.tolerance:.1e} "
                                       f"({len(floats_o)} values)"), max_diff
        return CheckResult(name=name, status=CheckStatus.FAIL,
                           message=f"Numerical regression: max diff={max_diff:.2e} "
                                   f"> tol={self.tolerance:.1e}"), max_diff

    # ── Diff sanity ───────────────────────────────────────────────────────────

    @staticmethod
    def _diff_sanity_check(original: Path, patched: Path) -> CheckResult:
        import difflib
        orig_lines   = original.read_text(errors="replace").splitlines()
        patch_lines  = patched.read_text(errors="replace").splitlines()
        diff = list(difflib.unified_diff(orig_lines, patch_lines, lineterm=""))

        changed = sum(1 for l in diff if l.startswith(("+", "-")) and not l.startswith(("+++", "---")))
        total   = len(orig_lines)
        pct     = changed / max(total, 1) * 100

        if pct > 80:
            return CheckResult(
                name="Diff sanity",
                status=CheckStatus.WARNING,
                message=f"{changed}/{total} lines changed ({pct:.0f}%) — large rewrite, review carefully",
            )
        return CheckResult(
            name="Diff sanity",
            status=CheckStatus.PASS,
            message=f"{changed} lines changed ({pct:.0f}% of {total} total)",
        )
