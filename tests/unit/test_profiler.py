"""Unit tests for perflens.profiler — VTune and HPCToolkit parsers."""

from __future__ import annotations

import io
import textwrap
from pathlib import Path

import pytest
from rich.console import Console

from perflens.profiler.dispatcher import parse_profile
from perflens.profiler.gprof_parser import GprofParser
from perflens.profiler.models import Hotspot, ProfileData
from perflens.profiler.vtune_parser import VTuneParser
from perflens.profiler.hpctoolkit_parser import HPCToolkitParser


# ── VTune CSV ─────────────────────────────────────────────────────────────────

VTUNE_CSV_SIMPLE = textwrap.dedent("""\
    Function,Module,CPU Time,CPU Time (%),CPI Rate,L3 Cache Miss Rate,Memory Bound (%)
    compute_flux,libsolver.so,2500.5,45.3,1.82,0.12,62.1
    update_wetcells,libsolver.so,1200.0,21.7,1.21,0.03,18.4
    _start,solver,50.0,0.9,0.95,,
    MPI_Waitall,libmpi.so,800.0,14.5,,,
""")

VTUNE_CSV_WITH_METADATA = textwrap.dedent("""\
    # VTune Profiler Report
    # Report: Hotspots
    # Date: 2025-06-01
    Function (Full),Module,Source File,Start Line,CPU Time (ms),CPI,Vectorization (%),Arithmetic Intensity
    compute_flux,solver,src/solver.c,142,3200.0,1.82,72.4,1.85
    extrapolate_second_order,solver,src/extrapolate.c,87,1800.0,2.14,41.2,0.42
    update_conserved,solver,src/update.c,201,950.0,1.05,88.1,3.21
""")


def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


def test_vtune_csv_basic(tmp_path):
    csv = _write(tmp_path, "report.csv", VTUNE_CSV_SIMPLE)
    pd = VTuneParser().parse(report_path=csv)
    assert pd.tool == "vtune"
    assert len(pd.hotspots) >= 3
    assert pd.total_time_ms == pytest.approx(4550.5)
    # Top hotspot should be compute_flux
    top = pd.top_hotspots(1)[0]
    assert "compute_flux" in top.function or top.cpu_time_ms >= 2000


def test_vtune_tsv_seconds_converted_to_ms(tmp_path):
    report = _write(
        tmp_path,
        "vtune_hotspots.tsv",
        "# Report: Function Hotspots\n"
        "# CPU Time measurements\n"
        "Function\tCPU Time\tCPU Time:Effective Time\n"
        "compute_flux\t0.099994\t0.080000\n"
        "update_cells\t0.050000\t0.040000\n",
    )
    pd = VTuneParser().parse(report_path=report)
    hotspot = next(h for h in pd.hotspots if h.function == "compute_flux")
    assert hotspot.cpu_time_ms == pytest.approx(99.994)


def test_vtune_tsv_explicit_milliseconds_not_scaled(tmp_path):
    report = _write(
        tmp_path,
        "vtune_hotspots.tsv",
        "# CPU Time units: seconds\n"
        "Function (Full)\tCPU Time (ms)\n"
        "compute_flux\t99.994\n",
    )
    pd = VTuneParser().parse(report_path=report)
    hotspot = next(h for h in pd.hotspots if h.function == "compute_flux")
    assert hotspot.cpu_time_ms == pytest.approx(99.994)


def test_vtune_csv_explicit_seconds_converted_to_ms(tmp_path):
    report = _write(
        tmp_path,
        "vtune_seconds.csv",
        "Function,CPU Time (s)\n"
        "compute_flux,0.099994\n",
    )
    pd = VTuneParser().parse(report_path=report)
    hotspot = next(h for h in pd.hotspots if h.function == "compute_flux")
    assert hotspot.cpu_time_ms == pytest.approx(99.994)


