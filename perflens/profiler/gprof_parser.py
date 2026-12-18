"""Parser for the flat-profile section of GNU gprof text reports."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from perflens.profiler.models import Hotspot, ProfileData

_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_FORTRAN_MODULE = re.compile(r"^__(?P<module>.+)_MOD_.+$", re.IGNORECASE)


class GprofParser:
    """Parse sampled self-time rows from a GNU gprof flat profile."""

    def parse(
        self,
        report_path: Optional[Path],
        source: Optional[Path] = None,
    ) -> ProfileData:
        if report_path is None:
            return ProfileData(
                tool="gprof",
                source=source,
                report_path=None,
                total_time_ms=0.0,
            )

        text = report_path.read_text(errors="replace")
        lines = text.splitlines()
        try:
            flat_profile = next(
                index for index, line in enumerate(lines)
                if line.strip().lower() == "flat profile:"
            )
        except StopIteration as exc:
            raise ValueError(f"Invalid gprof report: missing Flat profile section: {report_path}") from exc

        source_files = self._source_files(source)
        hotspots: list[Hotspot] = []
        total_time_ms = 0.0
        in_rows = False

        for line in lines[flat_profile + 1:]:
            if line.strip().lower().startswith(("call graph", "index by function name")):
                break

            columns = line.split()
            if len(columns) < 4 or not all(_NUMBER.fullmatch(value) for value in columns[:3]):
                continue

            cpu_time_pct, _, self_time_s = map(float, columns[:3])
            if cpu_time_pct < 0 or self_time_s < 0:
                continue

            tail = columns[3:]
            calls: Optional[int] = None
            per_call_ms: list[float] = []
            if tail and re.fullmatch(r"\d+", tail[0]):
                calls = int(tail.pop(0))
            while tail and len(per_call_ms) < 2 and _NUMBER.fullmatch(tail[0]):
                per_call_ms.append(float(tail.pop(0)))

            function = " ".join(tail).strip()
            if not function or self_time_s <= 0:
                continue

            in_rows = True
            total_time_ms += self_time_s * 1000.0
            hotspots.append(Hotspot(
                function=function,
                module="",
                source_file=self._source_for_function(function, source_files),
                start_line=0,
                cpu_time_pct=cpu_time_pct,
                cpu_time_ms=self_time_s * 1000.0,
                cpi=None,
                llc_miss_rate=None,
                mem_bound_pct=None,
                compute_bound_pct=None,
                vectorization_pct=None,
                gflops=None,
                arithmetic_intensity=None,
                metadata={
                    "calls": calls,
                    "self_ms_per_call": per_call_ms[0] if per_call_ms else None,
                    "total_ms_per_call": per_call_ms[1] if len(per_call_ms) > 1 else None,
                    "time_basis": "gprof sampled self CPU time",
                },
            ))

        if not in_rows or total_time_ms <= 0:
            raise ValueError(f"Invalid gprof report: no non-zero flat-profile rows: {report_path}")

        return ProfileData(
            tool="gprof",
            source=source,
            report_path=report_path,
            total_time_ms=total_time_ms,
            hotspots=sorted(hotspots, key=lambda hotspot: hotspot.cpu_time_ms, reverse=True),
            raw_metadata={"time_basis": "gprof sampled self CPU time"},
        )

    @staticmethod
    def _source_files(source: Optional[Path]) -> dict[str, list[Path]]:
        if source is None:
            return {}

        root = source if source.is_dir() else source.parent
        if not root.is_dir():
            return {}

        supported = {".c", ".cc", ".cpp", ".cxx", ".f", ".f90", ".f95", ".f03", ".f08", ".for"}
        files: dict[str, list[Path]] = {}
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in supported:
                continue
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                continue
            files.setdefault(path.stem.lower(), []).append(path)
        return files

    @staticmethod
    def _source_for_function(
        function: str,
        source_files: dict[str, list[Path]],
    ) -> Optional[str]:
        module_match = _FORTRAN_MODULE.fullmatch(function)
        if module_match:
            stem = module_match.group("module").lower()
            for suffix in ("_module", "_mod"):
                if stem.endswith(suffix):
                    stem = stem[:-len(suffix)]
                    break
        else:
            stem = function[:-1] if function.endswith("_") else function

        matches = source_files.get(stem.lower(), [])
        if len(matches) != 1:
            return None
        return matches[0].name
