"""Tool Registry
---------------
The MCP surface. Every tool here is thin: the pipe (data_get/data_set), the
contract (plan_apply/plan_verify) and the index (schema_find/schema_node/
schema_tree) carry the weight, so adding a feature rarely means adding a tool.

Design contract: plan-before-apply, fail-closed preconditions, explicit gate claims.
"""

from . import fm_tools
from . import paths as _paths

_TOOLS = {}


def register_tool(name, description, input_schema):
    """Decorator that registers a tool handler function."""
    def decorator(fn):
        _TOOLS[name] = {
            "name": name,
            "description": description,
            "inputSchema": input_schema,
            "handler": fn,
        }
        return fn
    return decorator


def get_all_tools():
    """Return tool descriptors (without handler) for MCP tools/list."""
    return [
        {"name": s["name"], "description": s["description"],
         "inputSchema": s["inputSchema"]}
        for s in _TOOLS.values()
    ]


def get_handler(name):
    """Return the handler function for a tool name, or None."""
    spec = _TOOLS.get(name)
    return spec["handler"] if spec else None


def _plan():
    """The contract module, with the editor-side probes wired in."""
    import plan
    plan.configure(editor_state=fm_tools.editor_state,
                   run_tests=fm_tools.run_tests)
    return plan


# --- the world ----------------------------------------------------------

@register_tool(
    "rebase_xml",
    "Rebase a rules XML's version stamps to FM27 (verf 27.0.0 / orvs svvs 2700). "
    "An export from another version will not import until its stamps match. "
    "Returns the rebased XML; the original is untouched.",
    {"type": "object", "properties": {"xml_text": {"type": "string"}},
     "required": ["xml_text"]})
def rebase_xml(xml_text: str) -> str:
    return fm_tools.rebase_xml(xml_text)


@register_tool(
    "env_status",
    "Everything a write depends on: whether the editor is running, whether "
    "headless test mode is armed, whether editor.exe and both editor-data "
    "folders exist, the configured paths, and the current schema-gate state of "
    "the plan lock. Call this before a compile or a test: those refuse when any "
    "of it is unknown, and this says which part was unknown.",
    {"type": "object", "properties": {}})
def env_status() -> dict:
    plan = _plan()
    state = fm_tools.editor_state()
    out = {"state": state}
    for kind in ("rules", "test", "sync"):
        out[kind] = plan.preconditions(kind)
    return out


@register_tool(
    "list_editor_data",
    "List .fmf files in the editor's editor-data folder, the game's editor-data "
    "folder, or both, with sizes. The editor saves to its own folder; the game "
    "reads only from its own, so a file only appears in-game after sync_to_game.",
    {"type": "object", "properties": {
        "which": {"type": "string",
                  "enum": ["editor", "game", "both"],
                  "default": "both"}}})
def list_editor_data(which: str = "both") -> list:
    return fm_tools.list_editor_data(which)


# --- discovery: the index, not a fixed list (C8) ------------------------

@register_tool(
    "schema_find",
    "Search the editor's own schema for a term. Returns hits tagged by kind: "
    "'field' (may be written as an id), 'enum_value' (belongs in a value, never "
    "an id), 'container' (a record/table section), 'table' or 'column' (a "
    "database table). Searching only labels hides fields and searching only "
    "names hides the enum value you actually wanted, so every hit says which it "
    "is. This is the lookup to use before writing any id. Hits are capped by "
    "limit and the count field reports how many matched, so a full page means "
    "there are more: an id that is not in the page may still exist, and "
    "narrowing the term is the way to be sure.",
    {"type": "object", "properties": {
        "term": {"type": "string"},
        "kinds": {"type": "array", "items": {
            "type": "string",
            "enum": ["field", "enum_value", "container", "table", "column"]}},
        "limit": {"type": "integer", "default": 25}},
     "required": ["term"]})
def schema_find(term: str, kinds: list | None = None, limit: int = 25) -> dict:
    import field_dictionary
    import fmf_tree
    import schema_cache

    tree = fmf_tree.load_tree()
    wanted = set(kinds or ["field", "enum_value", "container", "table", "column"])
    hits = []

    if {"field", "enum_value"} & wanted:
        for hit in field_dictionary.resolve(term, tree, int(limit) * 2):
            if hit.get("kind") in wanted:
                hits.append(hit)

    if "container" in wanted:
        low = term.lower()
        for container in tree["containers"]:
            name = container["name"]
            label = container.get("label") or ""
            if low in name.lower() or low in label.lower():
                hits.append({"kind": "container", "name": name, "label": label,
                             "type": container.get("type")})

    if {"table", "column"} & wanted:
        for hit in schema_cache.search(term, int(limit) * 2):
            if hit.get("kind") in wanted or not hit.get("kind"):
                hits.append(hit)

    return {"term": term, "count": len(hits), "hits": hits[:int(limit)],
            "reminder": "only a 'field' may be written as an id; an "
                        "'enum_value' belongs in a value attribute"}


