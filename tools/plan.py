"""The contract layer: plan, verify, apply.

A mutating tool never writes. It returns a plan: mutations resolved against a
source plus the hash of that source. apply() recomputes the plan on the current
source and refuses unless it reproduces the recorded mutations exactly, so a
plan made against one file can never land on another. verify() grades the
would-be result through a ladder of gates and says what each gate does not
certify.

Design contract: hash-locked plans, fail-closed preconditions, atomic apply/revert.

Edits are surgical: only the mutated attribute is rewritten, byte offsets come
from expat, so a 9 MB import file keeps every byte it had. ElementTree round
trips reformat the whole document, which is why this does not use it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import xml.parsers.expat as expat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

try:
    import fcntl as _fcntl
except ImportError:  # Windows
    _fcntl = None  # type: ignore[assignment]
try:
    import msvcrt as _msvcrt
except ImportError:  # POSIX
    _msvcrt = None  # type: ignore[assignment]

import sys as _sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in _sys.path:
    _sys.path.insert(0, str(ROOT))
from fm27_editor_mcp import paths as _paths  # noqa: E402

PLANS_DIR = _paths.plans_dir()
LOCK_PATH = _paths.lock_path()

# Injected by the MCP registry, so this module imports nothing from the package.
_editor_state = None
_run_tests = None


def configure(editor_state=None, run_tests=None):
    """Wire the editor-side probes in. Called once by the registry."""
    global _editor_state, _run_tests
    if editor_state is not None:
        _editor_state = editor_state
    if run_tests is not None:
        _run_tests = run_tests


# --- hashing -------------------------------------------------------------

def sha(text):
    if isinstance(text, str):
        text = text.encode("utf-8")
    return hashlib.sha256(text).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- the app lock (C4) ---------------------------------------------------

def _try_lock(handle) -> None:
    if _fcntl is not None:
        _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    elif _msvcrt is not None:
        handle.seek(0)
        try:
            _msvcrt.locking(handle.fileno(), _msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError from exc


def _unlock(handle) -> None:
    if _fcntl is not None:
        _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
    elif _msvcrt is not None:
        try:
            handle.seek(0)
            _msvcrt.locking(handle.fileno(), _msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextmanager
def editor_lock(timeout=120.0):
    """One editor-touching request at a time, across processes.

    The editor holds global state: one loaded database, one editor-data folder,
    one process that may already be running. Agents parallelize tool calls by
    default, so this cannot be left to discipline.
    """
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    handle = open(LOCK_PATH, "a+")
    deadline = time.time() + timeout
    try:
        while True:
            try:
                _try_lock(handle)
                break
            except BlockingIOError:
                if time.time() >= deadline:
                    raise TimeoutError(
                        "another editor request has held the lock for %ss; "
                        "nothing ran" % int(timeout))
                time.sleep(0.1)
        handle.seek(0)
        handle.truncate()
        handle.write("%d %s\n" % (os.getpid(), _now()))
        handle.flush()
        yield
    finally:
        try:
            _unlock(handle)
        finally:
            handle.close()


# --- preconditions (C3) --------------------------------------------------

def _in_editor_data(destination, state):
    """Is this a file the editor or the game will read back and save over?"""
    if destination is None:
        return False
    paths = (state or {}).get("paths") or {}
    target = Path(destination).resolve()
    for key in ("editor_data", "game_data"):
        root = paths.get(key)
        if not root:
            continue
        try:
            target.relative_to(Path(root).resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def preconditions(kind="rules", destination=None):
    """Probe the world and refuse when it will not answer.

    A probe that cannot be answered is not a pass. Every `unknown` below fails
    the write, which is the whole point: the editor cannot tell us, so we do not
    act.

    The probe set comes from where the write lands, not from a label the caller
    passes. A write into the editor's own data folder while the editor is
    running can be overwritten the next time it saves, so that is refused; a
    write into a scratch directory needs no editor at all, and gating it would
    only teach the caller to lie about the kind to get past the gate.
    """
    state = {}
    try:
        if _editor_state is not None:
            state = _editor_state() or {}
    except Exception as exc:                      # noqa: BLE001 - probe failures are data
        state = {"error": "%s: %s" % (type(exc).__name__, exc)}

    running = state.get("editor_running")
    probes = {
        "editor_running": "yes" if running else ("no" if running is False else "unknown"),
        "test_mode_armed": state.get("test_mode_armed", "unknown"),
        "editor_exe_present": state.get("editor_exe_present", "unknown"),
        "data_dirs_present": state.get("data_dirs_present", "unknown"),
        "destination_in_editor_data": _in_editor_data(destination, state),
        "probe_error": state.get("error"),
    }

    reasons = []

    # Destination-derived, always evaluated. This is not an `elif` branch: a
    # caller must not be able to reach a different probe set by relabelling the
    # plan, which is how the previous version left a way past this check.
    if probes["destination_in_editor_data"]:
        if probes["editor_running"] == "yes":
            reasons.append(
                "the editor is running and this file is inside its data folder; "
                "it can overwrite this change the next time it saves. Close the "
                "editor, or write to a path outside the editor's data folder")
        elif probes["editor_running"] == "unknown":
            reasons.append(
                "this file is inside the editor's data folder and it cannot be "
                "told whether the editor is running")
        if probes["data_dirs_present"] == "no":
            reasons.append("the editor-data folder is missing")

    # Kind-derived, additive: these describe the operation, not the destination.
    if kind in ("test", "compile"):
        if probes["editor_running"] == "yes":
            reasons.append(
                "a running editor already holds the database; close it before "
                "the test harness launches its own instance")
        elif probes["editor_running"] == "unknown":
            reasons.append("cannot tell whether an editor instance is running")
        if probes["test_mode_armed"] == "no":
            reasons.append("headless test mode is not armed (set_test_mode)")
        if probes["editor_exe_present"] == "no":
            reasons.append("editor.exe is not at the configured path")
        if probes["data_dirs_present"] == "no":
            reasons.append("an editor-data folder is missing")
    elif kind == "sync":
        if probes["data_dirs_present"] == "no":
            reasons.append("the game's editor-data folder is missing")

    return {"ok": not reasons, "refused": reasons, "probes": probes, "kind": kind}


# --- XML index and surgical edits ---------------------------------------

class _Node:
    __slots__ = ("tag", "attrs", "start", "end", "children", "parent", "depth")

    def __init__(self, tag, attrs, start, parent, depth):
        self.tag = tag
        self.attrs = attrs
        self.start = start
        self.end = None
        self.children = []
        self.parent = parent
        self.depth = depth

    def child_count(self, tag):
        return sum(1 for c in self.children if c.tag == tag)


def _index(text):
    """Byte offsets for every element, so edits touch only what they change."""
    raw = text.encode("utf-8")
    root = _Node("#root", {}, 0, None, 0)
    stack = [root]
    parser = expat.ParserCreate()

    def start(tag, attrs):
        parent = stack[-1]
        node = _Node(tag, attrs, parser.CurrentByteIndex, parent, len(stack))
        parent.children.append(node)
        stack.append(node)

    def end(_tag):
        node = stack.pop()
        at = parser.CurrentByteIndex
        if at <= node.start:                       # self-closing: no separate end tag
            at = node.start
        close = raw.find(b">", at)
        node.end = (close + 1) if close != -1 else len(raw)

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.Parse(raw, True)
    root.end = len(raw)
    return raw, root


_XPATH_SEG = re.compile(
    r"^([A-Za-z_][\w.:-]*)"
    r"(?:\[\s*(?:@id\s*=\s*['\"]([^'\"]*)['\"]|(\d+))\s*\])?$")


def parse_path(path):
    """`./record[@id='rule_group']/unsigned[@id='nation']` -> segments."""
    segs = []
    for part in path.strip().lstrip("./").split("/"):
        if not part:
            continue
        m = _XPATH_SEG.match(part)
        if not m:
            raise ValueError(
                "cannot read path segment %r; use tag, tag[@id='x'] or tag[0]" % part)
        segs.append({
            "tag": m.group(1),
            "id": m.group(2),
            "idx": int(m.group(3)) if m.group(3) is not None else None,
        })
    return segs


def resolve(root, path):
    node = root
    for seg in parse_path(path):
        cands = [c for c in node.children
                 if c.tag == seg["tag"]
                 and (seg["id"] is None or c.attrs.get("id") == seg["id"])]
        if not cands:
            return None
        idx = seg["idx"] or 0
        if idx >= len(cands):
            return None
        node = cands[idx]
    return node


def _attr_span(raw, node, name):
    """(start, end) of an attribute's value bytes inside the opening tag."""
    open_end = raw.find(b">", node.start)
    header = raw[node.start:open_end + 1]
    pattern = re.compile(rb"(?:^|[\s])" + name.encode() + rb"\s*=\s*\"([^\"]*)\"")
    m = pattern.search(header)
    if not m:
        return None
    return node.start + m.start(1), node.start + m.end(1)


