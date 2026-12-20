"""Host, runner, and NFS forms of one storage layout collapse to the same virtual path."""

from core.tools.paths import member_scope, redact_host_paths, session_scope

_NFS = "198.51.100.23:/enas-example00000000/workspace-prod"
_MEMBER = f"{_NFS}/projects/proj_000000000001/members/user_000000000001/workspace"


def _redact(text: str, storage: str) -> str:
    return redact_host_paths(
        text,
        storage,
        member_scope("proj_000000000001", "user_000000000001"),
    )


def test_nfs_member_mount_hides_export_and_identity(tmp_path) -> None:
    text = f"{_MEMBER} on /workspace type nfs (rw,relatime)"
    redacted = _redact(text, str(tmp_path))
    assert redacted == "/workspace on /workspace type nfs (rw,relatime)"
    assert "198.51.100" not in redacted
    assert "workspace-prod" not in redacted
    assert "user_000000000001" not in redacted


def test_same_member_layout_from_runner_and_api_roots(tmp_path) -> None:
    suffix = "/projects/proj_000000000001/members/user_000000000001/workspace/results/a.txt"
    for prefix in (
        "/mnt/example/workspace-prod",
        "/mnt/example/workspace",
        "/runner/workspaces",
        "/app/data/workspace",
    ):
        assert _redact(prefix + suffix, str(tmp_path)) == "/workspace/results/a.txt"


def test_shared_skills_and_public_mounts(tmp_path) -> None:
    shared = f"{_NFS}/projects/proj_000000000001/shared/workspace/readme.md"
    user_skills = f"{_NFS}/users/user_000000000001/skills/my-skill/SKILL.md"
    platform = f"{_NFS}/skills/platform/html-report-generation/SKILL.md"
    community = f"{_NFS}/skills/community/shared-demo/SKILL.md"
    legacy_platform = f"{_NFS}/.skill-mounts/platform on /skills/platform"
    legacy_nested = f"{_NFS}/public/skills/html-report-generation/SKILL.md"
    public = f"{_NFS}/public/refs/uniprot.fasta on /public"
    redacted = _redact(
        "\n".join(
            (shared, user_skills, platform, community, legacy_platform, legacy_nested, public)
        ),
        str(tmp_path),
    )
    assert redacted.splitlines() == [
        "/shared/readme.md",
        "/skills/user/my-skill/SKILL.md",
        "/skills/platform/html-report-generation/SKILL.md",
        "/skills/community/shared-demo/SKILL.md",
        "/skills/platform on /skills/platform",
        "/skills/platform/html-report-generation/SKILL.md",
        "/public/refs/uniprot.fasta on /public",
    ]
    assert "enas-" not in redacted


def test_session_host_path_still_becomes_workspace(tmp_path) -> None:
    storage = tmp_path / "data" / "workspace"
    host = storage / "users" / "user_1" / "sessions" / "web_abc" / "run.py"
    scope = session_scope("user_1", "web_abc")
    assert redact_host_paths(str(host), str(storage), scope) == "/workspace/run.py"


def test_virtual_paths_are_left_unchanged(tmp_path) -> None:
    text = "use /workspace/a.txt, /shared/b.txt, /public/c.txt, and /skills/platform/d"
    assert _redact(text, str(tmp_path)) == text