@register_tool(
    "schema_node",
    "Describe one node of the editor's schema. Accepts a container name (natn, "
    "trrl), a field id (number_rounds), or a table.column (city.Cnam). Returns "
    "its type, range, default, permitted values with labels, the editor's own "
    "label and tooltip, and the dependency gates that decide when it is legal at "
    "all. Pass container= to disambiguate a field id declared in several places. "
    "Every answer carries found. A ref that matches nothing returns found false and "
    "kind unknown rather than a node, so an empty answer means the name is wrong, "
    "not that the thing exists with no attributes. Run schema_find on a miss.",
    {"type": "object", "properties": {
        "ref": {"type": "string"},
        "container": {"type": "string", "default": ""},
        "depth": {"type": "integer", "default": 1}},
     "required": ["ref"]})
def schema_node(ref: str, container: str = "", depth: int = 1) -> dict:
    import field_dictionary
    import fmf_tree
    import plan as _contract

    tree = fmf_tree.load_tree()

    for cand in tree["containers"]:
        if cand["name"] == ref or (cand.get("label") or "") == ref:
            return {"kind": "container", "found": True,
                    "container": field_dictionary.container_dictionary(
                        cand["name"], tree)}

    described = _contract.describe_field(ref, container or None)
    if described["found"]:
        described["kind"] = "field"
        return described

    import schema_cache
    fallback = schema_cache.describe(ref)
    if not fallback:
        # Return a miss, not an empty node: a model that reads {"kind": "table"}
        # back for a mistyped id will treat the table as existing and write a
        # reference to it.
        return {"kind": "unknown", "found": False, "ref": ref,
                "message": "%r is not a container, a field id or a table.column in "
                           "the authoring tree or the database index. That is a miss, "
                           "not an empty node: nothing here says it exists. Try "
                           "schema_find with a fragment of the name." % ref}
    fallback["kind"] = "table"
    fallback["found"] = True
    return fallback


@register_tool(
    "schema_tree",
    "The real authoring tree under a root: containers, sections, fields, types, "
    "ranges, enums and dependency rules. root defaults to every container name. "
    "Use this to see how a section is actually structured before writing it, "
    "including shared field sets a section only points at. Cost grows fast with "
    "depth: depth 1 is a section's shape, depth 3 over a container holding lists "
    "is a very large answer, so start at 1 and go deeper only on one branch.",
    {"type": "object", "properties": {
        "root": {"type": "string", "default": ""},
        "depth": {"type": "integer", "default": 2}},
     })
def schema_tree(root: str = "", depth: int = 2) -> dict:
    import fmf_tree

    tree = fmf_tree.load_tree()
    if not root:
        return {"containers": [c["name"] for c in tree["containers"]],
                **fmf_tree.stats(tree)}

    for cand in tree["containers"]:
        if cand["name"] == root:
            return _trim(cand, int(depth))
    return {"error": "no container named %r" % root,
            "containers": [c["name"] for c in tree["containers"]]}


def _trim(node, depth):
    """Shallow copy of a schema node, capped at `depth` levels."""
    out = {k: v for k, v in node.items() if k != "children"}
    if depth <= 0:
        out["child_count"] = len(node.get("children") or [])
        return out
    out["children"] = [_trim(c, depth - 1) for c in (node.get("children") or [])]
    return out


# --- read ---------------------------------------------------------------

@register_tool(
    "data_get",
    "Read part of a document through the pipe. Give source (a path or inline "
    "text) and an xpath; returns the node's attributes and its children with "
    "ids and values, so you can see what is actually there rather than what you "
    "assume. depth caps the answer: 0 returns a child count per node, 1 returns "
    "children with their values, deeper multiplies the size. It reads only the "
    "subtree you name, so it is cheap next to loading the document.",
    {"type": "object", "properties": {
        "path": {"type": "string", "default": ""},
        "text": {"type": "string", "default": ""},
        "xpath": {"type": "string", "default": ""},
        "depth": {"type": "integer", "default": 2}},
     })
def data_get(path: str = "", text: str = "", xpath: str = "",
             depth: int = 2) -> dict:
    import plan as _contract

    source = {"type": "path", "path": path} if path else {"type": "text", "text": text}
    if not path and not text:
        return {"error": "give either path or text"}
    body = _contract._read_source(source)
    raw, root = _contract._index(body)
    node = _contract.resolve(root, xpath) if xpath else root
    if node is None:
        return {"error": "no element at %r" % xpath,
                "hint": "call data_get without xpath to list the roots"}
    return {"xpath": xpath or "/", "sha256": _contract.sha(body),
            "node": _describe_node(node, int(depth))}