def _insert_offset(raw, parent):
    """Byte offset just before the parent's closing tag."""
    if parent.end is None:
        raise ValueError("unindexed parent")
    close = raw.rfind(b"</" + parent.tag.encode(), parent.start, parent.end)
    if close == -1:
        raise ValueError(
            "<%s> is written as an empty element; %r needs a child, so it cannot "
            "be inserted here" % (parent.tag, parent.tag))
    line_start = raw.rfind(b"\n", parent.start, close) + 1
    return line_start if line_start > parent.start else close


# --- schema resolution ---------------------------------------------------

def _schema():
    import fmf_tree
    return fmf_tree.load_tree()


def resolve_field(tree, field, container=None):
    """The declarations of `field`, optionally narrowed to one container."""
    import fmf_tree
    decls = fmf_tree.flatten(tree).get(field)
    if not decls:
        return []
    if container:
        wanted = container.strip().strip("/")
        narrowed = [d for d in decls
                    if d["path"] and (d["path"][0] == wanted
                                      or wanted in d["path"])]
        if narrowed:
            return narrowed
    return decls


def _tag_for(field_type, existing_tag=None):
    import fmf_tree
    if existing_tag:
        allowed = fmf_tree.TAG_TYPES.get(existing_tag)
        if allowed and field_type in allowed:
            return existing_tag
    for tag, types in fmf_tree.TAG_TYPES.items():
        if field_type in types:
            return tag
    return None


