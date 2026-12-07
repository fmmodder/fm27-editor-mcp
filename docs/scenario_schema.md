# FM27 editor scenario (.scn) JSON schema

Recovered from the editor binary string table next to `scenario_importer.cpp` at offset 28640413.
Parser messages below are verbatim. Files are JSON and use the `.scn` extension.
The editor rejects a scenario whose `version` is newer than it supports.
On import the editor loads the default database itself, so no manual DB load is needed.
The `-leagues` flag plus auto-fix-leagues controls which leagues get activated.

## Root object

Root must be a JSON object. Fields:

- `version` required positive integer
- `test_scope` required object
- `run_seasons` integer, must be at least 1
- `entrants` array of team uid plus comp uid
- `club_coefficients` array holding a team uid and a `years` array of per-year numbers, each zero or greater
- `nation_coefficients` same shape on nation uid, plus a national-team container for that gender
- `format_fingerprint` required string
- `forced_results` array
- `forced_positions` array

## test_scope

Required object.
`test_scope.nations` required, at least one.
Each entry takes `uid` 0 to 127 plus `gender` male or female.

## forced_results entry

Holds `team` uid plus `opponent` uid, `competition` uid, `stage name` uid.
`result_type` is required, taking win, draw or loss.
`team_type` takes first_team, reserve, b_team, u23, u21, u19 or u18.
`result_priority` takes both or opponent.

## forced_positions entry

Holds `team` uid and `competition` uid.
`stage` required, naming the stage the position applies to, 0 for a single-stage league.
`finishing_position` sits between 1 and 127.

## Import failures the parser reports

```
forced_results: no team with uid %d
forced_results: no opponent team with uid %d
forced_results: no competition with uid %d
forced_results: no stage name with uid %d
forced_positions: no team with uid %d
forced_positions: no competition with uid %d
entrants: no team with uid %d
entrants: no competition with uid %d
club_coefficients: no team with uid %d
nation_coefficients: no nation with uid %d
nation_coefficients: nation %d has no national-team container for the named gender
```

Activation failures:

```
scenario import: not every nation activated without auto-fix-leagues; retrying with it forced on
no leagues matched the scenario's nations
not all of the scenario's nations could be activated
create_test produced no competition manager
```

## Why this matters

The scenario holds the whole spec. The MCP writes it, the editor runs it.