def _describe_node(node, depth):
    out = {"tag": node.tag, "id": node.attrs.get("id"),
           "value": node.attrs.get("value")}
    out = {k: v for k, v in out.items() if v is not None}
    if node.attrs.get("comment"):
        out["comment"] = node.attrs["comment"]
    if depth <= 0:
        out["child_count"] = len(node.children)
        return out
    out["children"] = [_describe_node(c, depth - 1) for c in node.children]
    return out


# --- write: plans only (C1) --------------------------------------------

@register_tool(
    "data_set",
    "Change a document by proposing a plan. Nothing is written: this returns a "
    "plan_id, every mutation with its before and after value, warnings for any "
    "field the schema does not know, and what the schema gate says the result "
    "would introduce. Show the user the mutations, then call plan_apply with the "
    "plan_id. Each op is an action (set/insert/delete), an xpath, a field id and "
    "a value; the field id is checked against the editor's schema and the value "
    "against its declared type, range and permitted values before a plan exists. "
    "To create a container such as a competition record, insert with tag='record' "
    "and no field, then fill it in a second plan: every op resolves against the "
    "document you pass in, not against the result of an earlier op.",
    {"type": "object", "properties": {
        "path": {"type": "string", "default": ""},
        "text": {"type": "string", "default": ""},
        "ops": {"type": "array", "items": {"type": "object"}}},
     "required": ["ops"]})
def data_set(ops: list, path: str = "", text: str = "") -> dict:
    plan = _plan()
    source = {"type": "path", "path": path} if path else {"type": "text", "text": text}
    if not path and not text:
        return {"error": "give either path or text"}
    made = plan.create_plan("rules", source, ops)
    return {"plan_id": made["plan_id"],
            "writes_nothing": True,
            "mutations": made["mutations"],
            "warnings": made["warnings"],
            "gate1": {"ok": made["gate1"]["ok"],
                      "introduced": {k: v for k, v in
                                     made["gate1_introduced"].items()
                                     if k != "ok" and v}},
            "next": "call plan_verify to grade it, then plan_apply %s" % made["plan_id"]}


@register_tool(
    "plan_apply",
    "Land a plan. Recomputes every mutation on the current source and refuses "
    "unless it reproduces the plan exactly, so a plan made against one file can "
    "never land on another and a plan cannot be applied twice. Also refuses if "
    "the edit would introduce schema faults, or if a precondition will not "
    "answer. Writes to the source path unless out_path is given, and that path "
    "must not already hold a different document: a plan only writes to the file "
    "it was made from, or to a path that does not exist yet. force=true relaxes "
    "the schema-fault gate only; the hash, the before-value checks, the "
    "preconditions and the destination guard stay enforced. The probe set comes "
    "from where the write lands: a file inside the editor's own data folder is "
    "refused while the editor runs, because it can save over the change, and that "
    "refusal cannot be sidestepped by any argument. Applied means the file on "
    "disk changed and nothing more: the editor still has to compile it into a "
    ".fmf (compile_runbook) and sync_to_game still has to copy "
    "it into the game's folder, so an applied plan is not a change in the game and "
    "should not be reported as one. Keeps the bytes it "
    "replaced, so plan_revert can undo it, and records the apply in the journal.",
    {"type": "object", "properties": {
        "plan_id": {"type": "string"},
        "out_path": {"type": "string", "default": ""},
        "force": {"type": "boolean", "default": False}},
     "required": ["plan_id"]})
def plan_apply(plan_id: str, out_path: str = "", force: bool = False) -> dict:
    return _plan().apply_plan(plan_id, out_path or None, force=force)


@register_tool(
    "plan_verify",
    "Grade a plan before applying it. Gate 1 schema runs with no editor: it "
    "catches invented ids, a field written with the element its type forbids, "
    "and values outside the declared range. Gates 2-4 need the editor binary and "
    "a scenario file: rules test, test competitions, season sim. Each gate "
    "reports what it certifies and what it does not, so a pass is never read as "
    "more than it is. Gate 1 is instant. Gates 2-3 launch the editor and take "
    "about 30 seconds each; gate 4 runs `seasons` seasons on top of that, so pass "
    "the smallest depth that answers your question.",
    {"type": "object", "properties": {
        "plan_id": {"type": "string"},
        "gates": {"type": "array", "items": {"type": "integer"},
                  "default": [1]},
        "scn_path": {"type": "string", "default": ""},
        "leagues": {"type": "string", "default": ""},
        "seasons": {"type": "integer", "default": 1},
        "seed": {"type": "integer", "default": 42},
        "timeout": {"type": "integer", "default": 900}},
     "required": ["plan_id"]})
def plan_verify(plan_id: str, gates: list | None = None, scn_path: str = "",
                leagues: str = "", seasons: int = 1, seed: int = 42,
                timeout: int = 900) -> dict:
    return _plan().verify_plan(plan_id, gates or [1], scn_path or None,
                               leagues, seasons, seed, timeout)