def _validate_value(decl, value):
    """Empty list means legal. Every refusal names what would be legal."""
    problems = []
    ftype = decl.get("type")
    if ftype == "boolean":
        if str(value).lower() not in ("true", "false"):
            problems.append("expected true or false, got %r" % (value,))
    elif ftype in ("integer", "cash", "real", "time", "multiple_enum",
                   "database_record_unique_id", "day_of_week", "month"):
        try:
            number = float(value)
        except (TypeError, ValueError):
            problems.append("expected a number, got %r" % (value,))
        else:
            low, high = decl.get("min"), decl.get("max")
            if low is not None and number < low:
                problems.append("%s is below the declared minimum %s" % (number, low))
            if high is not None and number > high:
                problems.append("%s is above the declared maximum %s" % (number, high))
    enum = decl.get("enum") or {}
    enum_tokens = decl.get("enum_tokens") or {}
    if (enum or enum_tokens) and not decl.get("enum_builtin"):
        allowed = set(enum_tokens.keys()) | set(enum.keys())
        for eid in list(enum_tokens.values()) + list(enum.values()):
            if eid is not None and eid >= 0:
                allowed.add(str(eid))
        if str(value) not in allowed:
            sample = ", ".join(sorted(enum_tokens or enum)[:8])
            problems.append("%r is not one of this field's values (%s%s)"
                            % (value, sample, ", ..." if len(enum_tokens or enum) > 8 else ""))
    return problems


def describe_field(field, container=None):
    """What the editor says a field is. Empty declarations means it is not one."""
    import field_dictionary
    tree = _schema()
    decls = resolve_field(tree, field, container)
    if not decls:
        return {"field": field, "found": False,
                "note": "no such field in the authoring schema"}
    return {
        "field": field,
        "found": True,
        "declarations": [field_dictionary.describe(d) for d in decls],
        "appears_in": sorted({d["path"][0] for d in decls if d["path"]}),
    }


# --- ops -> mutations ----------------------------------------------------

