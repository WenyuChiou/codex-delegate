"""Wrapper contract tests.

Bash test:
- Linux / macOS: `bash` from PATH, POSIX paths.
- Windows: explicitly use git-bash at `C:\\Program Files\\Git\\bin\\bash.exe`
  if present. Avoids WSL bash on PATH which (when no distro is installed,
  e.g. on GitHub Actions windows-latest) emits UTF-16 banner output that
  pollutes subprocess pipes. Skipif when git-bash isn't found so plain
  Windows hosts without Git for Windows skip cleanly instead of failing.

PowerShell tests:
- Use pwsh or Windows PowerShell when installed. Native delegate doubles
  use the host shell; Linux pwsh passes do not certify native Windows behavior.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_delegate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODEX_DELEGATE_EFFORT", raising=False)
    monkeypatch.delenv("CODEX_DELEGATE_SERVICE_TIER", raising=False)


def _resolve_bash() -> str | None:
    """Return a path to a bash interpreter we trust for the wrapper test.

    On Windows we explicitly prefer git-bash at the standard
    Git-for-Windows install path, because `shutil.which("bash")` may
    return WSL bash and WSL bash on a host without an installed distro
    prints a UTF-16 banner that contaminates subprocess pipes.
    """
    if sys.platform == "win32":
        for candidate in (
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files\Git\usr\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
        ):
            if Path(candidate).is_file():
                return candidate
        return None
    return shutil.which("bash")


def to_bash_path(path: Path) -> str:
    """Convert a Path to a form bash can use on the current platform.

    Windows + git-bash: `C:\\Users\\foo` -> `/c/Users/foo` (drive letter
    becomes a top-level mount in MSYS2). Linux / macOS: POSIX path
    unchanged.
    """
    resolved = path.resolve()
    if sys.platform == "win32":
        drive = resolved.drive.rstrip(":").lower()
        tail = resolved.as_posix().split(":", 1)[1]
        return f"/{drive}{tail}"
    return resolved.as_posix()


def _brief_path_identity(value: str, platform: str | None = None):
    """Compare the same full path across Git Bash and native Windows forms."""
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        # MSYS may retain /c/... or convert a native-process argument to
        # C:/.... Both identify the same Windows file, not a different brief.
        if len(value) >= 3 and value[0] == "/" and value[1].isalpha() and value[2] == "/":
            value = value[1] + ":" + value[2:]
        return PureWindowsPath(value)
    return Path(value).resolve()


_BASH = _resolve_bash()


def _resolve_powershell(platform=None, which=None):
    """Retain the original Windows PowerShell gate, add Core elsewhere."""
    platform = sys.platform if platform is None else platform
    which = shutil.which if which is None else which
    names = ("powershell", "pwsh") if platform == "win32" else ("pwsh", "powershell")
    return next((path for name in names if (path := which(name))), None)


_POWERSHELL = _resolve_powershell()


def _fake_ps_delegate(tmp_path: Path, *, output="delegate ok", edit=False,
                      read_stdin=False, show_args=False, returncode=0) -> Path:
    """Native command double; the real PowerShell wrapper still executes."""
    if sys.platform == "win32":
        fake = tmp_path / "codex.cmd"
        body = "@echo off\r\n"
        if edit:
            body += 'echo delegated content>"%~5\\delegated_file.txt"\r\n'
        if read_stdin:
            body += "python -c \"import sys; print('stdin:[' + sys.stdin.read().strip() + ']')\"\r\n"
        else:
            body += "echo " + ("%*" if show_args else output) + "\r\n"
        body += f"exit /b {returncode}\r\n"
    else:
        import shlex
        fake = tmp_path / "codex.sh"
        body = "#!/usr/bin/env bash\n"
        if edit:
            body += 'printf "delegated content\\n" > "$5/delegated_file.txt"\n'
        if read_stdin:
            body += "python -c \"import sys; print('stdin:[' + sys.stdin.read().strip() + ']')\"\n"
        elif show_args:
            body += 'printf "%s\\n" "$*"\n'
        else:
            body += "printf '%s\\n' " + shlex.quote(output) + "\n"
        body += f"exit {returncode}\n"
    fake.write_text(body, encoding="utf-8")
    if sys.platform != "win32":
        fake.chmod(0o755)
    return fake

@pytest.mark.skipif(_BASH is None, reason="bash (git-bash on Windows, system bash elsewhere) not available")
def test_run_codex_sh_writes_result_contract(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho 'delegate ok'\n", encoding="utf-8", newline="\n")
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    log_file = repo / ".ai" / "codex_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = to_bash_path(fake_codex)

    proc = subprocess.run(
        [
            _BASH,
            "-lc",
            (
                f"chmod +x '{to_bash_path(fake_codex)}' && "
                f"CODEX_PATH='{to_bash_path(fake_codex)}' "
                f"'{to_bash_path(Path(_BASH))}' '{to_bash_path(ROOT / 'scripts' / 'run_codex.sh')}' "
                f"--prompt 'do work' "
                f"--repo '{to_bash_path(repo)}' "
                f"--log-file '{to_bash_path(log_file)}'"
            ),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    result = json.loads(log_file.with_suffix(log_file.suffix + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"
    assert result["delegate"] == "codex"
    assert result["model"] == "codex/default"
    assert result["log_file"].endswith("/repo/.ai/codex_log.txt")
    assert (repo / ".ai" / "codex_log.txt.done").exists()


@pytest.mark.skipif(_BASH is None, reason="bash (git-bash on Windows, system bash elsewhere) not available")
@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
def test_run_codex_sh_reports_files_changed(tmp_path: Path) -> None:
    """files_changed is auto-derived from a git porcelain snapshot diff."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)

    # Fake codex writes a file into the repo. Arg 5 is the `-C <repo>` value
    # (codex args: exec --sandbox workspace-write -C <repo> [-m <model>] <prompt>).
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        'echo "delegated content" > "$5/delegated_file.txt"\n'
        "echo 'delegate ok'\n",
        encoding="utf-8",
        newline="\n",
    )
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    log_file = repo / ".ai" / "codex_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = to_bash_path(fake_codex)

    proc = subprocess.run(
        [
            _BASH,
            "-lc",
            (
                f"chmod +x '{to_bash_path(fake_codex)}' && "
                f"CODEX_PATH='{to_bash_path(fake_codex)}' "
                f"'{to_bash_path(Path(_BASH))}' '{to_bash_path(ROOT / 'scripts' / 'run_codex.sh')}' "
                f"--prompt 'do work' "
                f"--repo '{to_bash_path(repo)}' "
                f"--log-file '{to_bash_path(log_file)}'"
            ),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    result = json.loads(log_file.with_suffix(log_file.suffix + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"
    assert result["files_changed"] == ["delegated_file.txt"]


@pytest.mark.skipif(_BASH is None, reason="bash (git-bash on Windows, system bash elsewhere) not available")
def test_run_codex_sh_files_changed_empty_when_not_git(tmp_path: Path) -> None:
    """files_changed degrades to [] when the repo is not a git work tree."""
    repo = tmp_path / "repo"
    repo.mkdir()  # deliberately NOT a git repo

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        'echo "delegated content" > "$5/delegated_file.txt"\n'
        "echo 'delegate ok'\n",
        encoding="utf-8",
        newline="\n",
    )
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    log_file = repo / ".ai" / "codex_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = to_bash_path(fake_codex)

    proc = subprocess.run(
        [
            _BASH,
            "-lc",
            (
                f"chmod +x '{to_bash_path(fake_codex)}' && "
                f"CODEX_PATH='{to_bash_path(fake_codex)}' "
                f"'{to_bash_path(Path(_BASH))}' '{to_bash_path(ROOT / 'scripts' / 'run_codex.sh')}' "
                f"--prompt 'do work' "
                f"--repo '{to_bash_path(repo)}' "
                f"--log-file '{to_bash_path(log_file)}'"
            ),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    result = json.loads(log_file.with_suffix(log_file.suffix + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"
    assert result["files_changed"] == []


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
def test_run_codex_ps1_reports_files_changed(tmp_path: Path) -> None:
    """PowerShell wrapper: files_changed is auto-derived from git porcelain."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)

    # Fake codex writes a file into the repo. %~5 is the `-C <repo>` value.
    fake_codex = _fake_ps_delegate(tmp_path, edit=True)

    log_file = repo / ".ai" / "codex_ps_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)

    proc = subprocess.run(
        [
            _POWERSHELL,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt",
            "do work",
            "-Repo",
            str(repo),
            "-LogFile",
            str(log_file),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    result = json.loads(log_file.with_suffix(log_file.suffix + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"
    assert result["files_changed"] == ["delegated_file.txt"]


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_files_changed_empty_when_not_git(tmp_path: Path) -> None:
    """PS wrapper: files_changed degrades to [] when the repo is not a git work tree."""
    repo = tmp_path / "repo"
    repo.mkdir()  # deliberately NOT a git repo

    fake_codex = _fake_ps_delegate(tmp_path, edit=True)

    log_file = repo / ".ai" / "codex_ps_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)

    proc = subprocess.run(
        [
            _POWERSHELL,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt",
            "do work",
            "-Repo",
            str(repo),
            "-LogFile",
            str(log_file),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    result = json.loads(log_file.with_suffix(log_file.suffix + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"
    assert result["files_changed"] == []


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_writes_result_contract(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = _fake_ps_delegate(tmp_path)

    log_file = repo / ".ai" / "codex_ps_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)

    proc = subprocess.run(
        [
            _POWERSHELL,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt",
            "do work",
            "-Repo",
            str(repo),
            "-LogFile",
            str(log_file),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    result = json.loads(log_file.with_suffix(log_file.suffix + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"
    assert result["delegate"] == "codex"
    assert result["model"] == "codex/default"


# --- Brief discipline guard tests (added 2026-05-15) ---
#
# These pin down the behavior introduced to fix the auditability gap that the
# research-hub v0.89.1 post-release audit found: inline --prompt dispatches
# with no brief on disk left orphan results that couldn't be traced back.

def _run_sh(repo: Path, fake_codex: Path, extra_args: list[str], env_extra: dict[str, str] | None = None, *, cwd: Path | None = None, wrapper: Path | None = None):
    wrapper = wrapper or ROOT / "scripts" / "run_codex.sh"
    env = os.environ.copy()
    env["CODEX_PATH"] = to_bash_path(fake_codex)
    if env_extra:
        env.update(env_extra)
    cmd_args = " ".join(f"'{a}'" for a in extra_args)
    return subprocess.run(
        [
            _BASH,
            "-lc",
            (
                f"chmod +x '{to_bash_path(fake_codex)}' && "
                f"CODEX_PATH='{to_bash_path(fake_codex)}' "
                # Inline so the login shell's profile cannot override them.
                + "".join(f"{key}='{value}' " for key, value in (env_extra or {}).items())
                + f"\"$BASH\" '{to_bash_path(wrapper)}' "
                f"--repo '{to_bash_path(repo)}' {cmd_args}"
            ),
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_brief_file_canonical_log_path(tmp_path: Path) -> None:
    """--brief-file should auto-derive log path next to brief (no --log-file needed)."""
    repo = tmp_path / "repo"
    (repo / ".ai").mkdir(parents=True)
    brief = repo / ".ai" / "codex_task_v090_audit.md"
    brief.write_text("# Brief\nDo X.\n", encoding="utf-8")

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho 'delegate ok'\n", encoding="utf-8", newline="\n")
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    proc = _run_sh(repo, fake_codex, ["--brief-file", to_bash_path(brief)])

    assert proc.returncode == 0, proc.stderr
    canonical_log = repo / ".ai" / "codex_task_v090_audit.txt"
    canonical_result = repo / ".ai" / "codex_task_v090_audit.txt.result.json"
    assert canonical_log.exists(), f"canonical log missing: {canonical_log}"
    assert canonical_result.exists(), f"canonical result.json missing: {canonical_result}"
    result = json.loads(canonical_result.read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_inline_long_prompt_without_brief_is_refused(tmp_path: Path) -> None:
    """Inline --prompt > 500 chars with no brief reference must exit 2."""
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho should-not-run\n", encoding="utf-8", newline="\n")
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    long_prompt = "x" * 600  # no codex_task_*.md reference anywhere
    proc = _run_sh(repo, fake_codex, ["--prompt", long_prompt])

    assert proc.returncode == 2, f"expected exit 2, got {proc.returncode}; stderr={proc.stderr}"
    assert "brief must be on disk" in proc.stderr
    assert "CODEX_DELEGATE_ALLOW_INLINE" in proc.stderr


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_escape_hatch_bypasses_guard(tmp_path: Path) -> None:
    """CODEX_DELEGATE_ALLOW_INLINE=1 must let long inline prompts through."""
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho 'delegate ok'\n", encoding="utf-8", newline="\n")
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    long_prompt = "x" * 600
    log_file = repo / ".ai" / "codex_log.txt"
    proc = _run_sh(
        repo,
        fake_codex,
        ["--prompt", long_prompt, "--log-file", to_bash_path(log_file)],
        env_extra={"CODEX_DELEGATE_ALLOW_INLINE": "1"},
    )

    assert proc.returncode == 0, proc.stderr
    assert (repo / ".ai" / "codex_log.txt.result.json").exists()


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_prompt_with_existing_brief_reference_is_allowed(tmp_path: Path) -> None:
    """Long inline prompt that references an EXISTING brief on disk must pass."""
    repo = tmp_path / "repo"
    (repo / ".ai").mkdir(parents=True)
    brief = repo / ".ai" / "codex_task_legacy.md"
    brief.write_text("# Brief\nDo X.\n", encoding="utf-8")

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho 'delegate ok'\n", encoding="utf-8", newline="\n")
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    # 600-char prompt that contains a `Read .ai/codex_task_legacy.md` reference
    long_prompt = (
        "Read .ai/codex_task_legacy.md and execute. " + ("filler text " * 50)
    )
    assert len(long_prompt) > 500
    log_file = repo / ".ai" / "codex_log.txt"
    proc = _run_sh(repo, fake_codex, ["--prompt", long_prompt, "--log-file", to_bash_path(log_file)])

    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_prompt_referencing_missing_brief_is_refused(tmp_path: Path) -> None:
    """Long inline prompt referencing a brief that does NOT exist must exit 2."""
    repo = tmp_path / "repo"
    (repo / ".ai").mkdir(parents=True)

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho should-not-run\n", encoding="utf-8", newline="\n")
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    long_prompt = (
        "Read .ai/codex_task_missing.md and execute. " + ("filler text " * 50)
    )
    proc = _run_sh(repo, fake_codex, ["--prompt", long_prompt])

    assert proc.returncode == 2, proc.stderr
    assert "does not exist on disk" in proc.stderr


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_brief_file_canonical_path(tmp_path: Path) -> None:
    """PowerShell parity: -BriefFile auto-derives log path next to brief."""
    repo = tmp_path / "repo"
    (repo / ".ai").mkdir(parents=True)
    brief = repo / ".ai" / "codex_task_v090_ps_audit.md"
    brief.write_text("# Brief\nDo X.\n", encoding="utf-8")

    fake_codex = _fake_ps_delegate(tmp_path)

    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)

    proc = subprocess.run(
        [
            _POWERSHELL,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-BriefFile",
            str(brief),
            "-Repo",
            str(repo),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    canonical_result = repo / ".ai" / "codex_task_v090_ps_audit.txt.result.json"
    assert canonical_result.exists(), f"canonical result.json missing: {canonical_result}"
    result = json.loads(canonical_result.read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"


# --- stdin closure tests (added 2026-07-09) ---
#
# SKILL.md and references/wrapper.md promise the wrappers close codex's stdin
# (upstream issue #20919: codex exec blocks forever reading an inherited open
# stdin; 25-minute zero-byte hang on 2026-05-14). Each test feeds data on the
# WRAPPER's stdin while a fake codex echoes back whatever it reads from its
# own stdin. If the wrapper leaks its stdin to codex, the marker string shows
# up in the log and the test fails.


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_closes_codex_stdin(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        "DATA=$(cat)\n"
        'printf "stdin:[%s]\\n" "$DATA"\n',
        encoding="utf-8",
        newline="\n",
    )
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    log_file = repo / ".ai" / "codex_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = to_bash_path(fake_codex)

    proc = subprocess.run(
        [
            _BASH,
            "-lc",
            (
                f"chmod +x '{to_bash_path(fake_codex)}' && "
                f"CODEX_PATH='{to_bash_path(fake_codex)}' "
                f"'{to_bash_path(Path(_BASH))}' '{to_bash_path(ROOT / 'scripts' / 'run_codex.sh')}' "
                f"--prompt 'do work' "
                f"--repo '{to_bash_path(repo)}' "
                f"--log-file '{to_bash_path(log_file)}'"
            ),
        ],
        input="LEAKED_PARENT_STDIN\n",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    log = log_file.read_text(encoding="utf-8")
    assert "stdin:[]" in log, f"codex read a non-empty stdin: {log!r}"
    assert "LEAKED_PARENT_STDIN" not in log


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.skipif(shutil.which("python") is None, reason="python not on PATH (fake codex needs it)")
def test_run_codex_ps1_closes_codex_stdin(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = _fake_ps_delegate(tmp_path, read_stdin=True)

    log_file = repo / ".ai" / "codex_ps_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)

    proc = subprocess.run(
        [
            _POWERSHELL,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt",
            "do work",
            "-Repo",
            str(repo),
            "-LogFile",
            str(log_file),
        ],
        input="LEAKED_PARENT_STDIN\r\n",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    log = log_file.read_text(encoding="utf-8-sig")
    assert "stdin:[]" in log, f"codex read a non-empty stdin: {log!r}"
    assert "LEAKED_PARENT_STDIN" not in log


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_inline_guard_fires(tmp_path: Path) -> None:
    """PowerShell parity: inline -Prompt > 500 chars with no brief is refused."""
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = _fake_ps_delegate(tmp_path, output="should-not-run")

    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)
    # ensure escape hatch is NOT set
    env.pop("CODEX_DELEGATE_ALLOW_INLINE", None)

    long_prompt = "x" * 600
    proc = subprocess.run(
        [
            _POWERSHELL,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt",
            long_prompt,
            "-Repo",
            str(repo),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert proc.returncode == 2, f"expected exit 2, got {proc.returncode}; stderr={proc.stderr}"
    assert "brief must be on disk" in proc.stderr


@pytest.mark.skipif(_BASH is None, reason="bash (git-bash on Windows, system bash elsewhere) not available")
def test_run_codex_sh_new_usage_limit_message_maps_to_fallback(tmp_path: Path) -> None:
    """codex-cli 0.144.x quota message maps to status=fallback, not error.

    Observed live 2026-07-21 (codex-cli 0.144.1): the CLI now says
    "ERROR: You've hit your usage limit. Upgrade to Pro (...) ... or try
    again at Jul 25th, 2026 12:03 AM." and exits 1. None of the older
    quota patterns (quota exceeded / rate limit / 429 / ...) match it, so
    the wrapper misreported a plain hard error and skipped the
    .fallback_claude sentinel the supervising agent keys on.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = tmp_path / "fake_codex_quota.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        "echo \"ERROR: You've hit your usage limit. Upgrade to Pro"
        " (https://chatgpt.com/explore/pro), visit"
        " https://chatgpt.com/codex/settings/usage to purchase more credits"
        " or try again at Jul 25th, 2026 12:03 AM.\" >&2\n"
        "exit 1\n",
        encoding="utf-8",
        newline="\n",
    )
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    log_file = repo / ".ai" / "codex_log.txt"
    proc = subprocess.run(
        [
            _BASH,
            "-lc",
            (
                f"chmod +x '{to_bash_path(fake_codex)}' && "
                f"CODEX_PATH='{to_bash_path(fake_codex)}' "
                f"'{to_bash_path(Path(_BASH))}' '{to_bash_path(ROOT / 'scripts' / 'run_codex.sh')}' "
                f"--prompt 'do work' "
                f"--repo '{to_bash_path(repo)}' "
                f"--log-file '{to_bash_path(log_file)}'"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    result_path = log_file.with_suffix(log_file.suffix + ".result.json")
    assert result_path.exists(), f"no result.json written; stderr={proc.stderr}"
    result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    assert result["status"] == "fallback", (
        f"new usage-limit message must map to fallback, got {result['status']!r}"
    )
    assert (repo / ".ai" / "codex_log.txt.fallback_claude").exists(), (
        "fallback sentinel missing - supervising agent cannot detect quota"
    )


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_new_usage_limit_message_maps_to_fallback(tmp_path: Path) -> None:
    """PowerShell parity for the codex-cli 0.144.x usage-limit wording."""
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = _fake_ps_delegate(tmp_path, output="ERROR: You've hit your usage limit. Upgrade to Pro or visit settings to purchase more credits or try again at Jul 25th.", returncode=1)

    log_file = repo / ".ai" / "codex_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)

    proc = subprocess.run(
        [
            _POWERSHELL,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt",
            "do work",
            "-Repo",
            str(repo),
            "-LogFile",
            str(log_file),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    result_path = log_file.with_suffix(log_file.suffix + ".result.json")
    assert result_path.exists(), f"no result.json written; stderr={proc.stderr}"
    result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    assert result["status"] == "fallback", (
        f"new usage-limit message must map to fallback, got {result['status']!r}"
    )
    assert (repo / ".ai" / "codex_log.txt.fallback_claude").exists()


@pytest.mark.skipif(_BASH is None, reason="bash (git-bash on Windows, system bash elsewhere) not available")
def test_run_codex_sh_exit0_with_quota_phrase_stays_success(tmp_path: Path) -> None:
    """A SUCCESSFUL run whose output merely contains a quota-like phrase
    must stay status=success — the quota classifier only runs on failure.

    False-positive direction: without exit-code gating, a legitimate task
    (e.g. building an in-app-purchase feature) that echoes "purchase more
    credits" in its transcript would be silently reclassified as fallback
    and its good diff discarded.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = tmp_path / "fake_codex_ok.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        "echo 'implemented the store page: users can purchase more credits'\n"
        "exit 0\n",
        encoding="utf-8",
        newline="\n",
    )
    if sys.platform != "win32":
        os.chmod(fake_codex, 0o755)

    log_file = repo / ".ai" / "codex_log.txt"
    proc = subprocess.run(
        [
            _BASH,
            "-lc",
            (
                f"chmod +x '{to_bash_path(fake_codex)}' && "
                f"CODEX_PATH='{to_bash_path(fake_codex)}' "
                f"'{to_bash_path(Path(_BASH))}' '{to_bash_path(ROOT / 'scripts' / 'run_codex.sh')}' "
                f"--prompt 'do work' "
                f"--repo '{to_bash_path(repo)}' "
                f"--log-file '{to_bash_path(log_file)}'"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    result_path = log_file.with_suffix(log_file.suffix + ".result.json")
    assert result_path.exists(), f"no result.json written; stderr={proc.stderr}"
    result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    assert result["status"] == "success", (
        f"exit-0 run with incidental quota phrase must stay success, got {result['status']!r}"
    )
    assert not (repo / ".ai" / "codex_log.txt.fallback_claude").exists()


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_exit0_with_quota_phrase_stays_success(tmp_path: Path) -> None:
    """PowerShell parity: exit-0 output with an incidental quota phrase
    stays status=success (Test-QuotaError is gated on failure)."""
    repo = tmp_path / "repo"
    repo.mkdir()

    fake_codex = _fake_ps_delegate(tmp_path, output="implemented the store page: users can purchase more credits")

    log_file = repo / ".ai" / "codex_log.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)

    proc = subprocess.run(
        [
            _POWERSHELL,
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt",
            "do work",
            "-Repo",
            str(repo),
            "-LogFile",
            str(log_file),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    result_path = log_file.with_suffix(log_file.suffix + ".result.json")
    assert result_path.exists(), f"no result.json written; stderr={proc.stderr}"
    result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    assert result["status"] == "success", (
        f"exit-0 run with incidental quota phrase must stay success, got {result['status']!r}"
    )
    assert not (repo / ".ai" / "codex_log.txt.fallback_claude").exists()


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.parametrize("brief_location", ["caller", "repo"])
def test_relative_brief_resolves_before_codex_changes_cwd(tmp_path: Path, brief_location: str) -> None:
    """The accepted brief and derived log must refer to the same physical file."""
    repo = tmp_path / "repo with spaces"
    caller = tmp_path / "caller"
    repo.mkdir()
    caller.mkdir()
    owner = caller if brief_location == "caller" else repo
    (owner / ".ai").mkdir()
    brief = owner / ".ai" / "codex_task_contract.md"
    brief.write_text("# Synthetic brief\nApply the stated mechanical edit.\n", encoding="utf-8")

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        'cd "$5" || exit 90\n'
        'prompt="${!#}"\n'
        'brief="${prompt#Read }"\n'
        'brief="${brief% and execute all instructions inside.}"\n'
        '[[ -f "$brief" ]] || { echo "brief inaccessible from Codex cwd" >&2; exit 91; }\n'
        'printf "brief:[%s]\\n" "$brief"\n',
        encoding="utf-8", newline="\n",
    )
    proc = _run_sh(repo, fake_codex, ["--brief-file", ".ai/codex_task_contract.md"], cwd=caller)
    assert proc.returncode == 0, proc.stderr
    log = brief.with_suffix(".txt")
    assert log.is_file(), "results must stay beside the accepted brief"
    line = next(line for line in log.read_text(encoding="utf-8").splitlines()
                if line.startswith("brief:[") and line.endswith("]"))
    reported = line[len("brief:["):-1]
    assert _brief_path_identity(reported) == _brief_path_identity(str(brief.resolve()))
    result = json.loads(Path(str(log) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_portable_skill_bash_wrapper_runs_without_repository_root(tmp_path: Path) -> None:
    """Copy just the skill directory, as portable skill hosts do."""
    installed = tmp_path / "isolated_skill"
    shutil.copytree(ROOT / "skills" / "codex-delegate", installed)
    repo = tmp_path / "repo"
    (repo / ".ai").mkdir(parents=True)
    brief = repo / ".ai" / "codex_task_packaged.md"
    brief.write_text("# Synthetic brief\nApply the stated mechanical edit.\n", encoding="utf-8")
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n", encoding="utf-8", newline="\n")
    proc = _run_sh(repo, fake_codex, ["--brief-file", to_bash_path(brief), "--model", "synthetic-model"],
                   wrapper=installed / "scripts" / "run_codex.sh")
    assert proc.returncode == 0, proc.stderr
    result = json.loads(brief.with_suffix(".txt.result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"
    assert result["model"] == "codex/synthetic-model"
    log = brief.with_suffix(".txt").read_text(encoding="utf-8")
    assert "workspace-write" in log and to_bash_path(repo) in log


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("brief_location", ["caller", "repo"])
def test_relative_brief_ps1_resolves_before_codex_changes_cwd(tmp_path: Path, brief_location: str) -> None:
    """Windows parity for caller-first lookup and absolute prompt/log paths."""
    repo = tmp_path / "repo with spaces"
    caller = tmp_path / "caller"
    repo.mkdir()
    caller.mkdir()
    owner = caller if brief_location == "caller" else repo
    (owner / ".ai").mkdir()
    brief = owner / ".ai/codex_task_contract.md"
    brief.write_text("# Synthetic brief\nApply the stated mechanical edit.\n", encoding="utf-8")
    fake_codex = _fake_ps_delegate(tmp_path, show_args=True)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)
    env.pop("CODEX_DELEGATE_ALLOW_INLINE", None)
    proc = subprocess.run(
        [_POWERSHELL, "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts/run_codex.ps1"),
         "-BriefFile", str(Path(".ai/codex_task_contract.md")), "-Repo", str(repo)],
        cwd=caller, capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    log = brief.with_suffix(".txt")
    assert log.is_file(), "results must stay beside the accepted brief"
    assert str(brief) in log.read_text(encoding="utf-8-sig")
    result = json.loads(Path(str(log) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["status"] == "success"


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("wrapper_path", ["scripts/run_codex.ps1", "skills/codex-delegate/scripts/run_codex.ps1"])
@pytest.mark.parametrize("status, delegate_code, output", [
    ("success", 0, "delegate ok"),
    ("error", 7, "synthetic delegate failure"),
    ("fallback", 1, "ERROR: You've hit your usage limit"),
])
def test_default_powershell_log_and_result_stay_inside_repo(tmp_path: Path, status, delegate_code, output, wrapper_path):
    repo = tmp_path / "repo with spaces"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path, output=output, returncode=delegate_code)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    proc = subprocess.run([_POWERSHELL, "-NoLogo", "-NoProfile", "-File",
                           str(ROOT / wrapper_path), "-Prompt", "do work",
                           "-Repo", str(repo)], capture_output=True, text=True, env=env)
    log = repo / ".ai/codex_output.txt"
    result_path = Path(str(log) + ".result.json")
    assert result_path.is_file(), (proc.returncode, proc.stderr, list(tmp_path.iterdir()))
    result = json.loads(result_path.read_text(encoding="utf-8-sig"))
    assert result["status"] == status
    assert result["log_file"] == str(log)
    if status != "error":
        assert log.is_file()
    assert not list(tmp_path.glob("repo with spaces*result.json"))
    sentinel = ".fallback_claude" if status == "fallback" else ".done" if status == "success" else ".error"
    assert Path(str(log) + sentinel).is_file()


# Without --model / -Model the wrapper must pass no -m, so codex uses its own
# configured default (a hardcoded default broke once the account lost access).
@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.parametrize("wrapper_path", ["scripts/run_codex.sh", "skills/codex-delegate/scripts/run_codex.sh"])
@pytest.mark.parametrize("model, expected_label", [(None, "codex/default"), ("synthetic-model", "codex/synthetic-model")])
def test_run_codex_sh_passes_model_only_when_given(tmp_path: Path, wrapper_path, model, expected_label) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    log_file = repo / ".ai" / "codex_log.txt"
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n", encoding="utf-8", newline="\n")
    extra = ["--prompt", "do work", "--log-file", to_bash_path(log_file)]
    if model:
        extra += ["--model", model]
    proc = _run_sh(repo, fake_codex, extra, wrapper=ROOT / wrapper_path)
    assert proc.returncode == 0, proc.stderr
    args = log_file.read_text(encoding="utf-8").splitlines()
    assert args[0] == f"[MODEL_USED: {expected_label}]"
    assert "exec" in args
    if model:
        assert args[args.index("-m") + 1] == model
    else:
        assert "-m" not in args
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["model"] == expected_label
    assert Path(str(log_file) + ".done").read_text(encoding="utf-8").startswith(f"DONE|{expected_label}|")


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("wrapper_path", ["scripts/run_codex.ps1", "skills/codex-delegate/scripts/run_codex.ps1"])
@pytest.mark.parametrize("model, expected_label", [(None, "codex/default"), ("synthetic-model", "codex/synthetic-model")])
def test_run_codex_ps1_passes_model_only_when_given(tmp_path: Path, wrapper_path, model, expected_label) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path, show_args=True)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    cmd = [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(ROOT / wrapper_path),
           "-Prompt", "do work", "-Repo", str(repo)]
    if model:
        cmd += ["-Model", model]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == 0, proc.stderr
    log = repo / ".ai/codex_output.txt"
    lines = log.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == f"[MODEL_USED: {expected_label}]"
    tokens = " ".join(lines[1:]).split()
    assert "exec" in tokens
    if model:
        assert tokens[tokens.index("-m") + 1] == model
    else:
        assert "-m" not in tokens
    result = json.loads(Path(str(log) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["model"] == expected_label


# --effort / -Effort beats CODEX_DELEGATE_EFFORT; neither (or "default") passes
# no -c, so Codex keeps its configured model_reasoning_effort. Empty env means
# "not set" and also shields the case from an ambient value.
_EFFORT_CASES = [
    # (flag, env, expected effort passed to codex or None)
    (None, "", None),
    ("high", "", "high"),
    ("XHigh", "", "xhigh"),
    (None, "medium", "medium"),
    ("low", "high", "low"),
    ("default", "high", None),
    # Levels beyond xhigh vary by model; the wrapper forwards them unchecked.
    ("max", "", "max"),
]


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.parametrize("wrapper_path", ["scripts/run_codex.sh", "skills/codex-delegate/scripts/run_codex.sh"])
@pytest.mark.parametrize("flag, env_value, expected", _EFFORT_CASES)
def test_run_codex_sh_passes_effort_only_when_given(tmp_path: Path, wrapper_path, flag, env_value, expected) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    log_file = repo / ".ai" / "codex_log.txt"
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n", encoding="utf-8", newline="\n")
    extra = ["--prompt", "do work", "--log-file", to_bash_path(log_file)]
    if flag:
        extra += ["--effort", flag]
    proc = _run_sh(repo, fake_codex, extra, {"CODEX_DELEGATE_EFFORT": env_value}, wrapper=ROOT / wrapper_path)
    assert proc.returncode == 0, proc.stderr
    args = log_file.read_text(encoding="utf-8").splitlines()
    assert args[0] == "[MODEL_USED: codex/default]"
    if expected:
        assert args[args.index("-c") + 1] == f"model_reasoning_effort={expected}"
    else:
        assert "-c" not in args
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["reasoning_effort"] == (expected or "default")


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.parametrize("flag, env_value", [("x-high", ""), (None, "turbo2")])
def test_run_codex_sh_rejects_unknown_effort(tmp_path: Path, flag, env_value) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "codex_ran"
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text(f"#!/usr/bin/env bash\ntouch '{to_bash_path(marker)}'\n", encoding="utf-8", newline="\n")
    extra = ["--prompt", "do work"]
    if flag:
        extra += ["--effort", flag]
    proc = _run_sh(repo, fake_codex, extra, {"CODEX_DELEGATE_EFFORT": env_value})
    assert proc.returncode == 2
    assert "must be one word" in proc.stderr
    assert not marker.exists()


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("wrapper_path", ["scripts/run_codex.ps1", "skills/codex-delegate/scripts/run_codex.ps1"])
@pytest.mark.parametrize("flag, env_value, expected", _EFFORT_CASES)
def test_run_codex_ps1_passes_effort_only_when_given(tmp_path: Path, wrapper_path, flag, env_value, expected) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path, show_args=True)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    env.pop("CODEX_DELEGATE_EFFORT", None)
    if env_value:
        env["CODEX_DELEGATE_EFFORT"] = env_value
    cmd = [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(ROOT / wrapper_path),
           "-Prompt", "do work", "-Repo", str(repo)]
    if flag:
        cmd += ["-Effort", flag]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == 0, proc.stderr
    log = repo / ".ai/codex_output.txt"
    lines = log.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "[MODEL_USED: codex/default]"
    tokens = " ".join(lines[1:]).split()
    if expected:
        assert tokens[tokens.index("-c") + 1] == f"model_reasoning_effort={expected}"
    else:
        assert "-c" not in tokens
    result = json.loads(Path(str(log) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["reasoning_effort"] == (expected or "default")


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("flag, env_value", [("x-high", ""), (None, "turbo2")])
def test_run_codex_ps1_rejects_unknown_effort(tmp_path: Path, flag, env_value) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path, show_args=True)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    env.pop("CODEX_DELEGATE_EFFORT", None)
    if env_value:
        env["CODEX_DELEGATE_EFFORT"] = env_value
    cmd = [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(ROOT / "scripts" / "run_codex.ps1"),
           "-Prompt", "do work", "-Repo", str(repo)]
    if flag:
        cmd += ["-Effort", flag]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == 2
    assert "must be one word" in proc.stderr
    assert not (repo / ".ai").exists()


def _c_values(tokens: list[str]) -> list[str]:
    return [tokens[i + 1] for i, tok in enumerate(tokens[:-1]) if tok == "-c"]


_SERVICE_TIER_CASES = [
    # (flag, env, expected tier passed to codex or None)
    (None, "", None),
    ("fast", "", "fast"),
    ("Fast", "", "fast"),
    (None, "fast", "fast"),
    ("flex", "fast", "flex"),
    ("default", "fast", None),
]


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.parametrize("wrapper_path", ["scripts/run_codex.sh", "skills/codex-delegate/scripts/run_codex.sh"])
@pytest.mark.parametrize("flag, env_value, expected", _SERVICE_TIER_CASES)
def test_run_codex_sh_passes_service_tier_only_when_given(tmp_path: Path, wrapper_path, flag, env_value, expected) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    log_file = repo / ".ai" / "codex_log.txt"
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n", encoding="utf-8", newline="\n")
    extra = ["--prompt", "do work", "--log-file", to_bash_path(log_file)]
    if flag:
        extra += ["--service-tier", flag]
    proc = _run_sh(repo, fake_codex, extra, {"CODEX_DELEGATE_SERVICE_TIER": env_value}, wrapper=ROOT / wrapper_path)
    assert proc.returncode == 0, proc.stderr
    args = log_file.read_text(encoding="utf-8").splitlines()
    assert args[0] == "[MODEL_USED: codex/default]"
    c_vals = _c_values(args)
    if expected:
        assert f'service_tier="{expected}"' in c_vals
    else:
        assert not any(v.startswith("service_tier=") for v in c_vals)
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["service_tier"] == (expected or "default")


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.parametrize("flag, env_value", [("fa-st", ""), (None, "turbo2")])
def test_run_codex_sh_rejects_unknown_service_tier(tmp_path: Path, flag, env_value) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "codex_ran"
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text(f"#!/usr/bin/env bash\ntouch '{to_bash_path(marker)}'\n", encoding="utf-8", newline="\n")
    extra = ["--prompt", "do work"]
    if flag:
        extra += ["--service-tier", flag]
    proc = _run_sh(repo, fake_codex, extra, {"CODEX_DELEGATE_SERVICE_TIER": env_value})
    assert proc.returncode == 2
    assert "must be one word" in proc.stderr
    assert not marker.exists()


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("wrapper_path", ["scripts/run_codex.ps1", "skills/codex-delegate/scripts/run_codex.ps1"])
@pytest.mark.parametrize("flag, env_value, expected", _SERVICE_TIER_CASES)
def test_run_codex_ps1_passes_service_tier_only_when_given(tmp_path: Path, wrapper_path, flag, env_value, expected) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path, show_args=True)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    env.pop("CODEX_DELEGATE_SERVICE_TIER", None)
    if env_value:
        env["CODEX_DELEGATE_SERVICE_TIER"] = env_value
    cmd = [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(ROOT / wrapper_path),
           "-Prompt", "do work", "-Repo", str(repo)]
    if flag:
        cmd += ["-ServiceTier", flag]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == 0, proc.stderr
    log = repo / ".ai/codex_output.txt"
    lines = log.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "[MODEL_USED: codex/default]"
    tokens = " ".join(lines[1:]).split()
    c_vals = _c_values(tokens)
    if expected:
        # Windows PowerShell 5.1 strips embedded double quotes when launching a native command, while PowerShell 7 keeps them.
        assert any(v.replace('"', '') == f"service_tier={expected}" for v in c_vals)
    else:
        assert not any(v.replace('"', '').startswith("service_tier=") for v in c_vals)
    result = json.loads(Path(str(log) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["service_tier"] == (expected or "default")


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("flag, env_value", [("fa-st", ""), (None, "turbo2")])
def test_run_codex_ps1_rejects_unknown_service_tier(tmp_path: Path, flag, env_value) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path, show_args=True)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    env.pop("CODEX_DELEGATE_SERVICE_TIER", None)
    if env_value:
        env["CODEX_DELEGATE_SERVICE_TIER"] = env_value
    cmd = [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(ROOT / "scripts" / "run_codex.ps1"),
           "-Prompt", "do work", "-Repo", str(repo)]
    if flag:
        cmd += ["-ServiceTier", flag]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == 2
    assert "must be one word" in proc.stderr
    assert not (repo / ".ai").exists()


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_combines_effort_and_service_tier(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    log_file = repo / ".ai" / "codex_log.txt"
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n", encoding="utf-8", newline="\n")
    extra = ["--prompt", "do work", "--log-file", to_bash_path(log_file), "--effort", "ultra", "--service-tier", "fast"]
    proc = _run_sh(repo, fake_codex, extra)
    assert proc.returncode == 0, proc.stderr
    args = log_file.read_text(encoding="utf-8").splitlines()
    c_vals = _c_values(args)
    assert "model_reasoning_effort=ultra" in c_vals
    assert 'service_tier="fast"' in c_vals
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["reasoning_effort"] == "ultra"
    assert result["service_tier"] == "fast"


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_combines_effort_and_service_tier(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path, show_args=True)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    cmd = [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(ROOT / "scripts" / "run_codex.ps1"),
           "-Prompt", "do work", "-Repo", str(repo), "-Effort", "ultra", "-ServiceTier", "fast"]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == 0, proc.stderr
    log = repo / ".ai/codex_output.txt"
    lines = log.read_text(encoding="utf-8-sig").splitlines()
    tokens = " ".join(lines[1:]).split()
    c_vals = _c_values(tokens)
    assert "model_reasoning_effort=ultra" in c_vals
    # Windows PowerShell 5.1 strips embedded double quotes when launching a native command, while PowerShell 7 keeps them.
    assert any(v.replace('"', '') == "service_tier=fast" for v in c_vals)
    result = json.loads(Path(str(log) + ".result.json").read_text(encoding="utf-8-sig"))
    assert result["reasoning_effort"] == "ultra"
    assert result["service_tier"] == "fast"


@pytest.mark.parametrize("platform, available, expected", [
    ("win32", {"powershell": "legacy", "pwsh": "core"}, "legacy"),
    ("linux", {"powershell": "legacy", "pwsh": "core"}, "core"),
    ("win32", {"pwsh": "core"}, "core"),
    ("linux", {"powershell": "legacy"}, "legacy"),
    ("win32", {}, None),
])
def test_powershell_resolver_preserves_windows_gate(platform, available, expected):
    assert _resolve_powershell(platform, available.get) == expected


@pytest.mark.parametrize("reported, expected, same", [
    ("/c/Users/runner/caller/.ai/task.md", "C:/Users/runner/caller/.ai/task.md", True),
    (r"C:\Users\runner\caller\.ai\task.md", "/c/Users/runner/caller/.ai/task.md", True),
    ("c:/Users/runner/caller/.ai/task.md", "C:/Users/runner/caller/.ai/task.md", True),
    ("/d/Users/runner/caller/.ai/task.md", "C:/Users/runner/caller/.ai/task.md", False),
    ("C:/Users/runner/repo/.ai/task.md", "C:/Users/runner/caller/.ai/task.md", False),
    ("C:/Users/runner/caller/.ai/decoy.md", "C:/Users/runner/caller/.ai/task.md", False),
])
def test_windows_brief_path_identity_preserves_full_file_reference(reported, expected, same):
    assert (_brief_path_identity(reported, "win32") == _brief_path_identity(expected, "win32")) is same


# --- v0.1.6 hardening tests (Windows launcher, stdin-prompt, subdir git, zero-BOM, timeout, strict-exit, scope-check) ---


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_resolves_npm_node_codex_js_shim(tmp_path: Path) -> None:
    """When codex shim has adjacent node_modules/@openai/codex/bin/codex.js, invoke node codex.js directly."""
    repo = tmp_path / "repo"
    repo.mkdir()
    shim_dir = tmp_path / "npm_shim"
    js_dir = shim_dir / "node_modules" / "@openai" / "codex" / "bin"
    js_dir.mkdir(parents=True)

    codex_js = js_dir / "codex.js"
    codex_js.write_text(
        'process.stdout.write("NODE_JS_DIRECT:" + JSON.stringify(process.argv.slice(2)) + "\\n");\n',
        encoding="utf-8",
    )

    if sys.platform == "win32":
        shim = shim_dir / "codex.cmd"
        shim.write_text("@echo off\r\necho SHIM_SHOULD_NOT_RUN\r\nexit /b 99\r\n", encoding="utf-8")
    else:
        shim = shim_dir / "codex"
        shim.write_text("#!/usr/bin/env bash\necho SHIM_SHOULD_NOT_RUN\nexit 99\n", encoding="utf-8", newline="\n")
        shim.chmod(0o755)

    env = os.environ.copy()
    env["CODEX_PATH"] = str(shim)

    if shutil.which("node") is None:
        fake_bin = tmp_path / "fake_node_bin"
        fake_bin.mkdir()
        if sys.platform == "win32":
            (fake_bin / "node.cmd").write_text(
                f'@echo off\r\n"{sys.executable}" -c "import json,sys; print(\'NODE_JS_DIRECT:\' + json.dumps(sys.argv[2:]))" %*\r\n',
                encoding="utf-8",
            )
        else:
            node_sh = fake_bin / "node"
            node_sh.write_text(
                f'#!/usr/bin/env bash\nexec "{sys.executable}" -c \'import json,sys; print("NODE_JS_DIRECT:" + json.dumps(sys.argv[2:]))\' "$@"\n',
                encoding="utf-8",
                newline="\n",
            )
            node_sh.chmod(0o755)
        env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")

    log_file = repo / ".ai" / "codex_node_shim.txt"
    proc = subprocess.run(
        [
            _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt", "hello shim",
            "-Repo", str(repo),
            "-LogFile", str(log_file),
        ],
        capture_output=True, text=True, env=env, check=False,
    )

    assert proc.returncode == 0, proc.stderr
    log_text = log_file.read_text(encoding="utf-8")
    assert "SHIM_SHOULD_NOT_RUN" not in log_text
    assert "NODE_JS_DIRECT:" in log_text
    assert "hello shim" in log_text


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_stdin_prompt_passes_dash_and_utf8_no_bom(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    capture_file = tmp_path / "captured.json"
    fake_codex = tmp_path / "fake_codex.sh"
    py_bash = to_bash_path(Path(sys.executable))
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        f'"{py_bash}" -c "import json,sys; data=sys.stdin.buffer.read(); open(r\'{capture_file}\',\'w\',encoding=\'utf-8\').write(json.dumps({{\'args\':sys.argv[1:],\'stdin_hex\':data.hex()}}))" "$@"\n'
        "echo 'stdin ok'\n",
        encoding="utf-8",
        newline="\n",
    )
    if sys.platform != "win32":
        fake_codex.chmod(0o755)

    prompt = "hello 測試\nline2"
    log_file = repo / ".ai" / "stdin_test.txt"
    proc = _run_sh(repo, fake_codex, ["--stdin-prompt", "--prompt", prompt, "--log-file", to_bash_path(log_file)])
    assert proc.returncode == 0, proc.stderr

    captured = json.loads(capture_file.read_text(encoding="utf-8"))
    assert captured["args"][-1] == "-"
    raw = bytes.fromhex(captured["stdin_hex"])
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw == prompt.encode("utf-8")


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_stdin_prompt_passes_dash_and_utf8_no_bom(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    capture_file = tmp_path / "captured.json"
    helper_py = tmp_path / "capture_stdin.py"
    helper_py.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "data = sys.stdin.buffer.read()\n"
        f"Path({str(capture_file)!r}).write_text(json.dumps({{'args': sys.argv[1:], 'stdin_hex': data.hex()}}), encoding='utf-8')\n"
        "print('stdin ok')\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_codex = tmp_path / "codex.cmd"
        fake_codex.write_text(f'@echo off\r\n"{sys.executable}" "{helper_py}" %*\r\n', encoding="utf-8")
    else:
        fake_codex = tmp_path / "codex.sh"
        fake_codex.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{helper_py}" "$@"\n', encoding="utf-8", newline="\n")
        fake_codex.chmod(0o755)

    prompt = "hello 測試\nline2"
    log_file = repo / ".ai" / "stdin_ps.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)
    proc = subprocess.run(
        [
            _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt", prompt,
            "-Repo", str(repo),
            "-LogFile", str(log_file),
            "-StdinPrompt",
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == 0, proc.stderr

    captured = json.loads(capture_file.read_text(encoding="utf-8"))
    assert captured["args"][-1] == "-"
    raw = bytes.fromhex(captured["stdin_hex"])
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw == prompt.encode("utf-8")


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_normalizes_brief_file_with_cygpath_on_msys(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("MSYS2 cygpath brief normalization applies on Windows Git Bash")
    repo = tmp_path / "repo"
    (repo / ".ai").mkdir(parents=True)
    brief = repo / ".ai" / "codex_task_msys.md"
    brief.write_text("# Brief\nDo work.\n", encoding="utf-8")

    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text('#!/usr/bin/env bash\nprintf "PROMPT_ARG=%s\\n" "${!#}"\n', encoding="utf-8", newline="\n")

    proc = _run_sh(repo, fake_codex, ["--brief-file", to_bash_path(brief)])
    assert proc.returncode == 0, proc.stderr
    log = brief.with_suffix(".txt").read_text(encoding="utf-8")
    line = next(l for l in log.splitlines() if l.startswith("PROMPT_ARG="))
    prompt_val = line[len("PROMPT_ARG="):]
    expected_brief = brief.resolve().as_posix()
    assert f"Read {expected_brief} and execute all instructions inside." == prompt_val


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
def test_run_codex_sh_subdir_repo_computes_real_file_hashes(tmp_path: Path) -> None:
    """--repo <subdir> must resolve git toplevel so already-dirty files hash properly instead of 'missing'."""
    repo = tmp_path / "repo"
    sub = repo / "packages" / "sub"
    sub.mkdir(parents=True)
    target = sub / "item.txt"
    target.write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@e.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
        check=True,
    )
    # Pre-dirty the file so both before and after have status " M"; only real sha256 differentiates them.
    target.write_text("v2-dirty\n", encoding="utf-8")

    fake_codex = tmp_path / "fake_codex.sh"
    py_bash = to_bash_path(Path(sys.executable))
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        f'"{py_bash}" -c "from pathlib import Path; Path(r\'{target}\').write_text(\'v3-edited\\n\', encoding=\'utf-8\')"\n'
        "echo ok\n",
        encoding="utf-8",
        newline="\n",
    )
    if sys.platform != "win32":
        fake_codex.chmod(0o755)

    log_file = sub / ".ai" / "sub.txt"
    proc = _run_sh(sub, fake_codex, ["--log-file", to_bash_path(log_file), "--prompt", "edit"])
    assert proc.returncode == 0, proc.stderr
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["files_changed"] == ["packages/sub/item.txt"]


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
def test_run_codex_ps1_subdir_repo_computes_real_file_hashes(tmp_path: Path) -> None:
    """PS1 parity: -Repo <subdir> resolves git toplevel so already-dirty files hash properly."""
    repo = tmp_path / "repo"
    sub = repo / "packages" / "sub"
    sub.mkdir(parents=True)
    target = sub / "item.txt"
    target.write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@e.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
        check=True,
    )
    target.write_text("v2-dirty\n", encoding="utf-8")

    helper_py = tmp_path / "edit_sub.py"
    helper_py.write_text(
        f"from pathlib import Path\nPath({str(target)!r}).write_text('v3-edited\\n', encoding='utf-8')\nprint('ok')\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_codex = tmp_path / "codex.cmd"
        fake_codex.write_text(f'@echo off\r\n"{sys.executable}" "{helper_py}"\r\n', encoding="utf-8")
    else:
        fake_codex = tmp_path / "codex.sh"
        fake_codex.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{helper_py}"\n', encoding="utf-8", newline="\n")
        fake_codex.chmod(0o755)

    log_file = sub / ".ai" / "sub.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)
    proc = subprocess.run(
        [
            _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt", "edit",
            "-Repo", str(sub),
            "-LogFile", str(log_file),
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["files_changed"] == ["packages/sub/item.txt"]


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_stale_log_cleanup_and_hard_failure_log(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".ai").mkdir(parents=True)
    log_file = repo / ".ai" / "stale.txt"
    for suffix, content in [
        ("", "STALE_LOG\n"),
        (".done", "STALE_DONE\n"),
        (".error", "STALE_ERR\n"),
        (".fallback_claude", "STALE_FB\n"),
        (".result.json", '{"status":"stale"}\n'),
    ]:
        Path(str(log_file) + suffix).write_text(content, encoding="utf-8")

    fake_codex = tmp_path / "fake_fail.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho 'hard failure boom'\nexit 7\n", encoding="utf-8", newline="\n")

    proc = _run_sh(repo, fake_codex, ["--prompt", "fail", "--log-file", to_bash_path(log_file)])
    assert proc.returncode == 1
    assert not Path(str(log_file) + ".done").exists()
    assert not Path(str(log_file) + ".fallback_claude").exists()
    log_text = log_file.read_text(encoding="utf-8")
    assert "STALE_LOG" not in log_text
    assert "[CODEX ERROR at " in log_text
    assert "hard failure boom" in log_text
    assert "hard failure boom" in Path(str(log_file) + ".error").read_text(encoding="utf-8")


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("mode", ["success", "error", "fallback"])
def test_run_codex_ps1_stale_log_cleanup_hard_failure_log_and_zero_bom(tmp_path: Path, mode: str) -> None:
    repo = tmp_path / "repo"
    (repo / ".ai").mkdir(parents=True)
    log_file = repo / ".ai" / f"sidecar_{mode}.txt"
    for suffix, content in [
        ("", "STALE_LOG\n"),
        (".done", "STALE_DONE\n"),
        (".error", "STALE_ERR\n"),
        (".fallback_claude", "STALE_FB\n"),
        (".result.json", '{"status":"stale"}\n'),
    ]:
        Path(str(log_file) + suffix).write_text(content, encoding="utf-8")

    if mode == "success":
        fake = _fake_ps_delegate(tmp_path, output="ok 測試", returncode=0)
        expected_rc = 0
    elif mode == "error":
        fake = _fake_ps_delegate(tmp_path, output="hard failure boom", returncode=7)
        expected_rc = 1
    else:
        fake = _fake_ps_delegate(tmp_path, output="ERROR: You've hit your usage limit", returncode=1)
        expected_rc = 0

    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    proc = subprocess.run(
        [
            _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt", "run 測試",
            "-Repo", str(repo),
            "-LogFile", str(log_file),
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == expected_rc, proc.stderr

    for suffix in ("", ".done", ".error", ".fallback_claude", ".result.json"):
        sidecar = Path(str(log_file) + suffix)
        if sidecar.exists():
            raw = sidecar.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf"), f"BOM found in {sidecar}"

    log_text = log_file.read_text(encoding="utf-8")
    assert "STALE_LOG" not in log_text
    if mode == "error":
        assert not Path(str(log_file) + ".done").exists()
        assert not Path(str(log_file) + ".fallback_claude").exists()
        assert "[CODEX ERROR at " in log_text
        assert "hard failure boom" in log_text
        assert "hard failure boom" in Path(str(log_file) + ".error").read_text(encoding="utf-8")


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_timeout_kills_tree_captures_partial_and_exits_124(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake_codex = tmp_path / "fake_hang.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        "echo 'partial stdout before hang'\n"
        "sleep 45 &\n"
        "wait\n",
        encoding="utf-8",
        newline="\n",
    )

    log_file = repo / ".ai" / "timeout.txt"
    t0 = time.monotonic()
    proc = _run_sh(repo, fake_codex, ["--prompt", "hang", "--log-file", to_bash_path(log_file), "--timeout", "2"])
    elapsed = time.monotonic() - t0

    assert proc.returncode == 124, proc.stderr
    assert elapsed < 25.0, f"timeout took too long: {elapsed:.1f}s"
    log_text = log_file.read_text(encoding="utf-8")
    err_text = Path(str(log_file) + ".error").read_text(encoding="utf-8")
    assert "partial stdout before hang" in log_text
    assert "partial stdout before hang" in err_text
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["status"] == "error"
    assert "timed out" in result["summary"].lower()


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_timeout_kills_tree_captures_partial_and_exits_124(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    sleeper_py = tmp_path / "hang.py"
    sleeper_py.write_text(
        "import time\nprint('partial stdout before hang', flush=True)\ntime.sleep(45)\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_codex = tmp_path / "codex.cmd"
        fake_codex.write_text(f'@echo off\r\n"{sys.executable}" "{sleeper_py}"\r\n', encoding="utf-8")
    else:
        fake_codex = tmp_path / "codex.sh"
        fake_codex.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{sleeper_py}"\n', encoding="utf-8", newline="\n")
        fake_codex.chmod(0o755)

    log_file = repo / ".ai" / "timeout_ps.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)
    t0 = time.monotonic()
    proc = subprocess.run(
        [
            _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt", "hang",
            "-Repo", str(repo),
            "-LogFile", str(log_file),
            "-Timeout", "2",
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    elapsed = time.monotonic() - t0

    assert proc.returncode == 124, proc.stderr
    assert elapsed < 25.0, f"timeout took too long: {elapsed:.1f}s"
    log_text = log_file.read_text(encoding="utf-8")
    err_text = Path(str(log_file) + ".error").read_text(encoding="utf-8")
    assert "partial stdout before hang" in log_text
    assert "partial stdout before hang" in err_text
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["status"] == "error"
    assert "timed out" in result["summary"].lower()


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.parametrize("bad_timeout", ["-1", "abc"])
def test_run_codex_sh_rejects_invalid_timeout(tmp_path: Path, bad_timeout: str) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8", newline="\n")
    proc = _run_sh(repo, fake_codex, ["--prompt", "do work", "--timeout", bad_timeout])
    assert proc.returncode == 2


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("bad_timeout", ["-1", "abc"])
def test_run_codex_ps1_rejects_invalid_timeout(tmp_path: Path, bad_timeout: str) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path)
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    proc = subprocess.run(
        [
            _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt", "do work",
            "-Repo", str(repo),
            "-Timeout", bad_timeout,
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    assert proc.returncode == 2


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.parametrize("strict, expected_rc", [(False, 0), (True, 4)])
def test_run_codex_sh_strict_exit_on_quota_fallback(tmp_path: Path, strict: bool, expected_rc: int) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake_codex = tmp_path / "fake_quota.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho \"ERROR: You've hit your usage limit\" >&2\nexit 1\n", encoding="utf-8", newline="\n")
    log_file = repo / ".ai" / "strict.txt"
    args = ["--prompt", "do work", "--log-file", to_bash_path(log_file)]
    if strict:
        args.append("--strict-exit")
    proc = _run_sh(repo, fake_codex, args)
    assert proc.returncode == expected_rc, proc.stderr
    assert Path(str(log_file) + ".fallback_claude").exists()
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["status"] == "fallback"


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.parametrize("strict, expected_rc", [(False, 0), (True, 4)])
def test_run_codex_ps1_strict_exit_on_quota_fallback(tmp_path: Path, strict: bool, expected_rc: int) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = _fake_ps_delegate(tmp_path, output="ERROR: You've hit your usage limit", returncode=1)
    log_file = repo / ".ai" / "strict_ps.txt"
    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake)
    cmd = [
        _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
        str(ROOT / "scripts" / "run_codex.ps1"),
        "-Prompt", "do work",
        "-Repo", str(repo),
        "-LogFile", str(log_file),
    ]
    if strict:
        cmd.append("-StrictExit")
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == expected_rc, proc.stderr
    assert Path(str(log_file) + ".fallback_claude").exists()
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["status"] == "fallback"


def _write_fake_research_hub(tmp_path: Path, calls_log: Path) -> Path:
    rh = tmp_path / "fake_research_hub.py"
    rh.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"calls_log = Path({str(calls_log)!r})\n"
        "args = sys.argv[1:]\n"
        "with calls_log.open('a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(args) + '\\n')\n"
        "if '--write-snapshot' in args:\n"
        "    snap = Path(args[args.index('--write-snapshot') + 1])\n"
        "    if os.environ.get('FAKE_PRE_FAIL') == '1':\n"
        "        print('pre snapshot failed', file=sys.stderr)\n"
        "        sys.exit(2)\n"
        "    snap.write_text('{\"files\": {}}', encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "rc = int(os.environ.get('FAKE_SCOPE_RC', '0'))\n"
        "if rc != 0:\n"
        "    print('scope drift detected', file=sys.stderr)\n"
        "sys.exit(rc)\n",
        encoding="utf-8",
    )
    return rh


@pytest.mark.skipif(_BASH is None, reason="bash not available")
@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
def test_run_codex_sh_scope_check_lifecycle(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@e.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
        check=True,
    )
    head_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

    marker = tmp_path / "codex_ran"
    fake_codex = tmp_path / "fake_codex.sh"
    fake_codex.write_text(f"#!/usr/bin/env bash\ntouch '{to_bash_path(marker)}'\necho ok\n", encoding="utf-8", newline="\n")

    # 1. Fail closed when --allowed is missing
    proc_no_allowed = _run_sh(repo, fake_codex, ["--prompt", "x", "--scope-check"])
    assert proc_no_allowed.returncode == 2
    assert not marker.exists()

    # 2. Fail closed when RESEARCH_HUB_BIN is missing
    proc_no_bin = _run_sh(repo, fake_codex, ["--prompt", "x", "--scope-check", "--allowed", "a.py"], {"RESEARCH_HUB_BIN": "/nonexistent/rh_bin"})
    assert proc_no_bin.returncode == 2
    assert not marker.exists()

    # 3. Passing scope check verifies --write-snapshot (outside repo), --before-snapshot, --baseline-commit, --allowed, --expected, --no-compile
    calls_log = tmp_path / "rh_calls_pass.jsonl"
    rh = _write_fake_research_hub(tmp_path, calls_log)
    log_file = repo / ".ai" / "scope_pass.txt"
    proc_pass = _run_sh(
        repo, fake_codex,
        ["--prompt", "x", "--log-file", to_bash_path(log_file), "--scope-check", "--allowed", "a.py", "--expected", "a.py"],
        {"RESEARCH_HUB_BIN": to_bash_path(rh), "FAKE_SCOPE_RC": "0"},
    )
    assert proc_pass.returncode == 0, proc_pass.stderr
    calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    pre_args, post_args = calls
    assert pre_args[:2] == ["context", "check-scope"]
    snap_path = Path(pre_args[pre_args.index("--write-snapshot") + 1])
    assert not str(snap_path.resolve()).startswith(str(repo.resolve()))
    assert Path(post_args[post_args.index("--before-snapshot") + 1]).resolve() == snap_path.resolve()
    assert post_args[post_args.index("--baseline-commit") + 1] == head_sha
    assert "--no-compile" in post_args
    assert "a.py" in post_args
    result_pass = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result_pass["status"] == "success"
    assert result_pass["scope_check"] == {"passed": True, "exit_code": 0}
    assert Path(str(log_file) + ".done").exists()

    # 4. Failing post-run check-scope on exit-0 Codex run -> status=error, .error exists, .done removed, exit 3
    calls_log_fail = tmp_path / "rh_calls_fail.jsonl"
    rh_fail = _write_fake_research_hub(tmp_path, calls_log_fail)
    log_fail = repo / ".ai" / "scope_fail.txt"
    Path(str(log_fail) + ".done").write_text("STALE\n", encoding="utf-8")
    proc_fail = _run_sh(
        repo, fake_codex,
        ["--prompt", "x", "--log-file", to_bash_path(log_fail), "--scope-check", "--allowed", "a.py"],
        {"RESEARCH_HUB_BIN": to_bash_path(rh_fail), "FAKE_SCOPE_RC": "1"},
    )
    assert proc_fail.returncode == 3, proc_fail.stderr
    assert not Path(str(log_fail) + ".done").exists()
    assert Path(str(log_fail) + ".error").exists()
    result_fail = json.loads(Path(str(log_fail) + ".result.json").read_text(encoding="utf-8"))
    assert result_fail["status"] == "error"
    assert result_fail["scope_check"] == {"passed": False, "exit_code": 1}


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
def test_run_codex_ps1_scope_check_lifecycle(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@e.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "init"],
        check=True,
    )
    head_sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

    fake = _fake_ps_delegate(tmp_path)
    base_env = os.environ.copy()
    base_env["CODEX_PATH"] = str(fake)

    # 1. Fail closed when -Allowed is omitted
    proc_no_allowed = subprocess.run(
        [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(ROOT / "scripts" / "run_codex.ps1"), "-Prompt", "x", "-Repo", str(repo), "-ScopeCheck"],
        capture_output=True, text=True, env=base_env, check=False,
    )
    assert proc_no_allowed.returncode == 2

    # 2. Fail closed when RESEARCH_HUB_BIN is missing
    env_missing = dict(base_env, RESEARCH_HUB_BIN=str(tmp_path / "missing_rh.exe"))
    proc_no_bin = subprocess.run(
        [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(ROOT / "scripts" / "run_codex.ps1"), "-Prompt", "x", "-Repo", str(repo), "-ScopeCheck", "-Allowed", "a.py"],
        capture_output=True, text=True, env=env_missing, check=False,
    )
    assert proc_no_bin.returncode == 2

    # 3. Passing scope check
    calls_log = tmp_path / "rh_ps_pass.jsonl"
    rh = _write_fake_research_hub(tmp_path, calls_log)
    log_pass = repo / ".ai" / "scope_ps_pass.txt"
    env_pass = dict(base_env, RESEARCH_HUB_BIN=str(rh), FAKE_SCOPE_RC="0")
    proc_pass = subprocess.run(
        [
            _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt", "x", "-Repo", str(repo), "-LogFile", str(log_pass),
            "-ScopeCheck", "-Allowed", "a.py", "-Expected", "a.py",
        ],
        capture_output=True, text=True, env=env_pass, check=False,
    )
    assert proc_pass.returncode == 0, proc_pass.stderr
    calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    pre_args, post_args = calls
    snap_path = Path(pre_args[pre_args.index("--write-snapshot") + 1])
    assert not str(snap_path.resolve()).startswith(str(repo.resolve()))
    assert Path(post_args[post_args.index("--before-snapshot") + 1]).resolve() == snap_path.resolve()
    assert post_args[post_args.index("--baseline-commit") + 1] == head_sha
    assert "--no-compile" in post_args
    result_pass = json.loads(Path(str(log_pass) + ".result.json").read_text(encoding="utf-8"))
    assert result_pass["status"] == "success"
    assert result_pass["scope_check"] == {"passed": True, "exit_code": 0}
    assert Path(str(log_pass) + ".done").exists()

    # 4. Failing post-run check-scope -> exit 3, status=error, .error written, .done removed
    calls_log_fail = tmp_path / "rh_ps_fail.jsonl"
    rh_fail = _write_fake_research_hub(tmp_path, calls_log_fail)
    log_fail = repo / ".ai" / "scope_ps_fail.txt"
    Path(str(log_fail) + ".done").write_text("STALE\n", encoding="utf-8")
    env_fail = dict(base_env, RESEARCH_HUB_BIN=str(rh_fail), FAKE_SCOPE_RC="1")
    proc_fail = subprocess.run(
        [
            _POWERSHELL, "-NoLogo", "-NoProfile", "-File",
            str(ROOT / "scripts" / "run_codex.ps1"),
            "-Prompt", "x", "-Repo", str(repo), "-LogFile", str(log_fail),
            "-ScopeCheck", "-Allowed", "a.py",
        ],
        capture_output=True, text=True, env=env_fail, check=False,
    )
    assert proc_fail.returncode == 3, proc_fail.stderr
    assert not Path(str(log_fail) + ".done").exists()
    assert Path(str(log_fail) + ".error").exists()
    result_fail = json.loads(Path(str(log_fail) + ".result.json").read_text(encoding="utf-8"))
    assert result_fail["status"] == "error"
    assert result_fail["scope_check"] == {"passed": False, "exit_code": 1}


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_timeout_kills_sigterm_trapping_descendant(tmp_path: Path) -> None:
    """Timeout must SIGKILL SIGTERM-ignoring descendants even if the leader exits on SIGTERM."""
    repo = tmp_path / "repo"
    repo.mkdir()
    fake_codex = tmp_path / "fake_sigterm_trap.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        "( trap '' TERM; echo 'descendant alive'; sleep 45 ) &\n"
        "wait\n",
        encoding="utf-8",
        newline="\n",
    )

    log_file = repo / ".ai" / "timeout_sigterm.txt"
    t0 = time.monotonic()
    proc = _run_sh(repo, fake_codex, ["--prompt", "hang", "--log-file", to_bash_path(log_file), "--timeout", "2"])
    elapsed = time.monotonic() - t0

    assert proc.returncode == 124, proc.stderr
    assert elapsed < 25.0, f"timeout took too long: {elapsed:.1f}s"
    assert "descendant alive" in log_file.read_text(encoding="utf-8")


@pytest.mark.skipif(_POWERSHELL is None, reason="PowerShell runtime not on PATH")
def test_run_codex_ps1_stdin_prompt_timeout_when_child_stalls(tmp_path: Path) -> None:
    """Large -StdinPrompt on a stalled child must still respect -Timeout instead of blocking on pipe write."""
    repo = tmp_path / "repo"
    repo.mkdir()
    sleeper_py = tmp_path / "stall_no_stdin.py"
    sleeper_py.write_text(
        "import time\nprint('stalled without reading stdin', flush=True)\ntime.sleep(45)\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_codex = tmp_path / "codex.cmd"
        fake_codex.write_text(f'@echo off\r\n"{sys.executable}" "{sleeper_py}"\r\n', encoding="utf-8")
    else:
        fake_codex = tmp_path / "codex.sh"
        fake_codex.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{sleeper_py}"\n', encoding="utf-8", newline="\n")
        fake_codex.chmod(0o755)

    log_file = repo / ".ai" / "stdin_timeout_ps.txt"
    driver_ps1 = tmp_path / "invoke_large_stdin.ps1"
    driver_ps1.write_text(
        f"$largePrompt = 'x' * 262144\n"
        f"& '{ROOT / 'scripts' / 'run_codex.ps1'}' "
        f"-Prompt $largePrompt "
        f"-Repo '{repo}' "
        f"-LogFile '{log_file}' "
        f"-StdinPrompt -Timeout 2\n"
        f"exit $LASTEXITCODE\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["CODEX_PATH"] = str(fake_codex)
    env["CODEX_DELEGATE_ALLOW_INLINE"] = "1"

    t0 = time.monotonic()
    proc = subprocess.run(
        [_POWERSHELL, "-NoLogo", "-NoProfile", "-File", str(driver_ps1)],
        capture_output=True, text=True, env=env, check=False,
    )
    elapsed = time.monotonic() - t0

    assert proc.returncode == 124, proc.stderr
    assert elapsed < 25.0, f"timeout took too long: {elapsed:.1f}s"
    assert "stalled without reading stdin" in log_file.read_text(encoding="utf-8")
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["status"] == "error"
    assert "timed out" in result["summary"].lower()


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_timeout_zero_padded_decimal_exits_124(tmp_path: Path) -> None:
    """Zero-padded --timeout 08 must parse as decimal 8, not Bash octal."""
    repo = tmp_path / "repo"
    repo.mkdir()
    fake_codex = tmp_path / "fake_hang.sh"
    fake_codex.write_text(
        "#!/usr/bin/env bash\n"
        "echo 'partial stdout before hang'\n"
        "sleep 60 &\n"
        "wait\n",
        encoding="utf-8",
        newline="\n",
    )

    log_file = repo / ".ai" / "timeout_08.txt"
    t0 = time.monotonic()
    proc = _run_sh(repo, fake_codex, ["--prompt", "hang", "--log-file", to_bash_path(log_file), "--timeout", "08"])
    elapsed = time.monotonic() - t0

    assert proc.returncode == 124, proc.stderr
    assert "value too great for base" not in proc.stderr
    assert "Codex timed out after 8s" in proc.stderr
    assert elapsed < 40.0, f"timeout took too long: {elapsed:.1f}s"
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["status"] == "error"
    assert "timed out after 8s" in result["summary"].lower()


@pytest.mark.skipif(_BASH is None, reason="bash not available")
def test_run_codex_sh_timeout_double_zero_disables_timeout(tmp_path: Path) -> None:
    """Zero-padded --timeout 00 normalizes to 0 (timeout disabled)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    fake_codex = tmp_path / "fake_ok.sh"
    fake_codex.write_text("#!/usr/bin/env bash\necho 'ok'\n", encoding="utf-8", newline="\n")

    log_file = repo / ".ai" / "timeout_00.txt"
    proc = _run_sh(repo, fake_codex, ["--prompt", "ok", "--log-file", to_bash_path(log_file), "--timeout", "00"])

    assert proc.returncode == 0, proc.stderr
    assert "value too great for base" not in proc.stderr
    result = json.loads(Path(str(log_file) + ".result.json").read_text(encoding="utf-8"))
    assert result["status"] == "success"