@register_tool(
    "plan_revert",
    "Undo an applied plan by putting back the bytes it replaced. The pre-image is "
    "kept at apply time, so this works without asking the editor for anything. "
    "Refuses if the file changed after the apply: reverting would then discard "
    "someone else's edit, which is the failure the forward path exists to prevent.",
    {"type": "object", "properties": {"plan_id": {"type": "string"}},
     "required": ["plan_id"]})
def plan_revert(plan_id: str) -> dict:
    return _plan().revert_plan(plan_id)


@register_tool(
    "applied_plans",
    "The audit trail: every apply that actually wrote, newest last, with the plan "
    "id, the file, the before and after hashes and how many mutations landed. Use "
    "it to answer what changed this file and when, and to find the plan id to "
    "revert.",
    {"type": "object", "properties": {"limit": {"type": "integer", "default": 50}}})
def applied_plans(limit: int = 50) -> list:
    return _plan().applied_plans(limit)


# --- the editor round trip ---------------------------------------------

@register_tool(
    "run_tests",
    "Run the FM27 editor test suite headlessly and return a parsed verdict. "
    "Runs 8 FM test passes in about 30 seconds. Needs the run_fm_test preference "
    "(arm it with set_test_mode) and single-dash flags before the scenario path. "
    "Grades league requirements; it does not prove the game does what a value "
    "meant.",
    {"type": "object", "properties": {
        "scn_path": {"type": "string"},
        "leagues": {"type": "string", "default": ""},
        "seed": {"type": "integer", "default": 42},
        "timeout": {"type": "integer", "default": 600}},
     "required": ["scn_path"]})
def run_tests(scn_path: str, leagues: str = "", seed: int = 42,
              timeout: int = 600) -> dict:
    plan = _plan()
    pre = plan.preconditions("test")
    if not pre["ok"]:
        return {"ok": False, "refused": "; ".join(pre["refused"]),
                "probes": pre["probes"]}
    with plan.editor_lock():
        return fm_tools.run_tests(scn_path, leagues=leagues or None,
                                  seed=seed, timeout=timeout)


@register_tool(
    "set_test_mode",
    "Arm or disarm the editor's headless test mode (the run_fm_test preference). "
    "Without it the editor ignores test flags and opens the GUI instead of "
    "running, then never exits.",
    {"type": "object", "properties": {
        "on": {"type": "boolean", "default": True},
        "which": {"type": "string", "default": "run_fm_test"}}})
def set_test_mode(on: bool = True, which: str = "run_fm_test") -> dict:
    return fm_tools.set_test_mode(on, which)


@register_tool(
    "read_editor_log",
    "Read the editor session log (editor.txt) as text, newest last. tail_chars "
    "bounds how much comes back; the log grows through a session and a whole-file "
    "read is rarely what you want.",
    {"type": "object", "properties": {
        "tail_chars": {"type": "integer", "default": 20000}}})
def read_editor_log(tail_chars: int = 20000) -> dict:
    return fm_tools.read_editor_log(tail_chars)


@register_tool(
    "sync_to_game",
    "Copy a compiled .fmf from the editor's editor-data folder into the game's. "
    "The game does not read the editor folder, so a file saved from the editor is "
    "invisible in-game until this runs. Refuses to overwrite unless asked.",
    {"type": "object", "properties": {
        "filename": {"type": "string"},
        "overwrite": {"type": "boolean", "default": False}},
     "required": ["filename"]})
def sync_to_game(filename: str, overwrite: bool = False) -> dict:
    plan = _plan()
    pre = plan.preconditions("sync")
    if not pre["ok"]:
        return {"ok": False, "refused": "; ".join(pre["refused"]),
                "probes": pre["probes"]}
    with plan.editor_lock():
        return fm_tools.sync_to_game(filename, overwrite=overwrite)


@register_tool(
    "compile_runbook",
    "The GUI steps that produce a .fmf. No third-party encoder exists for the afe "
    "container: only the matching editor binary compiles XML into a loadable "
    ".fmf. These are the only unavoidable clicks. No tool here can do them: the "
    "editor has no control tree, no accessibility layer, and the .fmf body is "
    "encrypted, so the editor binary is the only thing that can write one. Do "
    "these three by hand.",
    {"type": "object", "properties": {}})
def compile_runbook() -> str:
    return fm_tools.compile_runbook()


# --- scenarios ----------------------------------------------------------

@register_tool(
    "scenario_validate",
    "Check a scenario object against the recovered .scn schema: version, "
    "format_fingerprint and a test_scope holding at least one nation, plus the "
    "per-nation fields. Returns {valid, errors} where errors lists every problem "
    "by field and an empty list means the shape is right. This is structural only: "
    "it runs nothing, so valid does not mean the editor accepts the file and does "
    "not mean the league plays a season. plan_verify gate 4 is the only thing that "
    "proves a season runs, so do not read a pass here as a pass there.",
    {"type": "object", "properties": {"scenario": {"type": "string"}},
     "required": ["scenario"]})