def _mutation_for(op, raw, root):
    action = op.get("action", "set")
    path = op.get("xpath") or op.get("path")
    if not path:
        raise ValueError("an op needs an 'xpath'")
    field = op.get("field") or _field_from_path(path)
    node = resolve(root, path)
    value = op.get("value")

    if action == "insert":
        parent_path = op.get("xpath") or op.get("parent")
        parent = resolve(root, parent_path)
        if parent is None:
            raise ValueError("no element at %r to insert into" % parent_path)
        field = op.get("field")
        if not field and not op.get("tag"):
            raise ValueError(
                "an insert needs 'field' (a leaf) or 'tag' (a container such as "
                "a list's <record>)")
        return {
            "action": "insert",
            "xpath": parent_path,
            "field": field,
            "from": None,
            "to": value,
            "offset": _insert_offset(raw, parent),
            "tag": op.get("tag") or _tag_for(op.get("type") or _declared_type(field, op)),
        }

    if node is None:
        raise ValueError(
            "no element at %r. Use action='insert' to create it." % path)

    node_id = node.attrs.get("id")
    if field and node_id and field != node_id:
        raise ValueError(
            "the path addresses %r but the op names field %r; refusing to edit "
            "one field while calling it another" % (node_id, field))

    span = _attr_span(raw, node, "value")
    current = raw[span[0]:span[1]].decode("utf-8") if span else None

    if action == "delete":
        return {"action": "delete", "xpath": path, "field": field,
                "from": current, "to": None,
                "offset": node.start, "span_end": node.end}

    if action != "set":
        raise ValueError("unknown action %r; use set, insert or delete" % action)

    return {"action": "set", "xpath": path, "field": field,
            "from": current, "to": value,
            "span": list(span) if span else None,
            "tag": node.tag}


def _field_from_path(path):
    m = re.search(r"\[@id=['\"]([^'\"]+)['\"]\]", path.strip().split("/")[-1])
    if m:
        return m.group(1)
    return None


def _declared_type(field, op):
    if op.get("type"):
        return op["type"]
    decls = resolve_field(_schema(), field, op.get("container")) if field else []
    return decls[0]["type"] if decls else None


def apply_ops(text, ops):
    """Recompute the mutations for `ops` against `text`. Writes nothing."""
    raw, root = _index(text)
    out = bytearray(raw)
    mutations = []
    # Right to left, so earlier offsets stay valid.
    edits = [_mutation_for(op, raw, root) for op in ops]
    for mut in sorted(edits, key=lambda m: m.get("offset", 0), reverse=True):
        if mut["action"] == "insert":
            if mut.get("field"):
                piece = '<%s id="%s" value="%s"/>\n' % (
                    mut["tag"] or "string", mut["field"],
                    escape(str(mut["to"]), {'"': "&quot;"}))
            else:
                piece = "<%s/>\n" % (mut["tag"] or "record")
            at = mut["offset"]
            indent = b""
            line_start = raw.rfind(b"\n", 0, at) + 1
            indent = re.match(rb"[ \t]*", raw[line_start:at]).group(0)
            out[at:at] = indent + piece.encode("utf-8")
        elif mut["action"] == "delete":
            out[mut["offset"]:mut["span_end"]] = b""
        else:
            span = mut["span"]
            if span:
                out[span[0]:span[1]] = escape(
                    str(mut["to"]), {'"': "&quot;"}).encode("utf-8")
            else:
                raise ValueError(
                    "element at %r has no value attribute to set" % mut["xpath"])
        mutations.append({k: v for k, v in mut.items()
                          if k in ("action", "xpath", "field", "from", "to", "tag")})
    return bytes(out).decode("utf-8"), list(reversed(mutations))


# --- plans ---------------------------------------------------------------

def _plans_dir():
    PLANS_DIR.mkdir(parents=True, exist_ok=True)
    return PLANS_DIR


MAGIC_PREFIXES = (b"\x02\x01afe.", b"\x02\x01fmf.")


def _read_source(source):
    if source["type"] == "text":
        raw = source["text"].encode("utf-8")
    else:
        path = Path(source["path"])
        if not path.exists():
            raise FileNotFoundError("source not found: %s" % path)
        raw = path.read_bytes()

    if raw.startswith(MAGIC_PREFIXES) or raw[:4] == b"PK\x03\x04":
        raise ValueError(
            "this is a compiled .fmf container, not XML. Use tools/fmf_codec.py "
            "to inspect, unpack, or repack .fmf files; plan edits target XML.")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            "the source is not UTF-8 text (%s); refusing to read it with "
            "replacement characters, which would write corruption back" % exc)


