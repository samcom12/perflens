from __future__ import annotations

from pathlib import Path

from rich.console import Console

from perflens.pipeline.project_pipeline import ProjectPipeline
from perflens.profiler.models import Hotspot, ProfileData
from perflens.project.models import BuildSystem, ProjectGraph, SourceFile


def _hotspot(
    source_file: str | None,
    source_location: str | None = None,
    function: str = "kernel",
) -> Hotspot:
    return Hotspot(
        function=function,
        module="solver",
        source_file=source_file,
        start_line=0,
        cpu_time_pct=25.0,
        cpu_time_ms=1.0,
        cpi=None,
        llc_miss_rate=None,
        mem_bound_pct=None,
        compute_bound_pct=None,
        vectorization_pct=None,
        gflops=None,
        arithmetic_intensity=None,
        source_location=source_location,
    )


def test_profile_attributes_reliable_paths_and_reports_unresolved(
    tmp_path: Path, monkeypatch
):
    root = tmp_path / "water"
    source_path = root / "ParallelSolver" / "ShallowWater.cpp"
    source_path.parent.mkdir(parents=True)
    source_path.write_text("void step() {}\n")
    source_file = SourceFile(source_path, "cpp")
    graph = ProjectGraph(
        root=root,
        build_system=BuildSystem.CMAKE,
        files={source_path: source_file},
    )
    profile = ProfileData(
        tool="vtune",
        source=None,
        report_path=None,
        total_time_ms=100.0,
        hotspots=[
            _hotspot(str(source_path), function="absolute_path"),
            _hotspot(
                "/old/checkouts/water/ParallelSolver/ShallowWater.cpp",
                "ParallelSolver/ShallowWater.cpp:7",
                function="relocated_absolute_path",
            ),
            _hotspot(
                None,
                "ParallelSolver/ShallowWater.cpp:42",
                function="relative_location",
            ),
            _hotspot("[Unknown]", function="unknown_source"),
            _hotspot("/opt/lib/libmpi.so", function="external_source"),
        ],
    )
    monkeypatch.setattr(
        "perflens.profiler.dispatcher.parse_profile",
        lambda **kwargs: profile,
    )

    pipeline = ProjectPipeline(
        root=root,
        profile_report=root / "hotspots.tsv",
        console=Console(record=True),
    )
    pipeline._step_profile(graph)

    assert source_file.hotspot_pct == 75.0
    assert source_file.hotspot_lines == [7, 42]
    assert [hotspot.function for hotspot in profile.unresolved_hotspots] == [
        "unknown_source",
        "external_source",
    ]
    assert "2 unresolved" in pipeline.console.export_text()


def test_profile_does_not_guess_ambiguous_basename(tmp_path: Path):
    root = tmp_path / "project"
    source_a = SourceFile(root / "a" / "kernel.cpp", "cpp")
    source_b = SourceFile(root / "b" / "kernel.cpp", "cpp")
    matches = {
        source_a.path.resolve(): source_a,
        source_b.path.resolve(): source_b,
    }
    by_name = {"kernel.cpp": [source_a, source_b]}

    result = ProjectPipeline._resolve_hotspot_source(
        "kernel.cpp",
        None,
        root.resolve(),
        matches,
        by_name,
    )

    assert result is None


def test_profile_attributes_unique_function_when_vtune_source_is_unknown(tmp_path: Path):
    root = tmp_path / "project"
    source_path = root / "SerialSolver" / "serial.cpp"
    source_path.parent.mkdir(parents=True)
    source_path.write_text(
        "void SpatialDiscretisation(double *u, int Nx, int Ny) {\n"
        "    return;\n"
        "}\n"
    )
    source_file = SourceFile(source_path, "cpp")
    matches = {source_path.resolve(): source_file}

    result = ProjectPipeline._resolve_hotspot_source(
        "[Unknown]",
        None,
        root.resolve(),
        matches,
        {},
        "SpatialDiscretisation",
    )

    assert result is source_file


def test_profile_does_not_guess_duplicate_or_external_function(tmp_path: Path):
    root = tmp_path / "project"
    source_a = root / "a" / "kernel.cpp"
    source_b = root / "b" / "kernel.cpp"
    source_a.parent.mkdir(parents=True)
    source_b.parent.mkdir(parents=True)
    source_a.write_text("void kernel(int n) { }\n")
    source_b.write_text("void kernel(int n) { }\n")
    file_a = SourceFile(source_a, "cpp")
    file_b = SourceFile(source_b, "cpp")
    matches = {source_a.resolve(): file_a, source_b.resolve(): file_b}

    duplicate = ProjectPipeline._resolve_hotspot_source(
        "[Unknown]", None, root.resolve(), matches, {}, "kernel",
    )
    external = ProjectPipeline._resolve_hotspot_source(
        "[Unknown]", None, root.resolve(), matches, {}, "_int_free",
    )

    assert duplicate is None
    assert external is None