def scenario_validate(scenario: str) -> dict:
    return fm_tools.scenario_validate(scenario)


@register_tool("scenario_build",
               "Build a minimal scenario for one nation: nation uid, gender and how "
               "many seasons to run. Minimal is the honest word: it is enough for "
               "the editor to start and run, not a fixture list. With dest empty it "
               "writes nothing and returns the scenario object only, so an scn_path "
               "of your own invention will not exist; pass dest to get a real path "
               "back, which it writes and overwrites without asking. run_seasons is "
               "the depth gate 4 needs, and fingerprint is only for pinning a "
               "specific build. Returns {scenario, path} where path is absent when "
               "dest was empty. Call scenario_validate first if you edited the "
               "object.",
               {"type": "object", "properties": {
                   "nation_uid": {"type": "integer"},
                   "gender": {"type": "string", "enum": ["male", "female"],
                              "default": "male"},
                   "run_seasons": {"type": "integer", "default": 1},
                   "fingerprint": {"type": "string", "default": ""},
                   "dest": {"type": "string", "default": ""}},
                "required": ["nation_uid"]})
def scenario_build(nation_uid: int, gender: str = "male", run_seasons: int = 1,
                   fingerprint: str = "", dest: str = "") -> dict:
    return fm_tools.scenario_build(nation_uid, gender, run_seasons,
                                   fingerprint, dest)


# --- base DB and compilation -------------------------------------------

@register_tool(
    "db_lookup",
    "Search indexed FM27 base-database entities (nation, city, stadium, club, "
    "comp, local_region). Read the base DB to find real ids and current club "
    "division assignments before writing references; never invent an id. Pass "
    "division_dbid (with query='' if listing all clubs in a division) to inspect "
    "every club currently assigned to a base-DB competition. One sqlite query, "
    "no editor needed. Results are capped by limit, so `count == limit` means "
    "there are probably more: narrow the query rather than raising limit.",
    {"type": "object", "properties": {
        "entity_type": {"type": "string",
                        "enum": ["nation", "city", "stadium", "club", "comp",
                                 "local_region"]},
        "query": {"type": "string", "default": ""},
        "nation_dbid": {"type": "integer"},
        "gender": {"type": "integer"},
        "division_dbid": {"type": "integer",
                          "description": "Filter clubs by base-DB division competition DBID"},
        "limit": {"type": "integer", "default": 20}},
     "required": ["entity_type"]})
def db_lookup(entity_type: str, query: str = "", nation_dbid: int | None = None,
              gender: int | None = None, division_dbid: int | None = None,
              limit: int = 20) -> list:
    import db_index
    return db_index.lookup(entity_type, query, nation_dbid=nation_dbid,
                           gender=gender, division_dbid=division_dbid,
                           limit=int(limit))


@register_tool(
    "db_free_ids",
    "Choose DBIDs that no base-database row uses: read-only and deterministic, so "
    "asking twice for the same count returns the same ids and nothing is reserved "
    "or claimed. Read-only here means the ids are yours only once you write them "
    "into the import XML: nothing remembers them, so allocate once per build and "
    "reuse the list rather than allocating again in a later plan, which would hand "
    "out the same ids to a different entity. `count` is how many you need, not a "
    "block size.",
    {"type": "object", "properties": {
        "entity_type": {"type": "string",
                        "enum": ["nation", "city", "stadium", "club", "comp",
                                 "local_region"]},
        "count": {"type": "integer", "default": 1}},
     "required": ["entity_type"]})
def db_free_ids(entity_type: str, count: int = 1) -> list:
    import db_index
    return db_index.allocate_free_dbids(entity_type, int(count))


@register_tool(
    "db_compile_changes",
    "Turn entity specs into an FM27 <list id='db_changes'> XML block. Each entity "
    "is an object of the form {table, mode, dbid, attrs} (aliases {type, action, "
    "dbid, columns} are also accepted): table is one of nation, city, stadium, "
    "club, comp, local_region; mode is create or update; dbid is required and must "
    "come from db_free_ids for a create, never invented, because an invented id "
    "collides with a real row and the editor keeps whichever it loaded first; attrs "
    "maps database column codes (Cnam, Cprs, ...) or friendly aliases to values. "
    "Validates column codes against the local db_schema cache and returns the XML plus "
    "the dbid-to-uid mapping without writing to disk.",
    {"type": "object", "properties": {
        "entities": {"type": "array", "items": {"type": "object"}}},
     "required": ["entities"]})