def _gate1(text):
    """Schema gate: invented ids, wrong element, range, enum, dependency, db_changes."""
    import fmf_tree
    import tempfile
    tree = _schema()
    fd, tmp = tempfile.mkstemp(suffix=".xml", dir=str(_plans_dir()))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        result = fmf_tree.check_file(Path(tmp), tree)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    # Keep full untruncated lists so _gate1_delta never misses an introduced fault
    # behind a pre-existing [:20] slice.
    return {
        "ok": result["ok"],
        "unknown_ids": result["unknown_ids"],
        "wrong_tag": result["wrong_tag"],
        "range_errors": result["range_errors"],
        "enum_used_as_id": result["enum_used_as_id"],
        "enum_errors": result.get("enum_errors", []),
        "dep_errors": result.get("dep_errors", []),
        "db_change_errors": result.get("db_change_errors", []),
        "certifies": [
            "every id exists in live format.fmf (or db_changes schema)",
            "each value uses an element its declared type allows",
            "numeric values sit inside the declared range",
            "resolved enum values match the field's legal tokens/ids",
            "sibling fields do not violate explicit mutual-exclusion dependencies",
        ],
        "does_not_certify": [
            "that the editor accepts the document",
            "that the competition plays",
            "that the game does what the value meant",
        ],
    }


def _gate1_sets(verdict):
    """Hashable view of a gate1 verdict, for comparing two documents."""

    def keyed(items):
        out = set()
        for item in items:
            if isinstance(item, dict):
                out.add((
                    item.get("id") or item.get("field"),
                    item.get("tag") or item.get("table"),
                    item.get("value"),
                    item.get("min"),
                    item.get("max"),
                    item.get("conflicts_with"),
                    tuple(sorted(item.get("labels") or [])),
                    tuple(sorted(item.get("types") or [])),
                ))
            else:
                out.add((item,))
        return out

    return {
        "unknown_ids": keyed(verdict.get("unknown_ids") or []),
        "wrong_tag": keyed(verdict.get("wrong_tag") or []),
        "range_errors": keyed(verdict.get("range_errors") or []),
        "enum_used_as_id": keyed(verdict.get("enum_used_as_id") or []),
        "enum_errors": keyed(verdict.get("enum_errors") or []),
        "dep_errors": keyed(verdict.get("dep_errors") or []),
        "db_change_errors": keyed(verdict.get("db_change_errors") or []),
    }


def _gate1_delta(before_verdict, after_verdict):
    """What the edit introduced. Pre-existing faults are not the edit's fault.

    A legacy file with known invented ids must still be editable; what apply
    refuses is making it worse.
    """
    before = _gate1_sets(before_verdict)
    after = _gate1_sets(after_verdict)
    introduced = {name: sorted(after[name] - before[name]) for name in before}
    introduced["ok"] = not any(introduced.values())
    return introduced


def _trim_gate1_display(verdict):
    """Keep saved plan JSON compact while preserving exact counts."""
    trimmed = dict(verdict)
    for key in ("unknown_ids", "wrong_tag", "range_errors", "enum_used_as_id",
                "enum_errors", "dep_errors", "db_change_errors"):
        vals = verdict.get(key) or []
        if len(vals) > 20:
            trimmed[key] = vals[:20]
            trimmed[key + "_total"] = len(vals)
    return trimmed


def create_plan(kind, source, ops, notes=None):
    """Resolve `ops` against `source` and record the plan. Writes nothing."""
    text = _read_source(source)
    new_text, mutations = apply_ops(text, ops)

    warnings = []
    for op, mut in zip(ops, mutations):
        field = mut.get("field")
        if not field or mut.get("action") == "delete":
            continue
        decls = resolve_field(_schema(), field, op.get("container"))
        if decls:
            # A field may appear in multiple containers; only warn if NO matching
            # declaration accepts the value.
            per_decl = [_validate_value(decl, mut["to"]) for decl in decls]
            if all(per_decl):
                warnings.extend("%s: %s" % (field, p) for p in per_decl[0])
        else:
            warnings.append(
                "%s is not a field in the authoring schema; the editor will "
                "ignore it" % field)

    baseline = _gate1(text)
    result_gate = _gate1(new_text)
    delta = _gate1_delta(baseline, result_gate)
    source_id = source["path"] if source.get("type") == "path" else "inline"
    plan = {
        "plan_id": "p-" + sha(json.dumps([kind, source_id, sha(text), mutations],
                                         sort_keys=True))[:12],
        "kind": kind,
        "created": _now(),
        "source": source if source["type"] == "text"
                  else {"type": "path", "path": source["path"]},
        "source_sha256": sha(text),
        "ops": ops,
        "mutations": mutations,
        "warnings": warnings,
        "notes": notes or [],
        "result_sha256": sha(new_text),
        "gate1": _trim_gate1_display(result_gate),
        "gate1_introduced": delta,
        "gate1_baseline_ok": baseline["ok"],
    }
    if source["type"] == "text":
        plan["source"] = {"type": "text", "text": text}
    path = _plans_dir() / (plan["plan_id"] + ".json")
    path.write_text(json.dumps(plan, indent=1), encoding="utf-8")
    plan["plan_path"] = str(path)
    return plan


