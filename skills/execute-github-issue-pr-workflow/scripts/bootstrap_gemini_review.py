#!/usr/bin/env python3
"""Scaffold hardened Gemini PR Review assets into a repository deterministically."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import _gh_common


SKILL_ROOT = _SCRIPTS_DIR.parent
ASSETS_DIR = SKILL_ROOT / "assets"
ASSET_MAPPINGS = (
    ("gemini-review.yml", Path(".github") / "workflows" / "gemini-review.yml"),
    ("repo-pr-review.toml", Path(".gemini") / "commands" / "repo-pr-review.toml"),
)


def _check_gemini_secret(
    *,
    repo: str | None,
    repo_dir: Path,
) -> dict[str, Any]:
    try:
        resolved_repo = repo or _gh_common.resolve_repo_from_cwd(repo_dir)
        owner, name = _gh_common.validate_repo_slug(resolved_repo)
        canonical_repo = f"{owner}/{name}"
        secrets = _gh_common.gh_json(
            ["secret", "list", "-R", canonical_repo, "--json", "name"],
            cwd=repo_dir,
        )
        configured = any(
            isinstance(item, dict) and item.get("name") == "GEMINI_API_KEY"
            for item in (secrets or [])
        )
        status = "configured" if configured else "missing"
        guidance = (
            None
            if configured
            else (
                "GEMINI_API_KEY is not configured. Ask the repository owner to add it "
                "manually under Repository Settings -> Secrets and variables -> Actions "
                "(do not auto-generate, reuse, copy, or commit secret values)."
            )
        )
        return {
            "repo": canonical_repo,
            "status": status,
            "manual_setup_required": not configured,
            "guidance": guidance,
        }
    except (OSError, ValueError, _gh_common.CommandError) as exc:
        return {
            "repo": repo,
            "status": "unknown_no_permission",
            "manual_setup_required": True,
            "guidance": (
                f"Unable to inspect repository secrets ({exc}). Confirm manually under "
                "Repository Settings -> Secrets and variables -> Actions whether "
                "GEMINI_API_KEY is configured."
            ),
        }


def bootstrap_gemini_review(
    *,
    repo_dir: str | Path,
    repo: str | None = None,
    check_secret: bool = False,
    overwrite: bool = False,
    dry_run: bool = False,
    assets_dir: Path = ASSETS_DIR,
) -> dict[str, Any]:
    """Install static Gemini PR Review workflow and prompt files into ``repo_dir``."""
    target_root = Path(repo_dir).resolve()
    results: list[dict[str, Any]] = []
    conflicts: list[str] = []

    planned: list[tuple[Path, Path, str]] = []
    for asset_name, rel_dest in ASSET_MAPPINGS:
        src_path = assets_dir / asset_name
        if not src_path.is_file():
            raise FileNotFoundError(f"Missing bundled asset template: {src_path}")
        dest_path = target_root / rel_dest
        exists = dest_path.exists()
        if exists and not overwrite:
            conflicts.append(str(rel_dest))
            results.append(
                {
                    "asset": asset_name,
                    "destination": str(dest_path),
                    "relative_destination": str(rel_dest),
                    "status": "exists_skipped",
                }
            )
            continue
        planned.append((src_path, dest_path, asset_name))

    if conflicts and not dry_run:
        raise FileExistsError(
            "Refusing to overwrite existing file(s) without --overwrite: "
            + ", ".join(conflicts)
        )

    for src_path, dest_path, asset_name in planned:
        rel_dest = dest_path.relative_to(target_root)
        action_status = (
            "would_overwrite"
            if (dry_run and dest_path.exists())
            else ("would_write" if dry_run else ("overwritten" if dest_path.exists() else "written"))
        )
        if not dry_run:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            content = src_path.read_bytes()
            dest_path.write_bytes(content)
        results.append(
            {
                "asset": asset_name,
                "destination": str(dest_path),
                "relative_destination": str(rel_dest),
                "status": action_status,
            }
        )

    payload: dict[str, Any] = {
        "repo_dir": str(target_root),
        "dry_run": bool(dry_run),
        "overwrite": bool(overwrite),
        "files": results,
    }
    if check_secret:
        payload["secret_check"] = _check_gemini_secret(repo=repo, repo_dir=target_root)
    return payload


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-dir",
        required=True,
        help="Target repository checkout path",
    )
    parser.add_argument(
        "--repo",
        help="Optional GitHub repository slug in owner/repo format (used with --check-secret)",
    )
    parser.add_argument(
        "--check-secret",
        action="store_true",
        help="Read-only check whether GEMINI_API_KEY is configured in GitHub Actions secrets",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing workflow/prompt files if already present",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned file operations without modifying the filesystem",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload = bootstrap_gemini_review(
            repo_dir=args.repo_dir,
            repo=args.repo,
            check_secret=args.check_secret,
            overwrite=args.overwrite,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError, _gh_common.CommandError) as exc:
        print(f"bootstrap_gemini_review error: {exc}", file=sys.stderr)
        return 2
    _gh_common.emit_json(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
