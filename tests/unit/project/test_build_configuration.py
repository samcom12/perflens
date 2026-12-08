from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from perflens.project.build_system import BuildDriver, _load_compile_commands
from perflens.project.models import BuildSystem, ProjectGraph, SourceFile


def test_compile_commands_resolves_relative_source_from_entry_directory(tmp_path):
    build_dir = tmp_path / "build"
    source = tmp_path / "src" / "solver.cpp"
    build_dir.mkdir()
    source.parent.mkdir()
    source.write_text("int solver() { return 0; }\n")
    database = build_dir / "compile_commands.json"
    database.write_text(
        '[{"directory":"%s","file":"../src/solver.cpp",'
        '"arguments":["g++","-c","../src/solver.cpp"]}]' % build_dir
    )

    commands = _load_compile_commands(database)

    assert source.resolve() in commands
    assert commands[source.resolve()].directory == build_dir.resolve()


def test_existing_cmake_metadata_supplies_target_compile_and_link_flags(tmp_path):
    root = tmp_path / "project"
    source = root / "src" / "solver.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int solver() { return 0; }\n")

    build_dir = root / "build" / "output"
    target_dir = build_dir / "CMakeFiles" / "solver.dir"
    target_dir.mkdir(parents=True)
    (build_dir / "CMakeCache.txt").write_text(
        f"CMAKE_HOME_DIRECTORY:INTERNAL={root}\n"
    )
    (target_dir / "flags.make").write_text(
        "CXX_DEFINES = -DPROJECT_VALUE=7\n"
        f"CXX_INCLUDES = -I{root / 'include'}\n"
        "CXX_FLAGS = -fopenmp -O3 -std=c++17\n"
    )
    object_name = "CMakeFiles/solver.dir/src/solver.cpp.o"
    (target_dir / "build.make").write_text(
        f"/usr/bin/g++ $(CXX_DEFINES) $(CXX_INCLUDES) $(CXX_FLAGS) "
        f"-o {object_name} -c {source}\n"
    )
    (target_dir / "link.txt").write_text(
        f"/usr/bin/g++ {object_name} -o solver -fopenmp\n"
    )

    source_file = SourceFile(source, "cpp")
    graph = ProjectGraph(
        root=root,
        build_system=BuildSystem.CMAKE,
        files={source: source_file},
    )
    driver = BuildDriver(graph, hardware=SimpleNamespace())

    driver._load_existing_build_configuration()

    command = graph.compile_commands[source.resolve()]
    assert command.target == "solver"
    assert command.object_file == (build_dir / object_name).resolve()
    assert "-DPROJECT_VALUE=7" in command.arguments
    assert f"-I{root / 'include'}" in command.arguments
    assert "-fopenmp" in command.arguments
    assert graph.build_targets["solver"].link_command[-1] == "-fopenmp"
    assert source_file.compile_command is command