def load_plan(plan_id):
    path = _plans_dir() / (plan_id + ".json")
    if not path.exists():
        raise FileNotFoundError("no plan %r; make one with data_set first" % plan_id)
    return json.loads(path.read_text(encoding="utf-8"))


def _digest(mutations):
    return [{"action": m["action"], "xpath": m["xpath"], "field": m.get("field"),
             "from": m.get("from"), "to": m.get("to")} for m in mutations]


def _fingerprint(path):
    """Enough of a file's identity to notice it moved under us."""
    try:
        st = Path(path).stat()
        return (st.st_size, st.st_mtime_ns, st.st_ino)
    except OSError:
        return None


BACKUPS_DIR = _paths.backups_dir()
JOURNAL = _paths.journal_path()


def _applied_record_path(plan_id):
    return _plans_dir() / (plan_id + ".applied.json")


def _keep_pre_image(plan_id, text):
    """The bytes an apply is about to replace, so the apply can be undone."""
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    path = BACKUPS_DIR / (plan_id + ".pre")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    return path


def _fsync_dir(path):
    """Make a rename durable, not just the bytes it points at."""
    try:
        fd = os.open(str(Path(path)), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_record(record, durable=True):
    """Record an apply, atomically and on disk, before anything relies on it."""
    path = _applied_record_path(record["plan_id"])
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=1, sort_keys=True)
        fh.flush()
        if durable:
            os.fsync(fh.fileno())
    os.replace(tmp, path)
    if durable:
        _fsync_dir(path.parent)


def _append_journal(record):
    with open(JOURNAL, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _record_apply(record):
    _append_journal(record)
    _write_record(record)


def applied_plans(limit=50):
    """What has actually been written, newest last. The audit trail."""
    if not JOURNAL.exists():
        return []
    lines = JOURNAL.read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines[-int(limit):]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def revert_plan(plan_id):
    """Put the bytes back that this plan replaced.

    Refuses if the file changed since the apply: reverting would then discard
    someone else's edit, which is the same failure the forward path prevents.
    """
    record_path = _applied_record_path(plan_id)
    if not record_path.exists():
        return {"reverted": False,
                "refused": "no record of %r being applied; nothing to undo"
                           % plan_id}
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if not record.get("written"):
        return {"reverted": False,
                "refused": "that plan was never written to a file"}

    destination = Path(record["written"])
    pre = Path(record["pre_backup"]) if record.get("pre_backup") else None
    if pre is None or not pre.exists():
        return {"reverted": False,
                "refused": "the pre-image for %r is gone; revert by hand" % plan_id}
    if not destination.exists():
        return {"reverted": False,
                "refused": "%s no longer exists" % destination}

    current = destination.read_bytes()
    state = record.get("state", "committed")
    if state == "pending":
        # A crash landed between the intent record and the commit record. Read
        # the file to find out which side of the replace it stopped on.
        if sha(current) == record["pre_sha256"]:
            return {"reverted": False,
                    "refused": "that apply never landed: %s still holds the bytes "
                               "it started with. Nothing to undo." % destination}
        if sha(current) != record["result_sha256"]:
            return {"reverted": False,
                    "refused": "%s changed after the interrupted apply (sha256 %s); "
                               "reverting would discard those changes"
                               % (destination, sha(current)[:12])}

    if sha(current) != record["result_sha256"]:
        return {"reverted": False,
                "refused": "%s changed after this plan was applied (sha256 %s, "
                           "expected %s); reverting would discard those changes"
                           % (destination, sha(current)[:12],
                              record["result_sha256"][:12])}

    with editor_lock():
        if _fingerprint(destination) is None:
            return {"reverted": False, "refused": "%s vanished" % destination}
        held = destination.read_bytes()
        if sha(held) != record["result_sha256"]:
            return {"reverted": False,
                    "refused": "the file changed while the revert was starting"}
        tmp = destination.with_suffix(destination.suffix + ".tmp")
        with open(tmp, "wb") as fh:
            fh.write(pre.read_bytes())
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, destination)

    return {"reverted": True, "written": str(destination),
            "restored_sha256": sha(pre.read_bytes()),
            "reverted_plan": plan_id}