def db_compile_changes(entities: list) -> dict:
    import db_changes_compiler
    compiler = db_changes_compiler.DbChangesCompiler()
    xml, mapping = compiler.compile_xml(entities)
    return {"xml": xml, "entities": {t: {k: {"dbid": v[0], "uid": v[1]}
                                         for k, v in d.items()}
                                     for t, d in mapping.items()}}
@register_tool(
    "pyramid_compile",
    "Compile a declarative pyramid.json bundle directory, plus its optional "
    "sibling entity CSVs, into FM27 import XML. Runs L1 schema validation and "
    "L2.5 semantic verification (effective division team counts against base DB, "
    "cup team-source capacity, pro/rel symmetry, date windows, and gender match) "
    "and fails closed on semantic errors unless strict_semantics=False. With "
    "output_path empty it writes nothing and returns the XML inline; with "
    "output_path it writes there. Follow up with compile_fmf to build a loadable "
    ".fmf archive directly without opening Editor 27.",
    {"type": "object", "properties": {
        "config_path": {"type": "string"},
        "output_path": {"type": "string", "default": ""},
        "strict_semantics": {"type": "boolean", "default": True}},
     "required": ["config_path"]})
def pyramid_compile(config_path: str, output_path: str = "",
                    strict_semantics: bool = True) -> dict:
    import pyramid_compiler
    from pathlib import Path
    return pyramid_compiler.compile_bundle(
        Path(config_path),
        Path(output_path) if output_path else None,
        strict_semantics=bool(strict_semantics),
    )


def _fles_comp_dbid(rec) -> int | None:
    import fmf_codec

    comp_f = rec.get("comp")
    if comp_f is None:
        return None
    value = comp_f.value
    if isinstance(value, int):
        return value
    if isinstance(value, fmf_codec.TlvRecord):
        dbid_f = value.get("DBID")
        if dbid_f is not None:
            return int(dbid_f.value)
        nested = value.get("comp")
        if nested is not None:
            raw = nested.value
            return int(raw[0] if isinstance(raw, tuple) else raw)
    return None


@register_tool(
    "fmf_inspect",
    "Read-only inspection of any FM27 .fmf archive (afe. v8 editor data or fmf. v8 "
    "resource archive). Returns container header fields, every member with exact "
    "offset/stored/orig byte sizes, parsed _data/details.aom v4 metadata (title, "
    "author, Steam64 ID if present), and parsed cbd. v6 summary (desc, auth, vers, "
    "dchc, db_changes count, root verf, per-division verf, header rlgr and PLgn, "
    "meta verf, fles_count, and fles_comps competition DBIDs). Writes nothing.",
    {"type": "object", "properties": {
        "path": {"type": "string", "description": "Absolute path to the .fmf file"}},
     "required": ["path"]})
def fmf_inspect(path: str) -> dict:
    from pathlib import Path
    import fmf_codec

    p = Path(path)
    if not p.exists():
        return {"ok": False, "error": f"file not found: {p}"}
    raw = p.read_bytes()
    arch = fmf_codec.read_fmf(raw)
    out = {
        "ok": True,
        "path": str(p),
        "bytes": len(raw),
        "magic": arch.magic.decode("latin-1"),
        "version": arch.version,
        "comp_flag": arch.comp_flag,
        "root_name": arch.root_name,
        "members": [
            {
                "path": rel,
                "offset": meta.offset,
                "stored_len": meta.stored_len,
                "orig_len": meta.orig_len,
            }
            for rel, meta, _ in arch.members
        ],
    }
    for rel, meta, data in arch.members:
        if meta.ext == ".aom":
            aom = fmf_codec.DetailsAom.parse(data)
            out["details_aom"] = {
                "version": aom.version,
                "handler": aom.handler,
                "title": aom.title,
                "description": aom.description,
                "author": aom.author,
                "steam_id": aom.steam_id,
            }
        elif meta.ext == ".dbc" and data[:9] == fmf_codec.CBD_V6_HDR:
            doc = fmf_codec.parse_cbd(data)
            hdr = {f.tag: f.value for f in doc.header.fields}
            verf = [v.value for v in hdr["verf"]] if isinstance(hdr.get("verf"), list) else []
            div_verf = []
            fles_f = doc.meta.get("fles")
            fles_list = fles_f.value if fles_f and isinstance(fles_f.value, list) else []
            fles_comps: list[int] = []
            for fi in fles_list:
                if not isinstance(fi.value, fmf_codec.TlvRecord):
                    continue
                comp_dbid = _fles_comp_dbid(fi.value)
                if comp_dbid is not None:
                    fles_comps.append(comp_dbid)
                dvlv = fi.value.get("dvlv")
                if dvlv and isinstance(dvlv.value, list):
                    for di in dvlv.value:
                        if isinstance(di.value, fmf_codec.TlvRecord):
                            vf = di.value.get("verf")
                            div_verf.append([x.value for x in vf.value] if vf and isinstance(vf.value, list) else [])
            rlgr_f = doc.header.get("rlgr")
            rlgr = None
            if rlgr_f is not None and isinstance(rlgr_f.value, fmf_codec.TlvRecord):
                rlgr = {f.tag: f.value for f in rlgr_f.value.fields}
            plgn_f = doc.header.get("PLgn")
            plgn = int(plgn_f.value) if plgn_f is not None else None
            meta_verf_f = doc.meta.get("verf")
            meta_verf = (
                [v.value for v in meta_verf_f.value]
                if meta_verf_f and isinstance(meta_verf_f.value, list)
                else []
            )
            out["cbd"] = {
                "desc": hdr.get("desc"),
                "auth": hdr.get("auth"),
                "vers": hdr.get("vers"),
                "beta": hdr.get("beta"),
                "dchc": hdr.get("dchc"),
                "db_changes": len(doc.db_changes),
                "verf": verf,
                "division_verf": div_verf,
                "rlgr": rlgr,
                "PLgn": plgn,
                "meta_verf": meta_verf,
                "fles_count": len(fles_list),
                "fles_comps": fles_comps,
            }
    return out


