"""Quota gate for bash / python.

判断只用账本上已有的用量，不扫盘。可能写出文件的 shell 在已满时直接失败；
``ls`` 这类只读命令照常运行。Python 无法估计写入量，已满时整段拒绝。
"""

from __future__ import annotations

import shlex
from typing import Any

from core.filesystem.quota import StorageQuotaExceededError
from core.tools.base import ToolExecutionContext, ToolOutput

# 只读或只删除。删除不增加用量，超额后仍允许，方便腾出空间。
_READONLY = frozenset(
    {
        "ls",
        "dir",
        "cat",
        "head",
        "tail",
        "pwd",
        "echo",
        "printf",
        "true",
        "false",
        "test",
        "[",
        "[[",
        "cd",
        "find",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "wc",
        "stat",
        "file",
        "du",
        "df",
        "tree",
        "less",
        "more",
        "nl",
        "od",
        "hexdump",
        "diff",
        "cmp",
        "comm",
        "sha256sum",
        "sha1sum",
        "md5sum",
        "cksum",
        "which",
        "type",
        "whereis",
        "whoami",
        "id",
        "uname",
        "date",
        "env",
        "printenv",
        "basename",
        "dirname",
        "realpath",
        "readlink",
        "sort",
        "uniq",
        "cut",
        "tr",
        "rev",
        "tac",
        "fold",
        "paste",
        "column",
        "seq",
        "expr",
        "sleep",
        ":",
        "rm",
        "rmdir",
        "unlink",
    }
)
_WRAPPERS = frozenset({"command", "builtin", "exec", "nice", "nohup", "time", "stdbuf", "env"})
_FIND_WRITE = frozenset(
    {"-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls", "-fprint0"}
)


def shell_may_write(command: str) -> bool:
    """无法证明只读（或只删除）时视为可能写入。"""
    if _has_hidden_write(command):
        return True
    for segment in _segments(command):
        if not segment.strip():
            continue
        try:
            argv = shlex.split(segment, posix=True)
        except ValueError:
            return True
        if not argv:
            continue
        effective = _effective_argv(argv)
        if not effective:
            continue
        name = effective[0].rsplit("/", 1)[-1]
        if name not in _READONLY or _args_write(name, effective):
            return True
    return False


async def refuse_exec_if_quota_full(
    ctx: ToolExecutionContext,
    *,
    storage_quota: Any | None = None,
) -> ToolOutput | None:
    """已用满（再写 1 字节即超额）时返回给 Agent 的失败结果；未注入配额则不拦。"""
    quota = storage_quota or ctx.tool_services.storage_quota
    if quota is None:
        return None
    try:
        await quota.check(ctx.user_id, 1)
    except StorageQuotaExceededError as exc:
        return ToolOutput(summary="storage quota exceeded", details=str(exc), is_error=True)
    return None


def _has_hidden_write(command: str) -> bool:
    """引号外的文件重定向，以及命令替换（里面可以是任意命令）。"""
    in_single = False
    in_double = False
    i = 0
    while i < len(command):
        ch = command[i]
        if ch == "\\" and not in_single:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and _opens_a_writer(command, i, ch, in_double=in_double):
            return True
        i += 1
    return False


def _opens_a_writer(command: str, index: int, ch: str, *, in_double: bool) -> bool:
    if command.startswith("$(", index) or ch == "`":
        return True
    return not in_double and ch == ">" and not _fd_dup(command, index)


def _fd_dup(command: str, index: int) -> bool:
    """``>&1`` / ``>&-`` 是描述符复制，不是写文件。"""
    if index + 1 >= len(command) or command[index + 1] != "&":
        return False
    nxt = command[index + 2] if index + 2 < len(command) else ""
    return nxt.isdigit() or nxt == "-"


def _splits_command(ch: str, buf: list[str]) -> bool:
    """`;`, `|`, newline, and a background `&` that is not part of `>&`."""
    if ch in ";|\n":
        return True
    return ch == "&" and not (buf and buf[-1] == ">")


def _segments(command: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    i = 0
    while i < len(command):
        ch = command[i]
        if ch == "\\" and not in_single:
            buf.append(ch)
            if i + 1 < len(command):
                buf.append(command[i + 1])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif (
            not in_single
            and not in_double
            and (command.startswith("&&", i) or command.startswith("||", i))
        ):
            parts.append("".join(buf))
            buf = []
            i += 2
            continue
        elif not in_single and not in_double and _splits_command(ch, buf):
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _effective_argv(argv: list[str]) -> list[str]:
    index = 0
    while index < len(argv) and _is_assignment(argv[index]):
        index += 1
    while index < len(argv):
        word = argv[index].rsplit("/", 1)[-1]
        if word not in _WRAPPERS:
            return argv[index:]
        cursor = index + 1
        while cursor < len(argv) and (argv[cursor].startswith("-") or _is_assignment(argv[cursor])):
            cursor += 1
        if cursor >= len(argv):
            return argv[index:]
        index = cursor
    return []


def _args_write(name: str, argv: list[str]) -> bool:
    if name == "find":
        return any(arg in _FIND_WRITE for arg in argv[1:])
    if name == "sort":
        return any(_sort_writes(arg) for arg in argv[1:])
    return False


def _sort_writes(arg: str) -> bool:
    if arg in {"-o", "--output"} or arg.startswith("--output="):
        return True
    return arg.startswith("-o") and not arg.startswith("--") and len(arg) > 2


def _is_assignment(word: str) -> bool:
    name, sep, _value = word.partition("=")
    return bool(sep) and name.isidentifier()