def test_vtune_csv_metadata_seconds_converted_to_ms(tmp_path):
    report = _write(
        tmp_path,
        "vtune_metadata_seconds.csv",
        "# CPU Time units: seconds\n"
        "Function,CPU Time\n"
        "compute_flux,0.099994\n",
    )
    pd = VTuneParser().parse(report_path=report)
    hotspot = next(h for h in pd.hotspots if h.function == "compute_flux")
    assert hotspot.cpu_time_ms == pytest.approx(99.994)


def test_vtune_tsv_preserves_project_source_attribution_columns(tmp_path):
    report = _write(
        tmp_path,
        "hotspots.tsv",
        "# VTune Profiler Hotspots report\n"
        "# Collected on: 2026-11-11\n"
        "Function (Full)\tModule\tSource File\tSource Location\tCPU Time (ms)\n"
        "solver::step()\twater.exe\tParallelSolver/ShallowWater.cpp\t"
        "ParallelSolver/ShallowWater.cpp:42\t12.5\n",
    )
    pd = VTuneParser().parse(report_path=report)
    hotspot = pd.hotspots[0]

    assert hotspot.function == "solver::step()"
    assert hotspot.module == "water.exe"
    assert hotspot.source_file == "ParallelSolver/ShallowWater.cpp"
    assert hotspot.source_location == "ParallelSolver/ShallowWater.cpp:42"
    assert hotspot.start_line == 0
    assert hotspot.cpu_time_ms == pytest.approx(12.5)


def test_vtune_csv_preserves_full_source_column(tmp_path):
    report = _write(
        tmp_path,
        "hotspots.csv",
        "Function,Module,Source File (Full),CPU Time (ms)\n"
        'step,water.exe,"/project/ParallelSolver/ShallowWater.cpp",5.25\n',
    )
    hotspot = VTuneParser().parse(report_path=report).hotspots[0]

    assert hotspot.source_file == "/project/ParallelSolver/ShallowWater.cpp"
    assert hotspot.cpu_time_ms == pytest.approx(5.25)


def test_vtune_csv_cpi_parsed(tmp_path):
    csv = _write(tmp_path, "report.csv", VTUNE_CSV_SIMPLE)
    pd = VTuneParser().parse(report_path=csv)
    hotspot = next((h for h in pd.hotspots if "compute_flux" in h.function), None)
    assert hotspot is not None
    assert hotspot.cpi is not None
    assert abs(hotspot.cpi - 1.82) < 0.01


def test_vtune_csv_percentages_sum_approx_100(tmp_path):
    csv = _write(tmp_path, "report.csv", VTUNE_CSV_SIMPLE)
    pd = VTuneParser().parse(report_path=csv)
    total_pct = sum(h.cpu_time_pct for h in pd.hotspots)
    # Should be ~100% (may be slightly off due to rounding/incomplete data)
    assert 80.0 <= total_pct <= 120.0


def test_vtune_csv_with_metadata_header(tmp_path):
    """Parser should skip comment/metadata lines and find the real header."""
    csv = _write(tmp_path, "report2.csv", VTUNE_CSV_WITH_METADATA)
    pd = VTuneParser().parse(report_path=csv)
    assert len(pd.hotspots) >= 2


def test_vtune_csv_arithmetic_intensity(tmp_path):
    csv = _write(tmp_path, "report3.csv", VTUNE_CSV_WITH_METADATA)
    pd = VTuneParser().parse(report_path=csv)
    ai_hotspots = [h for h in pd.hotspots if h.arithmetic_intensity is not None]
    assert len(ai_hotspots) >= 1


def test_vtune_no_report_returns_empty():
    pd = VTuneParser().parse(report_path=None)
    assert pd.total_time_ms == 0.0
    assert pd.hotspots == []


def test_vtune_nonexistent_path_raises(tmp_path):
    with pytest.raises(Exception):
        VTuneParser().parse(report_path=tmp_path / "nonexistent.csv")


# ── VTune XML ─────────────────────────────────────────────────────────────────