@register_tool(
    "compile_fmf",
    "Compile an FM27 Editor XML file directly into a loadable afe. v8 .fmf archive "
    "without launching editor.exe. Encodes rules (<list id='files'>) and database "
    "changes (<list id='db_changes'>) to cbd. v6 binary TLV, writes clean "
    "_data/details.aom v4 metadata (steam_id=None by default), encrypts members with "
    "fresh random AES-128-CTR keys/IVs, writes out_path, and immediately reads the "
    "written .fmf back to verify integrity. Refuses to overwrite an existing file "
    "unless overwrite=True, refuses to write into Editor 27's folder while editor.exe "
    "is running, and runs Gate 1 schema validation first (set strict=True to block "
    "on any Gate 1 fault). Stamping verify_version (e.g. '27.0.0') sets verf "
    "metadata on root and division levels so FM27 enables the pack, but does NOT "
    "run SI's multi-season rule simulator.",
    {"type": "object", "properties": {
        "xml_path": {"type": "string", "description": "Path to input FM27 Editor XML"},
        "out_path": {"type": "string", "description": "Destination .fmf path"},
        "title": {"type": "string", "default": ""},
        "description": {"type": "string", "default": ""},
        "author": {"type": "string", "default": ""},
        "verify_version": {"type": "string", "default": "",
                           "description": "Optional game version to stamp into verf (e.g. '27.0.0')"},
        "comp_flag": {"type": "integer", "enum": [0, 3], "default": 0},
        "overwrite": {"type": "boolean", "default": False},
        "strict": {"type": "boolean", "default": False}},
     "required": ["xml_path", "out_path"]})
def compile_fmf(
    xml_path: str,
    out_path: str,
    title: str = "",
    description: str = "",
    author: str = "",
    verify_version: str = "",
    comp_flag: int = 0,
    overwrite: bool = False,
    strict: bool = False,
) -> dict:
    from pathlib import Path
    import fmf_tree
    import plan
    import xml_to_fmf

    src = Path(xml_path)
    dst = Path(out_path)
    if not src.exists():
        return {"ok": False, "error": f"xml_path not found: {src}"}
    if dst.exists() and not overwrite:
        return {"ok": False, "error": f"destination exists (pass overwrite=True): {dst}"}

    pre = plan.preconditions("rules", destination=dst)
    if not pre["ok"]:
        return {
            "ok": False,
            "error": "refused by destination precondition: " + "; ".join(pre["refused"]),
            "probes": pre["probes"],
        }

    gate1 = fmf_tree.check_file(src, fmf_tree.load_tree())
    gate1_summary = {
        "ok": gate1["ok"],
        "unknown_ids": len(gate1["unknown_ids"]),
        "wrong_tag": len(gate1["wrong_tag"]),
        "range_errors": len(gate1["range_errors"]),
        "enum_errors": len(gate1["enum_errors"]),
        "dep_errors": len(gate1["dep_errors"]),
        "db_change_errors": len(gate1["db_change_errors"]),
    }
    if strict and not gate1["ok"]:
        return {
            "ok": False,
            "error": "strict=True refused compile due to Gate 1 schema faults",
            "gate1": gate1_summary,
            "faults": {k: gate1[k][:10] for k in ("unknown_ids", "wrong_tag", "range_errors",
                                                   "enum_errors", "dep_errors", "db_change_errors") if gate1[k]},
        }

    compiler = xml_to_fmf.XmlToFmfCompiler()
    res = compiler.compile_file(
        src, dst,
        title=title,
        description=description,
        author=author,
        verify_version=verify_version,
        comp_flag=int(comp_flag),
    )
    res["gate1"] = gate1_summary
    res["certifies"] = [
        "valid afe. v8 archive structure with fresh random AES-128-CTR keys/IVs",
        "valid cbd. v6 binary TLV and details.aom v4 verified by immediate read-back",
    ]
    res["does_not_certify"] = [
        "that SI's multi-season rule simulator passed (verf is metadata only)",
        "that FM27 plays through season rollover without runtime errors",
    ]
    return res


