---
name: fm27-editor
description: Use when authoring, validating, or compiling FM27 editor data (.fmf) through the fm27-editor MCP.
version: 2.0.0
author: fm27-editor-mcp
license: MIT
metadata:
  hermes:
    tags: [football-manager, fm27, editor, xml, fmf, mcp]
---

# Authoring FM27 Editor Data

The `fm27-editor` MCP handles the entire authoring, validation, and compilation loop headlessly, including compiling XML directly into loadable `.fmf` (`afe.` v8) archives without launching Editor 27.

## First-Time Setup

Before the first build on a machine, initialize local caches from the user's FM27 install:

    fm27-editor-mcp init
    fm27-editor-mcp status

All generated caches (`db_index.sqlite`, `schema_cache.json`, `db_schema.json`, `xml_binary_map.json`) live in the user cache directory (`paths.cache_dir()`), never inside the repository.

## Autonomous Authoring Loop (Declarative Pyramids)

    env_status                                      check paths and environment
    db_lookup(entity_type="nation"|"comp"|"club")   inspect real DBIDs AND base-DB club divisions
    db_lookup(entity_type="club", division_dbid=X)  list EVERY club currently in division X in base DB
    db_free_ids(entity_type="club"|"comp", count=N) allocate collision-free 2000xxxxxx DBIDs once per build
    pyramid_compile(config_path, output_path)       compile XML + run L1 schema & L2.5 semantic checks
    compile_fmf(xml_path, out_path, verify_version="27.0.0")  compile directly to loadable .fmf
    fmf_inspect(path)                               verify archive members, dchc, and verf stamps
    sync_to_game(filename, overwrite=True)          copy .fmf to FM27's editor data folder

Always check `db_lookup(entity_type="club", division_dbid=...)` before editing an existing base-DB division. Any untouched base-DB club left in that division still counts toward FM27's required team count (`pyramid_compile` enforces this automatically via its L2.5 semantic check and fails closed on mismatches).

## Surgical Edits on Existing XML

When modifying an existing XML file rather than compiling from `pyramid.json`:

    schema_find / schema_node      verify the exact field id or enum token before editing
    data_get                       inspect current values
    data_set                       propose a hash-locked plan (writes nothing)
    plan_verify gates=[1]          grade schema faults introduced by the plan
    plan_apply                     apply atomically with pre-image backup (or plan_revert)
    compile_fmf                    compile updated XML to .fmf

## The Two Namespaces That Look Alike

Field IDs and enum values are both lowercase tokens:
- `number_rounds` is a **field**: goes in `id=`.
- `set_team_placing`, `max_years_for_playing_contract` are **enum values**: go in `value=` or `enum=`.

`schema_find` tags every hit `field` or `enum_value`. Always check the tag, because writing an enum token as `id=` is silently ignored by FM27.

## Validation Gates & Honest Boundaries

| Gate | Certifies | Does NOT certify |
|---|---|---|
| L1 (Schema) | XML element IDs, tag types, ranges, enums, and DB column codes match FM27's `format.fmf` / `editor.fmf` | Runtime rule behavior |
| L2 (Referential) | Base-DB foreign keys exist; newly minted IDs do not collide with SI's range | Semantic league/cup consistency |
| L2.5 (Semantic) | Effective division team counts (`base - moved_out + moved_in + created == required`), cup team-source capacity, pro/rel symmetry, date windows, gender match | Multi-season engine edge cases |
| L3 (Runtime) | Optional: Editor 27 `Test Rules / Test Competitions` or in-game holiday season rollover | Balance or realism |

`compile_fmf(..., verify_version="27.0.0")` produces unlocked `.fmf` files that load directly in FM27 New Career. For complex multi-tier or multi-cup pyramids, recommend an in-game holiday rollover test to confirm L3 runtime stability.