VTUNE_XML = textwrap.dedent("""\
    <?xml version="1.0" encoding="UTF-8"?>
    <report>
      <functions>
        <function name="compute_flux" module="solver" startLine="142" cpuTime="3200.0"
                  cpiRate="1.82" l3CacheMissRate="12.0" memoryBound="62.1" vectorizationPct="72.4"/>
        <function name="extrapolate" module="solver" startLine="87" cpuTime="1800.0"
                  cpiRate="2.14" l3CacheMissRate="3.0" memoryBound="18.4"/>
      </functions>
    </report>
""")


def test_vtune_xml_basic(tmp_path):
    xml = _write(tmp_path, "report.xml", VTUNE_XML)
    pd = VTuneParser().parse(report_path=xml)
    assert len(pd.hotspots) == 2
    assert pd.total_time_ms == 5000.0


def test_vtune_xml_cpi(tmp_path):
    xml = _write(tmp_path, "report.xml", VTUNE_XML)
    pd = VTuneParser().parse(report_path=xml)
    h = next(h for h in pd.hotspots if "compute_flux" in h.function)
    assert abs(h.cpi - 1.82) < 0.01


# ── HPCToolkit ────────────────────────────────────────────────────────────────

HPCTOOLKIT_CSV = textwrap.dedent("""\
    # HPCToolkit Profile
    # Generated by hpcproftt
    Procedure,Inclusive Time (ms),Module,File,Line
    compute_flux,4100.0,solver,src/solver.c,142
    update_wetcells,1900.0,solver,src/update.c,67
    MPI_Waitall,300.0,libmpi.so,,
""")

GPROF_FLAT_PROFILE = textwrap.dedent("""\
    Flat profile:

    Each sample counts as 0.01 seconds.
      %   cumulative   self              self     total
     time   seconds   seconds    calls  ms/call  ms/call  name
     32.18      3.35     3.35      174    19.25    19.25  __advec_cell_driver_module_MOD_advec_cell_driver
     19.02      5.33     1.98       87    22.76    22.76  __flux_calc_module_MOD_flux_calc
      0.00      5.33     0.00                             _start

    %         time used by this function.

    Call graph
""")


def test_gprof_flat_profile_and_fortran_source_attribution(tmp_path):
    source = tmp_path / "advec_cell_driver.f90"
    source.write_text("module advec_cell_driver_module\\nend module\\n")
    report = _write(tmp_path, "gprof.txt", GPROF_FLAT_PROFILE)

    pd = parse_profile(tool="gprof", report_path=report, source=tmp_path)

    assert pd.tool == "gprof"
    assert pd.total_time_ms == pytest.approx(5330.0)
    assert pd.hotspots[0].function == "__advec_cell_driver_module_MOD_advec_cell_driver"
    assert pd.hotspots[0].source_file == "advec_cell_driver.f90"
    assert pd.hotspots[0].cpu_time_pct == pytest.approx(32.18)
    assert pd.hotspots[0].metadata["calls"] == 174
    assert len(pd.hotspots) == 2


def test_gprof_rejects_report_without_flat_profile(tmp_path):
    report = _write(tmp_path, "invalid.txt", "not a gprof report\\n")

    with pytest.raises(ValueError, match="missing Flat profile section"):
        GprofParser().parse(report_path=report)


def test_hpctoolkit_csv_basic(tmp_path):
    csv = _write(tmp_path, "hpc.csv", HPCTOOLKIT_CSV)
    pd = HPCToolkitParser().parse(report_path=csv)
    assert pd.tool == "hpctoolkit"
    assert len(pd.hotspots) >= 2


def test_hpctoolkit_csv_top_hotspot(tmp_path):
    csv = _write(tmp_path, "hpc.csv", HPCTOOLKIT_CSV)
    pd = HPCToolkitParser().parse(report_path=csv)
    top = pd.top_hotspots(1)[0]
    assert "compute_flux" in top.function


def test_hpctoolkit_percentages(tmp_path):
    csv = _write(tmp_path, "hpc.csv", HPCTOOLKIT_CSV)
    pd = HPCToolkitParser().parse(report_path=csv)
    total_pct = sum(h.cpu_time_pct for h in pd.hotspots)
    assert abs(total_pct - 100.0) < 0.1