@register_tool(
    "pack_preflight_country",
    "Read-only base-database inventory for one nation by DBID, exact name, or "
    "3-letter code. Uses the local db_index.sqlite cache built from lang_db.dat, "
    "client_db.dat, and server_db.dat. Reports existing clubs, cities, stadiums, "
    "competitions, division membership, continent_dbid, extinct_national_team, "
    "and engine_blocked (flags hardcoded non-playing slots such as Crimea 215446 "
    "and Great Britain 145174 with clean extinct-slot alternatives). Writes "
    "nothing; does not certify that a new pack loads or simulates in FM27.",
    {"type": "object", "properties": {
        "identity": {"type": "string",
                     "description": "Nation DBID, exact name, or 3-letter code"}},
     "required": ["identity"]})
def pack_preflight_country(identity: str) -> dict:
    import pack_preflight
    return pack_preflight.country_report(_paths.db_index_path(), identity)


@register_tool(
    "pack_preflight_packs",
    "Read-only pairwise collision check across 2+ .fmf or .xml editor-data packs. "
    "Checks ADDR full-UID collisions, table+DBID collisions, conflicting scalar "
    "edits, duplicate domestic rule scopes, header rlgr nation-tag collisions "
    "(FM27 shows 'Only one file for <nation> can be selected'), and duplicate "
    "competition overrides. Writes nothing; does not certify runtime simulation, "
    "Gate 1 schema, or that packs verify in Editor 27.",
    {"type": "object", "properties": {
        "paths": {"type": "array", "items": {"type": "string"},
                  "description": "Paths to .fmf or .xml packs (at least 2)"}},
     "required": ["paths"]})
def pack_preflight_packs(paths: list[str]) -> dict:
    import pack_preflight
    from pathlib import Path
    return pack_preflight.packs_report([Path(p) for p in paths])


@register_tool(
    "europe_bundle",
    "Build a standalone European club and international competitions add-on .fmf "
    "from 1 or 2 compiled European domestic .fmf packs. Produces 7 file records "
    "(international rules wrapper ftye=17, UEFA Nations League expanded to 55/56 "
    "teams with League D at 7/8, Euro 2028 Qualifiers, Euro 2030+ Qualifiers, UCL "
    "Champions Path Prelim, UECL Main Path Q1, and WC Europe Qualifiers with "
    "mxtm=60), clears domestic db_changes, strips header rlgr and PLgn so it never "
    "collides with domestic nation packs, preserves verf='27.0.0', and reports "
    "non-fatal warnings when domestic packs lack Neu1..Neu5, Nffm, or club Cccn. "
    "Refuses to overwrite unless overwrite=True and refuses to write into Editor "
    "27's folder while editor.exe is running. Static packaging only; runtime "
    "simulation still requires in-game or Editor testing.",
    {"type": "object", "properties": {
        "inputs": {"type": "array", "items": {"type": "string"},
                   "description": "1 or 2 compiled European domestic .fmf paths"},
        "out_path": {"type": "string", "description": "Destination .fmf path"},
        "overwrite": {"type": "boolean", "default": False}},
     "required": ["inputs", "out_path"]})
def europe_bundle(inputs: list[str], out_path: str, overwrite: bool = False) -> dict:
    from pathlib import Path
    import nation_bundle

    input_paths = [Path(p) for p in inputs]
    for src in input_paths:
        if not src.exists():
            return {"ok": False, "error": f"input not found: {src}"}
    dst = Path(out_path)
    if dst.exists() and not overwrite:
        return {"ok": False, "error": f"destination exists (pass overwrite=True): {dst}"}

    plan = _plan()
    pre = plan.preconditions("rules", destination=dst)
    if not pre["ok"]:
        return {
            "ok": False,
            "error": "refused by destination precondition: " + "; ".join(pre["refused"]),
            "probes": pre["probes"],
        }

    try:
        res = nation_bundle.build_europe_pack(input_paths, dst, force=bool(overwrite))
    except (ValueError, FileExistsError) as exc:
        return {"ok": False, "error": str(exc)}

    res["certifies"] = [
        "standalone europe add-on .fmf with 7 competition file records and zero db_changes",
        "header rlgr and PLgn stripped; verf stamped 27.0.0 on root and meta",
    ]
    res["does_not_certify"] = [
        "that UEFA Nations League, Euros, or continental qualifiers simulate cleanly",
        "that domestic packs passed pack_preflight_packs together",
    ]
    return res