def apply_plan(plan_id, out_path=None, force=False):
    """Recompute the plan on the current source and land it, or refuse.

    Refuses when the source hash moved, a mutation's `from` no longer holds, the
    edit would introduce schema faults, a precondition will not answer, the
    destination already holds a different document, or the source moved between
    the check and the write.

    `force` relaxes the schema-regression gate only. It never relaxes the source
    hash, the per-mutation `from` check, a precondition, or the destination
    guard: those are the guarantees that make a plan safe to hand a model, and a
    flag that could switch them off would make all of them optional.

    Every successful apply keeps the bytes it replaced, so revert_plan can undo
    it, and appends a line to the applied journal.
    """
    try:
        plan = load_plan(plan_id)
    except FileNotFoundError as exc:
        return {"applied": False, "refused": str(exc)}
    except (ValueError, OSError) as exc:
        return {"applied": False,
                "refused": "the plan file is unreadable: %s" % exc}

    missing = [key for key in ("plan_id", "kind", "source", "source_sha256",
                               "ops", "mutations") if key not in plan]
    if missing:
        return {"applied": False,
                "refused": "the plan file is not a plan (missing %s); make a new "
                           "one with data_set" % ", ".join(missing)}

    try:
        with editor_lock():
            return _apply_locked(plan, out_path, force)
    except TimeoutError as exc:
        return {"applied": False, "refused": str(exc)}
    except (ValueError, OSError) as exc:
        return {"applied": False, "refused": str(exc)}