# ── Dispatcher ────────────────────────────────────────────────────────────────

def test_dispatcher_vtune(tmp_path):
    csv = _write(tmp_path, "report.csv", VTUNE_CSV_SIMPLE)
    pd = parse_profile(tool="vtune", report_path=csv)
    assert pd.tool == "vtune"


def test_dispatcher_hpctoolkit(tmp_path):
    csv = _write(tmp_path, "hpc.csv", HPCTOOLKIT_CSV)
    pd = parse_profile(tool="hpctoolkit", report_path=csv)
    assert pd.tool == "hpctoolkit"


def test_dispatcher_unknown_tool(tmp_path):
    with pytest.raises(ValueError, match="Unknown profiling tool"):
        parse_profile(tool="amplxe", report_path=None)


# ── ProfileData model ─────────────────────────────────────────────────────────

def test_profiledata_top_hotspots_sorted():
    pd = ProfileData(
        tool="vtune", source=None, report_path=None, total_time_ms=1000.0,
        hotspots=[
            Hotspot("a", "", None, 0, 10.0, 100.0, None, None, None, None, None, None, None),
            Hotspot("b", "", None, 0, 80.0, 800.0, None, None, None, None, None, None, None),
            Hotspot("c", "", None, 0, 10.0, 100.0, None, None, None, None, None, None, None),
        ],
    )
    top = pd.top_hotspots(2)
    assert top[0].function == "b"
    assert len(top) == 2


def test_profiledata_to_dict():
    import json
    pd = ProfileData(
        tool="vtune", source=None, report_path=None, total_time_ms=5000.0,
        hotspots=[Hotspot("flux", "solver", "solver.c", 142, 60.0, 3000.0,
                          1.8, 0.12, 0.62, 0.15, 0.72, 8.5, 1.85)],
    )
    d = pd.to_dict()
    json.dumps(d)   # must be serialisable
    assert d["total_time_ms"] == 5000.0
    assert len(d["hotspots"]) == 1


def test_profiledata_summary_displays_percentage_metrics():
    pd = ProfileData(
        tool="vtune", source=None, report_path=None, total_time_ms=1000.0,
        hotspots=[Hotspot("flux", "solver", None, 1, 100.0, 1000.0,
                          None, None, 0.2, None, 0.8, None, None)],
    )
    output = io.StringIO()
    pd.print_summary(Console(file=output, width=120))

    captured = output.getvalue()
    assert "20.0%" in captured
    assert "80.0%" in captured


def test_hotspot_to_dict():
    h = Hotspot("flux", "solver", "solver.c", 142, 45.3, 2500.5,
                1.82, 0.12, 0.62, 0.18, 0.72, 9.1, 1.85)
    d = h.to_dict()
    assert d["function"] == "flux"
    assert d["cpu_time_ms"] == 2500.5


@pytest.mark.parametrize("suffix,content", [
    (".csv", "this is not a VTune CSV\\n"),
    (".txt", "this is not a VTune report\\n"),
])
def test_vtune_rejects_invalid_or_unsupported_report(tmp_path, suffix, content):
    report = _write(tmp_path, "bad" + suffix, content)
    with pytest.raises(ValueError):
        VTuneParser().parse(report_path=report)


def test_hpctoolkit_rejects_invalid_csv(tmp_path):
    report = _write(tmp_path, "bad.csv", "not,a,profile\\n1,2,3\\n")
    with pytest.raises(ValueError, match="Invalid HPCToolkit CSV"):
        HPCToolkitParser().parse(report_path=report)


def test_hpctoolkit_rejects_unsupported_extension(tmp_path):
    report = _write(tmp_path, "bad.txt", "not a profile\\n")
    with pytest.raises(ValueError, match="Unsupported HPCToolkit"):
        HPCToolkitParser().parse(report_path=report)
