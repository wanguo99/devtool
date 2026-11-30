"""Read-only annotation of directly configured rsync client commands."""
from pathlib import Path
import re


# Identify operands without copying option arguments (e.g. password files or
# remote shell commands) into history. Unknown option syntax loses path labels,
# not the task label or measured counters.
VALUE_OPTIONS = frozenset("""
    address backup-dir block-size bwlimit checksum-choice checksum-seed chown
    chmod compare-dest compress-choice compress-level compress-threads
    contimeout copy-as copy-dest debug early-input exclude exclude-from
    files-from filter groupmap iconv include include-from info link-dest
    log-file log-file-format max-alloc max-delete max-size min-size
    modify-window out-format outbuf partial-dir password-file port protocol
    read-batch remote-option rsh rsync-path skip-compress sockopts stderr
    stop-after stop-at suffix temp-dir timeout usermap write-batch only-write-batch
    cc zc zl zt
""".split())
FLAG_OPTIONS = frozenset("""
    archive recursive relative links copy-links copy-unsafe-links safe-links
    copy-dirlinks keep-dirlinks hard-links perms executability acls xattrs owner
    group devices specials times atimes crtimes omit-dir-times omit-link-times
    super fake-super sparse preallocate dry-run whole-file one-file-system
    existing ignore-existing ignore-non-existing remove-source-files del
    delete delete-before delete-during delete-delay delete-after delete-excluded
    ignore-missing-args delete-missing-args ignore-errors force partial
    delay-updates prune-empty-dirs numeric-ids ignore-times size-only fuzzy
    compress cvs-exclude from0 old-args protect-args secluded-args blocking-io
    stats human-readable progress itemize-changes 8-bit-output ipv4 ipv6
    verbose quiet checksum update inplace append append-verify dirs mkpath
    inc-recursive i-r no-motd fsync list-only
""".split())
SHORT_VALUES = frozenset("BeTfM@")
SHORT_FLAGS = frozenset("vqcarRbudlLkKHpogDEtUNOJSnWxImyzCF0si8P46hAX")


def operands(argv):
    items = []
    dry_run = False
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg == "--":
            return [*items, *argv[index + 1:]], index, dry_run
        if arg.startswith("--"):
            name, equals, _ = arg[2:].partition("=")
            if name in ("dry-run", "no-dry-run"):
                dry_run = name == "dry-run"
            if not equals and name in VALUE_OPTIONS:
                index += 1
            elif not equals and name not in FLAG_OPTIONS and not name.startswith("no-"):
                return None, 1, dry_run
        elif arg.startswith("-") and arg != "-":
            for offset, char in enumerate(arg[1:], 1):
                if char in SHORT_VALUES:
                    if offset == len(arg) - 1:
                        index += 1
                    break
                if char not in SHORT_FLAGS:
                    return None, 1, dry_run
                if char == "n":
                    dry_run = True
        else:
            items.append(arg)
        index += 1
    return items, len(argv), dry_run


def endpoint(value):
    # Passwords do not belong in argv; nevertheless do not retain URL userinfo.
    return re.sub(r"^(rsync://)[^/]*@", r"\1", value, flags=re.I)


def is_remote(value):
    return value.startswith("rsync://") or ":" in value.split("/", 1)[0]


def prepare_rsync(argv):
    """Return (argv, transfer metadata) without executing or inspecting files."""
    if Path(argv[0]).name != "rsync":
        return argv, {}
    if len(argv) == 1 or argv[1:] == ("-h",):
        return argv, {}
    options = argv[1:argv.index("--")] if "--" in argv else argv[1:]
    if any(arg in ("--help", "--version", "-V", "--daemon", "--server", "--sender") for arg in options):
        return argv, {}
    paths, insertion, dry_run = operands(argv)
    if paths is not None and len(paths) < 2:
        return argv, {}
    info = {"kind": "rsync", "dry_run": dry_run if paths is not None else None}
    if paths is not None:
        info.update(sources=[endpoint(path) for path in paths[:-1]],
                    destination=endpoint(paths[-1]),
                    direction=("receive" if is_remote(paths[0]) else
                               "send" if is_remote(paths[-1]) else "local"))
    # Place these after user formatting options and before an explicit --.
    # For unfamiliar option syntax, prepend them rather than guess operands.
    return (*argv[:insertion], "--stats", "--no-human-readable", *argv[insertion:]), info