def _apply_locked(plan, out_path, force):
    source_path = (Path(plan["source"]["path"])
                   if plan["source"]["type"] == "path" else None)
    before = _fingerprint(source_path) if source_path else None

    text = _read_source(plan["source"])
    if sha(text) != plan["source_sha256"]:
        return {"applied": False,
                "refused": "the source changed since this plan was made "
                           "(sha256 %s, plan expected %s); make a new plan"
                           % (sha(text)[:12], plan["source_sha256"][:12])}

    new_text, mutations = apply_ops(text, plan["ops"])
    expected, actual = _digest(plan["mutations"]), _digest(mutations)
    if expected != actual:
        drift = next((i for i, (a, b) in enumerate(zip(expected, actual)) if a != b),
                     min(len(expected), len(actual)))
        return {"applied": False,
                "refused": "nothing was written: mutation %d no longer holds. "
                           "Planned %r, found %r. Make a new plan."
                           % (drift,
                              expected[drift] if drift < len(expected) else None,
                              actual[drift] if drift < len(actual) else None)}

    gate = _gate1(new_text)
    introduced = _gate1_delta(_gate1(text), gate)
    if not introduced["ok"] and not force:
        return {"applied": False,
                "refused": "the edit introduces schema faults; nothing written",
                "introduced": {k: v for k, v in introduced.items() if k != "ok" and v},
                "gate1": gate}

    destination = Path(out_path) if out_path else source_path
    pre = preconditions(plan["kind"], destination=destination)

    # A plan binds to one document, and the pre-image and audit record are keyed
    # by plan alone. Landing the same plan on a second destination would
    # overwrite the record of the first and leave that write with no revert path,
    # so the second destination is refused instead.
    record_path = _applied_record_path(plan["plan_id"])
    if destination is not None and record_path.exists():
        previous = json.loads(record_path.read_text(encoding="utf-8"))
        landed = previous.get("written")
        if landed and Path(landed).resolve() != destination.resolve():
            return {"applied": False,
                    "refused": "this plan already landed on %s; a plan binds to "
                               "one document, so make a new plan for %s rather "
                               "than applying this one twice"
                               % (landed, destination)}

    if destination is not None:
        wrote_to_something_else = (source_path is None
                                   or destination.resolve() != source_path.resolve())
        if wrote_to_something_else and destination.exists():
            # A plan is bound to one document. Writing its result over an
            # unrelated file would be the worst kind of success.
            held = destination.read_text(encoding="utf-8", errors="replace")
            if sha(held) != plan["source_sha256"]:
                return {"applied": False,
                        "refused": "%s already holds a different document "
                                   "(sha256 %s); a plan only writes to the file it "
                                   "was made from, or to a path that does not exist"
                                   % (destination, sha(held)[:12])}

    if pre["refused"]:
        return {"applied": False,
                "refused": "precondition will not answer: " + "; ".join(pre["refused"]),
                "probes": pre["probes"]}

    if before is not None and _fingerprint(source_path) != before:
        return {"applied": False,
                "refused": "the source changed while the edit was being written; "
                           "nothing was replaced. Make a new plan."}

    written = None
    changed = sha(new_text) != plan["source_sha256"]
    if destination is not None and changed:
        # Write-ahead: keep the pre-image, then record the intent durably, then
        # replace. A crash after the replace but before the commit record would
        # otherwise leave a mutated file with nothing to undo it from.
        pre_image = _keep_pre_image(plan["plan_id"], text)
        record = {
            "plan_id": plan["plan_id"],
            "at": _now(),
            "written": str(destination),
            "source": str(source_path) if source_path else "inline",
            "pre_sha256": plan["source_sha256"],
            "result_sha256": sha(new_text),
            "pre_backup": str(pre_image),
            "mutations": len(mutations),
            "state": "pending",
        }
        _write_record(record)

        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp = destination.with_suffix(destination.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(new_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, destination)
        _fsync_dir(destination.parent)

        record["state"] = "committed"
        _record_apply(record)
        written = str(destination)

    return {"applied": True, "written": written, "changed": changed,
            "mutations": mutations,
            "result_sha256": sha(new_text),
            "gate1": gate,
            "gate1_introduced": {k: v for k, v in introduced.items()
                                 if k != "ok" and v},
            "gate1_blocks_apply": not introduced["ok"] and not force,
            "note": ("this edit changed a file on disk. It is not in the game yet: "
                     "the editor still has to compile it into a .fmf and "
                     "sync_to_game has to copy it across."
                     if written else
                     "nothing was written; the edited document is in xml because "
                     "no destination was given."),
            "probes": pre["probes"],
            "revert_with": plan["plan_id"] if written else None,
            "xml": None if written else new_text}


# --- the verifier ladder (C7) -------------------------------------------

GATES = {
    1: "schema",
    2: "rules test",
    3: "test competitions",
    4: "season sim",
}


def verify_plan(plan_id, gates=None, scn_path=None, leagues="", seasons=1,
                seed=42, timeout=900):
    """Grade the would-be result. Each gate says what it does not certify."""
    plan = load_plan(plan_id)
    wanted = gates or [1]
    text = _read_source(plan["source"])
    drifted = sha(text) != plan["source_sha256"]
    result_text = text if drifted else apply_ops(text, plan["ops"])[0]

    out = {"plan_id": plan_id, "gates": {}, "source_drifted": drifted,
           "ok": True}

    for gate in wanted:
        name = GATES.get(gate)
        if name is None:
            out["gates"][gate] = {"ran": False, "reason": "no such gate"}
            out["ok"] = False
            continue
        if gate == 1:
            verdict = _gate1(result_text)
            verdict["ran"] = True
            verdict["gate"] = name
            baseline = _gate1(text)
            introduced = _gate1_delta(baseline, verdict)
            verdict["introduced"] = {k: v for k, v in introduced.items()
                                     if k != "ok" and v}
            verdict["pre_existing_clean"] = baseline["ok"]
            # Grade what the edit does, not what the file already carried: a
            # legacy file has faults of its own and apply would still write it,
            # so an absolute verdict here would contradict the apply decision.
            if drifted:
                verdict["decision"] = "unknown"
                verdict["note"] = ("the source changed since this plan was made, so "
                                  "what the edit introduces cannot be graded")
            else:
                verdict["decision"] = "pass" if introduced["ok"] else "fail"
                verdict["note"] = (
                    "the edit introduces no schema faults"
                    + ("" if baseline["ok"] else
                       "; the file already carried some, which is why this can pass "
                       "while ok above is false"))
            verdict["ok"] = not drifted and introduced["ok"]
        else:
            verdict = _editor_gate(gate, name, plan, scn_path, leagues,
                                   seasons, seed, timeout)
        if not verdict.get("passed", verdict.get("ok")):
            out["ok"] = False
        out["gates"][gate] = verdict
    return out


def _editor_gate(gate, name, plan, scn_path, leagues, seasons, seed, timeout):
    return {
        "gate": name,
        "ran": False,
        "passed": False,
        "reason": (
            "stock CLI runs base DB 2700_fm only and cannot verify custom artifact"
        ),
    }
