"""Offline tests for bus factor, load balancing, and CODEOWNERS generation."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from conftest import DAY, commit, write_file
from steward.cli import build_parser, main
from steward.expertise import compute_file_scores
from steward.owners import (
    DEFAULT_MAX_LOAD,
    Assignment,
    DirectoryOwnership,
    aggregate_directories,
    balance_assignments,
    bus_factor,
    codeowners_pattern,
    directory_of,
    generate_codeowners,
    normalize_owner,
    owner_handle,
    render_codeowners,
    review_load,
    top_author,
)


def _now() -> int:
    """Wall-clock timestamp; the CLI scores against the current time."""
    return int(datetime.now(UTC).timestamp())


def _codeowners_rules(out: str) -> list[str]:
    """Non-empty, non-comment rules of a rendered CODEOWNERS file."""
    rules = [line for line in out.splitlines() if line and not line.startswith("#")]
    assert rules, "expected at least one CODEOWNERS rule"
    return rules


def _assert_valid_rules(rules: list[str]) -> None:
    for rule in rules:
        pattern, *owners = rule.split()
        assert pattern == "*" or pattern.startswith("/"), rule
        assert owners, rule
        assert all(owner.startswith("@") for owner in owners), rule


def _build_repo(repo: Path, now: int) -> None:
    """A small multi-author, multi-directory history."""
    write_file(repo, "app.py", "a\n" * 10)
    commit(repo, "alice", now - DAY, "alice app")
    write_file(repo, "src/core.py", "c\n" * 8)
    commit(repo, "alice", now - DAY, "alice core")
    write_file(repo, "src/core.py", "c\n" * 8 + "d\n" * 4)
    commit(repo, "bob", now - DAY, "bob core")
    write_file(repo, "tests/test_core.py", "t\n" * 6)
    commit(repo, "carol", now - DAY, "carol tests")


# --- bus factor ------------------------------------------------------------


def test_bus_factor_empty_and_zero_scores() -> None:
    assert bus_factor({}) == 0
    assert bus_factor({"alice": 0.0}) == 0


def test_bus_factor_single_author() -> None:
    assert bus_factor({"alice": 10.0}) == 1


def test_bus_factor_exact_half_counts_as_covered() -> None:
    # 50% exactly covers the 50% threshold, so a single author suffices.
    assert bus_factor({"alice": 50.0, "bob": 30.0, "carol": 20.0}) == 1


def test_bus_factor_needs_two_authors() -> None:
    assert bus_factor({"alice": 40.0, "bob": 35.0, "carol": 25.0}) == 2


def test_bus_factor_even_three_way_split() -> None:
    assert bus_factor({"alice": 34.0, "bob": 33.0, "carol": 33.0}) == 2


def test_bus_factor_high_threshold_needs_everyone() -> None:
    scores = {"alice": 34.0, "bob": 33.0, "carol": 33.0}
    assert bus_factor(scores, threshold=0.9) == 3


def test_bus_factor_from_crafted_history(repo: Path, now: int) -> None:
    write_file(repo, "pkg/a.py", "a\n" * 40)
    commit(repo, "alice", now - DAY, "a")
    write_file(repo, "pkg/b.py", "b\n" * 35)
    commit(repo, "bob", now - DAY, "b")
    write_file(repo, "pkg/c.py", "c\n" * 25)
    commit(repo, "carol", now - DAY, "c")

    dirs = aggregate_directories(compute_file_scores(repo, now=now))
    pkg = dirs["pkg"]
    assert [author for author, _ in pkg.top_experts] == ["alice", "bob", "carol"]
    assert pkg.bus_factor == 2  # 40% alone is short of 50%; 40% + 35% covers it
    assert pkg.pattern == "/pkg/"
    assert pkg.files == ["pkg/a.py", "pkg/b.py", "pkg/c.py"]


def test_bus_factor_single_author_history(repo: Path, now: int) -> None:
    write_file(repo, "solo/x.py", "x\n" * 10)
    commit(repo, "alice", now - DAY, "x")
    dirs = aggregate_directories(compute_file_scores(repo, now=now))
    assert dirs["solo"].bus_factor == 1


# --- path helpers ----------------------------------------------------------


def test_directory_of() -> None:
    assert directory_of("app.py") == "."
    assert directory_of("src/core.py") == "src"
    assert directory_of("a/b/c.py") == "a/b"


def test_codeowners_pattern() -> None:
    assert codeowners_pattern(".") == "/*"
    assert codeowners_pattern("src") == "/src/"
    assert codeowners_pattern("a/b") == "/a/b/"


def test_owner_handle_slugifies_names() -> None:
    assert owner_handle("alice") == "@alice"
    assert owner_handle("Alice Smith") == "@alice-smith"
    assert owner_handle("weird??name") == "@weird-name"


def test_normalize_owner() -> None:
    assert normalize_owner("@alice") == "@alice"
    assert normalize_owner("@org/team") == "@org/team"
    assert normalize_owner("alice@example.com") == "alice@example.com"
    assert normalize_owner("alice") == "@alice"


def test_top_author() -> None:
    scores = {"a.py": {"alice": 3.0, "bob": 1.0}, "b.py": {"bob": 5.0}}
    assert top_author(scores) == "bob"
    assert top_author({}) is None


# --- directory aggregation -------------------------------------------------


def test_aggregate_directories() -> None:
    file_scores = {
        "src/a.py": {"alice": 8.0, "bob": 4.0},
        "src/deep/b.py": {"alice": 2.0, "carol": 1.0},
        "root.py": {"carol": 7.0},
    }
    dirs = aggregate_directories(file_scores)
    assert list(dirs) == [".", "src", "src/deep"]
    assert dirs["."].pattern == "/*"
    assert dirs["."].author_scores == {"carol": 7.0}
    assert dirs["src"].author_scores == {"alice": 10.0, "bob": 4.0}
    assert dirs["src"].total_score == 14.0
    assert dirs["src"].bus_factor == 1
    assert dirs["src"].files == ["src/a.py"]
    assert dirs["src/deep"].pattern == "/src/deep/"
    assert dirs["src/deep"].bus_factor == 1


# --- load balancing --------------------------------------------------------


def _synthetic_dirs() -> dict[str, DirectoryOwnership]:
    return aggregate_directories(
        {
            "a/x.py": {"alice": 10.0, "bob": 4.0},
            "b/y.py": {"alice": 9.0, "carol": 3.0},
            "c/z.py": {"bob": 8.0, "carol": 2.0},
            "d/w.py": {"carol": 7.0, "bob": 1.0},
        }
    )


def test_balance_assignments_primary_and_secondary() -> None:
    assignments = balance_assignments(_synthetic_dirs(), max_load=2, fallback="@fallback")
    assert [a.directory for a in assignments] == ["a", "b", "c", "d"]
    assert assignments[0].owners == ["@alice", "@bob"]
    assert assignments[1].owners == ["@alice", "@carol"]
    assert assignments[2].owners == ["@bob", "@carol"]
    # every expert is at max load, so the fallback owner takes over
    assert assignments[3].owners == ["@fallback"]


def test_balance_assignments_respects_max_load() -> None:
    assignments = balance_assignments(_synthetic_dirs(), max_load=2, fallback="@fallback")
    load = review_load(assignments)
    assert load == {"@alice": 2, "@bob": 2, "@carol": 2, "@fallback": 1}
    assert max(load.values()) <= 2


def test_balance_assignments_skips_loaded_top_expert() -> None:
    dirs = aggregate_directories(
        {
            "e/x.py": {"alice": 10.0, "bob": 1.0},
            "f/y.py": {"carol": 9.0, "alice": 8.0},
            "g/z.py": {"bob": 7.0, "carol": 6.0},
        }
    )
    assignments = balance_assignments(dirs, max_load=1, fallback="@fallback")
    # totals: f=17, g=13, e=11
    assert [a.directory for a in assignments] == ["f", "g", "e"]
    assert assignments[0].owners == ["@carol", "@alice"]
    # carol is already at max load, so bob (the next expert) is the only owner
    assert assignments[1].owners == ["@bob"]
    # both experts of "e" are at max load, so the fallback owner takes it
    assert assignments[2].owners == ["@fallback"]
    assert max(review_load(assignments).values()) <= 1


# --- CODEOWNERS rendering --------------------------------------------------


def test_render_codeowners_format_and_fallback_first() -> None:
    assignments = [
        Assignment(pattern="/src/", directory="src", owners=["@alice", "@bob"]),
        Assignment(pattern="/*", directory=".", owners=["@carol"]),
    ]
    content = render_codeowners(assignments, fallback="@alice")
    assert content.endswith("\n")
    lines = content.splitlines()
    assert lines[0].startswith("#")
    rules = [line for line in lines if line and not line.startswith("#")]
    # the '*' fallback comes first: the last matching pattern wins
    assert rules == ["* @alice", "/* @carol", "/src/ @alice @bob"]
    _assert_valid_rules(rules)


def test_generate_codeowners_empty_repo(repo: Path) -> None:
    assert generate_codeowners(repo) is None


def test_generate_codeowners_non_git_dir(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert generate_codeowners(plain) is None


# --- CLI: steward generate -------------------------------------------------


def test_generate_prints_valid_codeowners(repo: Path, capsys) -> None:
    now = _now()
    _build_repo(repo, now)
    assert main(["generate", str(repo)]) == 0
    rules = _codeowners_rules(capsys.readouterr().out)
    _assert_valid_rules(rules)
    assert rules[0] == "* @alice"  # fallback rule, repo-wide top expert
    assert "/* @alice" in rules
    assert "/src/ @alice @bob" in rules
    assert "/tests/ @carol" in rules


def test_generate_write_creates_github_codeowners(repo: Path, capsys) -> None:
    now = _now()
    _build_repo(repo, now)
    assert main(["generate", str(repo), "--write"]) == 0
    out = capsys.readouterr().out
    target = repo / ".github" / "CODEOWNERS"
    assert target.is_file()
    assert "Wrote" in out and str(target) in out
    # the written file matches what a plain run prints
    assert main(["generate", str(repo)]) == 0
    assert target.read_text(encoding="utf-8") == capsys.readouterr().out


def test_generate_is_idempotent(repo: Path, capsys) -> None:
    now = _now()
    _build_repo(repo, now)
    target = repo / ".github" / "CODEOWNERS"
    assert main(["generate", str(repo), "--write"]) == 0
    first = target.read_text(encoding="utf-8")
    capsys.readouterr()
    assert main(["generate", str(repo), "--write"]) == 0
    assert target.read_text(encoding="utf-8") == first
    assert main(["generate", str(repo)]) == 0
    out1 = capsys.readouterr().out
    assert main(["generate", str(repo)]) == 0
    assert capsys.readouterr().out == out1


def test_generate_empty_repo(repo: Path, capsys) -> None:
    assert main(["generate", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "No git history" in out
    assert str(repo) in out
    assert main(["generate", str(repo), "--write"]) == 0
    capsys.readouterr()
    assert not (repo / ".github" / "CODEOWNERS").exists()


def test_generate_max_load_caps_owner_assignments(repo: Path, capsys) -> None:
    now = _now()
    for name in ("d1", "d2", "d3", "d4"):
        write_file(repo, f"{name}/f.py", "x\n")
        commit(repo, "alice", now - DAY, name)
    assert main(["generate", str(repo), "--max-load", "2", "--fallback", "@admins"]) == 0
    rules = _codeowners_rules(capsys.readouterr().out)
    assert rules[0] == "* @admins"
    pattern_rules = rules[1:]
    assert len(pattern_rules) == 4
    alice_rules = [r for r in pattern_rules if "@alice" in r.split()[1:]]
    assert len(alice_rules) == 2  # never more than --max-load
    others = [r for r in pattern_rules if r not in alice_rules]
    assert all(r.split()[1:] == ["@admins"] for r in others)


def test_generate_half_life_changes_primary_owner(repo: Path, capsys) -> None:
    now = _now()
    write_file(repo, "old.py", "x\n" * 100)
    commit(repo, "alice", now - 30 * DAY, "old")
    write_file(repo, "old.py", "x\n" * 100 + "y\n")
    commit(repo, "bob", now - DAY, "recent")

    assert main(["generate", str(repo), "--half-life", "1"]) == 0
    assert "/* @bob @alice" in _codeowners_rules(capsys.readouterr().out)
    assert main(["generate", str(repo)]) == 0
    assert "/* @alice @bob" in _codeowners_rules(capsys.readouterr().out)


def test_generate_fallback_option(repo: Path, capsys) -> None:
    now = _now()
    write_file(repo, "a.py", "x\n")
    commit(repo, "alice", now - DAY, "c")
    assert main(["generate", str(repo), "--fallback", "platform-team"]) == 0
    rules = _codeowners_rules(capsys.readouterr().out)
    assert rules[0] == "* @platform-team"


def test_generate_rejects_non_positive_max_load(repo: Path, capsys) -> None:
    now = _now()
    write_file(repo, "a.py", "x\n")
    commit(repo, "alice", now - DAY, "c")
    assert main(["generate", str(repo), "--max-load", "0"]) == 2
    assert "max-load" in capsys.readouterr().err


def test_parser_generate_defaults() -> None:
    args = build_parser().parse_args(["generate"])
    assert args.command == "generate"
    assert args.path == "."
    assert args.write is False
    assert args.max_load == DEFAULT_MAX_LOAD
    assert args.half_life_days == 365.0
    assert args.fallback is None
