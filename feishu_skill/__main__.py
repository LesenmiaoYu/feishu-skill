"""Feishu skill CLI dispatcher.

All business logic lives in feishu_skill.ops.* — this module only parses args,
wires up the FeishuClient, dispatches, and formats output.

Exit codes (per spec §8):
    0   success
    1   other / generic failure
    2   auth error
    3   URL parse error
    4   import error (Feishu refused to parse the markdown, etc.)
    5   destructive op rolled back from snapshot
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from typing import Any, Callable

# -----------------------------------------------------------------------------
# Exit codes
# -----------------------------------------------------------------------------
EXIT_OK = 0
EXIT_GENERIC = 1
EXIT_AUTH = 2
EXIT_URL = 3
EXIT_IMPORT = 4
EXIT_ROLLBACK = 5


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
def _eprint(*args: Any, **kwargs: Any) -> None:
    print(*args, file=sys.stderr, **kwargs)


def _print_json(obj: Any) -> None:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    sys.stdout.flush()


def _read_md_input(arg_value: str) -> tuple[str, str | None]:
    """Return (markdown_text, md_path_or_None).

    If arg_value == '-', read stdin and return (text, None).
    Otherwise read the file and return (text, absolute_path).
    """
    if arg_value == "-":
        return sys.stdin.read(), None
    from pathlib import Path

    p = Path(arg_value).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"markdown file not found: {p}")
    return p.read_text(encoding="utf-8"), str(p)


def _materialize_stdin_to_tempfile(text: str, suffix: str = ".md") -> str:
    """Write stdin content to a temp file so md_parser can read it by path."""
    import tempfile

    fd, path = tempfile.mkstemp(prefix="feishu-cli-", suffix=suffix)
    with open(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return path


# -----------------------------------------------------------------------------
# Parser
# -----------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="feishu",
        description="Feishu docx CLI — write, read, patch Feishu docs from markdown.",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Print debug output to stderr"
    )
    sub = parser.add_subparsers(dest="cmd", metavar="<command>")
    sub.required = True

    p_auth = sub.add_parser("auth-check", help="Renew the existing login if needed and verify read access")
    p_auth.add_argument("--path", default="/open-apis/authen/v1/user_info",
                        help="Read-only OpenAPI path to verify; response contents are not printed")

    # read
    p_read = sub.add_parser("read", help="Read a Feishu doc and print markdown to stdout")
    p_read.add_argument("url", help="Feishu doc or wiki URL")

    # write (full replace)
    p_write = sub.add_parser(
        "write",
        help="Full-replace a Feishu doc with a markdown file (auto-snapshots first)",
    )
    p_write.add_argument("url", help="Feishu doc or wiki URL")
    p_write.add_argument(
        "--from",
        dest="md_from",
        required=True,
        help="Markdown path, or '-' to read from stdin",
    )

    # new (create)
    p_new = sub.add_parser("new", help="Create a new docx, optionally populated from markdown")
    p_new.add_argument("--title", required=True, help="Title of the new doc")
    p_new.add_argument(
        "--parent-wiki",
        dest="parent_wiki",
        default=None,
        help="Wiki parent node token (moves the new doc into the wiki under this parent)",
    )
    p_new.add_argument(
        "--parent-folder",
        dest="parent_folder",
        default=None,
        help="Drive folder token (creates the new doc inside this folder)",
    )
    p_new.add_argument(
        "--from",
        dest="md_from",
        default=None,
        help="Optional markdown path (or '-' for stdin) to populate the new doc",
    )

    # append
    p_append = sub.add_parser("append", help="Append markdown content to the end of a doc")
    p_append.add_argument("url")
    p_append.add_argument("--from", dest="md_from", required=True)

    # insert
    p_insert = sub.add_parser("insert", help="Insert markdown after a specific block")
    p_insert.add_argument("url")
    p_insert.add_argument("--after", dest="after_block", required=True, help="Anchor block_id")
    p_insert.add_argument("--from", dest="md_from", required=True)

    # patch
    p_patch = sub.add_parser("patch", help="Replace the text content of a single block")
    p_patch.add_argument("url")
    p_patch.add_argument("--block", dest="block_id", required=True, help="Target block_id")
    p_patch.add_argument("--content", required=True, help="New text content")

    # mermaid
    p_mermaid = sub.add_parser("mermaid", help="Insert a native mermaid AddOn block")
    p_mermaid.add_argument("url")
    p_mermaid.add_argument(
        "--after",
        dest="after_block",
        default=None,
        help="Insert after this block_id (default: append at end)",
    )
    p_mermaid.add_argument(
        "--source",
        required=True,
        help="Mermaid source, or '-' to read from stdin",
    )

    # snapshot
    p_snap = sub.add_parser("snapshot", help="Manual snapshot of a doc")
    p_snap.add_argument("url")

    # restore
    p_restore = sub.add_parser("restore", help="Restore a doc from a snapshot")
    p_restore.add_argument("url")
    p_restore.add_argument("--snapshot", dest="snapshot_id", required=True)

    # list-snapshots
    p_list = sub.add_parser("list-snapshots", help="List available snapshots for a doc")
    p_list.add_argument("url")

    # cleanup-temps
    p_cleanup = sub.add_parser(
        "cleanup-temps",
        help="Preview old skill temp docs; deletion requires --apply",
    )
    p_cleanup.add_argument("--apply", action="store_true", help="Delete the listed eligible temp docs")
    p_cleanup.add_argument("--include-legacy", action="store_true", help="Also inspect exact legacy temp names at drive root")

    return parser


# -----------------------------------------------------------------------------
# Dispatcher
# -----------------------------------------------------------------------------
def _make_client(verbose: bool):
    """Build a FeishuClient using the shared auth module. Raises on auth failure."""
    from feishu_skill.api import FeishuClient  # type: ignore

    return FeishuClient.from_local_auth()


def _dispatch(args: argparse.Namespace) -> int:
    verbose = bool(args.verbose)

    # Lazy imports — keep --help fast and allow partial install to still show usage.
    try:
        client = _make_client(verbose)
    except Exception as e:
        # Auth errors get their own exit code
        from feishu_skill.auth import FeishuAuthError  # type: ignore

        if isinstance(e, FeishuAuthError):
            _eprint(f"auth error: {e}")
            _eprint("hint: inspect the auth error above; log in only if the existing login cannot be renewed.")
            return EXIT_AUTH
        _eprint(f"failed to initialize Feishu client: {e}")
        if verbose:
            traceback.print_exc()
        return EXIT_GENERIC

    cmd = args.cmd

    try:
        if cmd == "auth-check":
            if not args.path.startswith("/open-apis/") or "?" in args.path:
                raise ValueError("auth-check requires an /open-apis/ path without query parameters")
            client.get(args.path)
            _print_json({"ok": True, "authenticated": True, "read_verified": True})
            return EXIT_OK

        if cmd == "read":
            # Owned by Agent D (doc_reader) — we just glue it.
            from feishu_skill.url_resolve import resolve_to_docx  # type: ignore
            from feishu_skill.doc_reader import blocks_to_markdown  # type: ignore

            doc_id = resolve_to_docx(client, args.url)
            # GET all blocks for this doc. Pagination handled by Agent D ideally,
            # but keep a safe fallback here.
            blocks: list[dict] = []
            page_token: str | None = None
            while True:
                params: dict[str, Any] = {"page_size": 500}
                if page_token:
                    params["page_token"] = page_token
                resp = client.get(f"/open-apis/docx/v1/documents/{doc_id}/blocks", **params)
                data = resp.get("data", resp)
                items = data.get("items", []) or []
                blocks.extend(items)
                page_token = data.get("page_token")
                if not data.get("has_more") or not page_token:
                    break
            md = blocks_to_markdown(blocks, client=client)
            sys.stdout.write(md)
            if not md.endswith("\n"):
                sys.stdout.write("\n")
            sys.stdout.flush()
            return EXIT_OK

        if cmd == "write":
            from feishu_skill.ops.write import write as op_write

            md_text, md_path = _read_md_input(args.md_from)
            cleanup_path: str | None = None
            if md_path is None:
                md_path = _materialize_stdin_to_tempfile(md_text)
                cleanup_path = md_path
            try:
                result = op_write(client, args.url, md_path, verbose=verbose)
            finally:
                if cleanup_path:
                    try:
                        import os

                        os.unlink(cleanup_path)
                    except OSError:
                        pass
            _print_json(result)
            return EXIT_OK

        if cmd == "new":
            from feishu_skill.ops.create import create as op_create

            md_path = None
            cleanup_path = None
            if args.md_from:
                md_text, md_path = _read_md_input(args.md_from)
                if md_path is None:
                    md_path = _materialize_stdin_to_tempfile(md_text)
                    cleanup_path = md_path
            try:
                result = op_create(
                    client,
                    args.title,
                    parent_wiki=args.parent_wiki,
                    parent_folder=args.parent_folder,
                    md_path=md_path,
                    verbose=verbose,
                )
            finally:
                if cleanup_path:
                    try:
                        import os

                        os.unlink(cleanup_path)
                    except OSError:
                        pass
            _print_json(result)
            return EXIT_OK

        if cmd == "append":
            from feishu_skill.ops.append import append as op_append

            md_text, md_path = _read_md_input(args.md_from)
            cleanup_path = None
            if md_path is None:
                md_path = _materialize_stdin_to_tempfile(md_text)
                cleanup_path = md_path
            try:
                result = op_append(client, args.url, md_path, verbose=verbose)
            finally:
                if cleanup_path:
                    try:
                        import os

                        os.unlink(cleanup_path)
                    except OSError:
                        pass
            _print_json(result)
            return EXIT_OK

        if cmd == "insert":
            from feishu_skill.ops.insert import insert as op_insert

            md_text, md_path = _read_md_input(args.md_from)
            cleanup_path = None
            if md_path is None:
                md_path = _materialize_stdin_to_tempfile(md_text)
                cleanup_path = md_path
            try:
                result = op_insert(
                    client,
                    args.url,
                    after_block=args.after_block,
                    md_path=md_path,
                    verbose=verbose,
                )
            finally:
                if cleanup_path:
                    try:
                        import os

                        os.unlink(cleanup_path)
                    except OSError:
                        pass
            _print_json(result)
            return EXIT_OK

        if cmd == "patch":
            from feishu_skill.ops.patch import patch as op_patch

            result = op_patch(
                client,
                args.url,
                block_id=args.block_id,
                content=args.content,
                verbose=verbose,
            )
            _print_json(result)
            return EXIT_OK

        if cmd == "mermaid":
            from feishu_skill.ops.mermaid import mermaid as op_mermaid

            if args.source == "-":
                src = sys.stdin.read()
            else:
                src = args.source
            result = op_mermaid(
                client,
                args.url,
                source=src,
                after_block=args.after_block,
                verbose=verbose,
            )
            _print_json(result)
            return EXIT_OK

        if cmd == "snapshot":
            from feishu_skill.url_resolve import resolve_to_docx  # type: ignore
            from feishu_skill.snapshot import snapshot as snap_snapshot  # type: ignore

            doc_id = resolve_to_docx(client, args.url)
            path = snap_snapshot(client, doc_id)
            _print_json({"ok": True, "doc_id": doc_id, "snapshot_path": path})
            return EXIT_OK

        if cmd == "restore":
            from feishu_skill.url_resolve import resolve_to_docx  # type: ignore
            from feishu_skill.snapshot import restore as snap_restore, list_snapshots  # type: ignore

            doc_id = resolve_to_docx(client, args.url)
            # Allow --snapshot to be either an id (filename stem) or a full path
            snaps = list_snapshots(doc_id)
            target_path: str | None = None
            for s in snaps:
                sid = s.get("id") or s.get("path", "")
                if sid == args.snapshot_id or s.get("path") == args.snapshot_id:
                    target_path = s.get("path")
                    break
            if target_path is None:
                # Treat the argument as a literal path
                target_path = args.snapshot_id
            snap_restore(client, doc_id, target_path)
            _print_json({"ok": True, "doc_id": doc_id, "restored_from": target_path})
            return EXIT_OK

        if cmd == "cleanup-temps":
            from feishu_skill.ops.cleanup import cleanup_temps as op_cleanup  # type: ignore

            result = op_cleanup(client, verbose=verbose, apply=args.apply, include_legacy=args.include_legacy)
            _print_json(result)
            return EXIT_OK

        if cmd == "list-snapshots":
            from feishu_skill.url_resolve import resolve_to_docx  # type: ignore
            from feishu_skill.snapshot import list_snapshots  # type: ignore

            doc_id = resolve_to_docx(client, args.url)
            snaps = list_snapshots(doc_id)
            _print_json({"ok": True, "doc_id": doc_id, "snapshots": snaps})
            return EXIT_OK

        _eprint(f"unknown command: {cmd}")
        return EXIT_GENERIC

    except Exception as e:
        # Classify for exit code
        name = type(e).__name__
        if name == "FeishuAuthError":
            _eprint(f"auth error: {e}")
            return EXIT_AUTH
        if name in ("URLParseError", "FeishuURLParseError", "ValueError") and "url" in str(e).lower():
            _eprint(f"url error: {e}")
            return EXIT_URL
        if name in ("FeishuImportError", "ImportTaskError"):
            _eprint(f"import error: {e}")
            return EXIT_IMPORT
        if name in ("RollbackTriggered", "FeishuRollbackError"):
            _eprint(f"rollback triggered: {e}")
            return EXIT_ROLLBACK
        _eprint(f"error: {e}")
        if verbose:
            traceback.print_exc()
        return EXIT_GENERIC


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return _dispatch(args)


if __name__ == "__main__":
    sys.exit(main())
