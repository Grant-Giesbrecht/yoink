# yoink

**Yoink the data out of messy CSV exports.** Oscilloscopes, simulators and analyzers all write
*almost* the same CSV: a few comment lines here, a units row there, semicolons, decimal commas,
`re(S(2,1))` and `im(S(2,1))` in separate columns. `yoink` reads them with a chain of named
*rules* and saves the result as a [tome](https://github.com/Grant-Giesbrecht/stardust) (HDF5),
`.npz`, [`.graf`](https://github.com/Grant-Giesbrecht/graf) or Touchstone (`.ts`, `.s2p`, ...)
file, so you work out each instrument's dialect once and never again.

```
yoink sweep.csv -r hfss
```
```
"Freq [GHz]","dB(S(1,1)) []","ang_deg(S(1,1)) [deg]","re(S(2,1)) []","im(S(2,1)) []"
1,-20,90,0.5,0.1                   ──►   sweep.tome:  Freq (GHz), S11 (complex), S21 (complex)
2,-40,0,0.6,-0.2
```

## Install

```
pip install yoink-data             # from PyPI (installs the `yoink` command)
pip install "yoink-data[graf]"     # with .graf output
pip install -e ".[dev]"            # from a clone, for development (adds pytest, graf, scikit-rf)
```

Requires Python 3.11+. Depends on numpy and [stardust-tools](https://pypi.org/project/stardust-tools/)
(for `.tome`); `.graf` output needs [graf-format](https://pypi.org/project/graf-format/).

## Quick start

```
yoink capture.csv                          # auto-detect everything -> capture.tome
yoink capture.csv -n                       # dry run: show the columns it would save
yoink capture.csv -r skip-lines:n=12       # use a rule (with a parameter)
yoink sweep.csv -r hfss -f tome graf -y S21:db S11:phase
yoink sweep.csv -f ts                      # S-parameters -> Touchstone 2.0 (-o sweep.s2p for 1.1)
yoink *.csv -r header-comments -o converted/
yoink --alias FooScope header-comments strip-units     # save a name for a recipe
yoink capture.csv -r FooScope
```

Read a tome back with one line:

```python
from stardust.tome import tome_to_dict
d = tome_to_dict("capture.tome")
d["data"]["CH1"], d["units"]["CH1"], d["columns"], d["meta"]["header_lines"]
```

### Command reference

| Option | Meaning |
|---|---|
| `FILE [FILE ...]` | Input files. Wildcards are expanded on Windows too |
| `-r SPEC` | Apply a rule or alias (repeatable, applied in order). See [Rule specs](#rule-specs) |
| `-o PATH` | Output file, or a directory for several inputs. Default: the input name, new extension |
| `-f FORMAT ...` | `tome`, `npz`, `graf`, `ts` (Touchstone 2.0) and/or `snp` (Touchstone 1.1). Default: from the `-o` extension, else `tome` |
| `--rename OLD=NEW` | Rename a column after all rules ran (repeatable) |
| `-n`, `--dry-run` | Show what would be read; write nothing |
| `-F`, `--force` | Overwrite existing files |
| `-q` | Only print errors |
| `-l`, `--list` | List rules and aliases, grouped by where they come from |
| `--show RULE` | Print a rule's file |
| `--explain NAME` | A rule's parameters, an alias's expansion, a type's parameters, or what `name:k=v` resolves to |
| `--types` | List the rule types |
| `--where` | Show the folders rules are loaded from, in priority order |
| `--new NAME --type TYPE` | Create a rule from a commented template |
| `--add FILE ...` | Copy rule files into your rules folder (an `aliases.toml` is merged) |
| `--alias NAME SPEC ...` | Save NAME for one rule spec or a chain of them. With only NAME, show it |
| `--unalias NAME` | Remove a saved alias |
| `--project` | With `--new`/`--add`/`--alias`/`--unalias`: use `./.yoink/rules` instead of your personal folder |
| `--test [RULE ...]` | Check rules against their built-in examples |

## Built-in rules

| Rule | Aliases | What it does |
|---|---|---|
| **Reading** (one per file; the last given wins) | | |
| `auto` | `default`, `csv` | Detect the delimiter and header row; skip lines starting with `#` `!` `%`. Used when no read rule is given |
| `skip-lines` | `skip` | Skip the first `n` lines, whatever they contain (`skip-lines:n=12`) |
| `skip-header-comments` | `header-comments` | Skip the comment block at the top (`#` by default, `prefix=;` to change) |
| `units-row` | | A row of names, then a row of units (`second,Volt`), then data |
| `no-header` | `headerless` | No header row; columns are named `col0`, `col1`, ... |
| `whitespace` | `ws` | Columns separated by runs of spaces or tabs |
| `decimal-comma` | `european` | `;`-separated columns with decimal commas (`1,5`) |
| `row-series` | `rows`, `transpose` | Each row is a series, named by its first cell |
| **Renaming** | | |
| `strip-units` | `units` | `Freq [GHz]` -> `Freq`, with GHz in the units table. Also `Time (s)` |
| `rename` | `map` | `rename:map=x-axis:time+1:CH1` |
| `regex-rename` | `sub` | `regex-rename:pattern=^CH(\d)$,repl=ch\1` |
| `sparam-names` | `sparams` | `S(2,1)` -> `S21` anywhere in a name |
| `sanitize` | `clean-names` | Make names identifiers: `dB(S21)` -> `dB_S21` |
| **Transforming** | | |
| `complex` | `re-im` | Merge real/imaginary pairs into complex columns: `re(X)`/`im(X)`, `X_re`/`X_im`, `X_real`/`X_imag`, ... |
| `polar` | `mag-phase` | Merge magnitude (or dB) and phase pairs: `dB(X)`/`ang_deg(X)`, `X_mag`/`X_phase`, ... |
| `scale` | `multiply` | `scale:col=Freq,factor=1e9,unit=Hz` |
| `drop` / `select` | `remove` / `keep` | Remove columns / keep only some, in order: `select:cols=t+CH1` |
| `expr` | `compute` | New column from numpy: `expr:name=P,expr=V*I,unit=W` |
| **Instruments** | | |
| `hfss` | `Ansys` | Ansys HFSS report CSV: units, complex S-parameters, short names |

Names are case-insensitive, so `HFSS` and `hfss` are the same rule.

### Rule specs

A spec is a rule name, optionally with parameters: `name:key=value,key=value`.

- Lists are joined with `+` (`drop:cols=a+b`), maps use `old:new` (`rename:map=a:x+b:y`). These
  characters were chosen because they mean nothing to bash or PowerShell.
- Quote a spec when column names in it contain spaces, brackets or parentheses:
  `-r "polar:mag=dB(S(1,1)) [],phase=ang_deg(S(1,1)) [deg]"`. Commas inside values are fine; a
  comma only starts a new parameter when it's followed by `name=`.
- A path to a `.toml` file works as a spec too: `-r ./my_rule.toml`.

### How rules combine

Exactly one read rule turns the text into columns: the last one given, or `auto`. Rename and
transform rules then run in the order you gave them, and `--rename` runs last. The rules that ran
are recorded in the output file. `/` can't appear in a tome key, so it is replaced with `_`.

## Your own rules and aliases

### Aliases

An alias is a new name for a rule spec, or for a chain of them:

```
yoink --alias RigolScope header-comments
yoink --alias KeysightScope units-row "rename:map=x-axis:time+1:CH1+2:CH2"
yoink --alias KeysightScope                 # show what it means
yoink --unalias RigolScope
```

Aliases are saved in `aliases.toml` in your rules folder (`--project` for the project's). The file
is plain TOML, so editing it by hand is fine:

```toml
RigolScope = "header-comments"
KeysightScope = ["units-row", "rename:map=x-axis:time+1:CH1+2:CH2"]
```

An alias for a single rule passes parameters through: `RigolScope:prefix=;`.

### Rule files

A rule is a TOML file that picks a rule type and sets its parameters. Start from a template:

```
yoink --new tek_scope --type read           # every parameter, commented, in your rules folder
yoink --new my_lab --type chain
```

Here is a complete rule:

```toml
description = "Our bench scope: 15 lines of settings, then Time,CH1,..."
type = "read"
aliases = ["Tek", "TekScope"]       # other names for this rule
args = { n = "skip" }               # short names for parameters: -r tek_scope:n=20
skip = 15                           # any other key is a parameter of the type

[[examples]]                        # optional, but doubles as a test: yoink --test tek_scope
input = '''
Model,XYZ-1000
...
Time,CH1
0,0.1
'''
columns = ["Time", "CH1"]
values = { CH1 = [0.1] }            # numbers are compared approximately; complex as "1+2j"
units = {}                          # e.g. { Time = "s" }
spec = "tek_scope"                  # optional: what to run, e.g. with parameters
```

A `chain` rule runs other rules, which is how you save a full recipe for an instrument:

```toml
description = "Our VNA's CSV -> complex S-parameters in Hz"
type = "chain"
aliases = ["VNA"]
rules = [
	"header-comments",
	"strip-units",
	"complex",
	{ rule = "scale", col = ["Freq"], factor = 1e9, unit = "Hz" },
]
```

`yoink --types` lists the types and `yoink --explain TYPE` lists a type's parameters:

| Type | Kind | Parameters |
|---|---|---|
| `read` | read | `skip`, `comment`, `comments_anywhere`, `delimiter`, `header`, `units_row`, `orient`, `skip_footer`, `decimal` |
| `strip-units` | rename | `parens` |
| `rename` | rename | `map`, `from`, `to`, `strict` |
| `regex-rename` | rename | `pattern`, `repl` |
| `sparam-names` | rename | |
| `sanitize` | rename | `lower` |
| `complex` | transform | `re`, `im`, `name`, `keep` |
| `polar` | transform | `mag`, `phase`, `name`, `db`, `deg`, `keep` |
| `scale` | transform | `col`, `factor`, `offset`, `unit` |
| `drop`, `select` | transform | `cols` |
| `expr` | transform | `name`, `expr`, `unit` |
| `chain` | | `rules` |

Every rule file may also have `description` (shown by `--list`), `aliases`, `args` and `[[examples]]`.

## Where rules live

Rules are looked up by name (`my_rule` -> `my_rule.toml`). The first match wins:

1. **env**: folders in the `YOINK_RULES` environment variable (separated by `;` on Windows, `:` elsewhere)
2. **project**: `.yoink/rules/` in the current folder or any parent, so a repo can carry its own rules
3. **user**: your personal folder: `%APPDATA%\yoink\rules` on Windows, `~/.config/yoink/rules` elsewhere
4. **rule packs**: installed Python packages that provide rules (see below)
5. **builtin**: rules shipped with yoink

Each folder may also hold an `aliases.toml`. `yoink --where` prints the exact folders, and
`yoink --list` marks anything hidden by a higher-priority source as *(shadowed)*, so you can
override a built-in rule (even `auto`, the default reader) by making one with the same name.

## Sharing rules

- **A rule**: send the `.toml` file. The recipient runs `yoink --add tek_scope.toml`.
- **Aliases**: send your `aliases.toml`. `yoink --add aliases.toml` merges it, keeping the
  recipient's own aliases when names clash (`--force` to replace them).
- **With a project**: commit them to `.yoink/rules/` in the repo. Anyone working in it gets them.
- **As a rule pack on PyPI**: put the `.toml` files in a package and register it in the pack's
  `pyproject.toml`. Its rules show up once the package is installed.

  ```toml
  [project.entry-points."yoink.rules"]
  lab_rules = "yoink_lab_rules"     # a package whose folder contains the .toml files
  ```
- **Into yoink itself**: see [CONTRIBUTING.md](https://github.com/Grant-Giesbrecht/yoink/blob/main/CONTRIBUTING.md).
  Rules for widely used instruments and tools are welcome.

## Output formats

| Format | Layout |
|---|---|
| `.tome` | `data` (column -> array, or list of str), `columns` (file order), `units`, `meta` (`source_file`, `created`, `yoink_version`, `rules`, `header_lines`, `delimiter`) |
| `.npz` | One array per column, plus `__yoink__`: a JSON string with `columns`, `units` and `meta`. Loads without `allow_pickle` |
| `.graf` | A plot of the data, with the source file and rules in the graf's provenance |
| `.ts` / `.sNp` | Touchstone 2.0 / 1.1 S-parameter files (see below). The source's header lines become `!` comments |

Numbers become int, float or complex arrays; anything else stays text. Empty cells in numeric
columns become NaN. Comment and skipped lines are kept in `meta.header_lines`, since that's often
where an instrument writes its settings.

### graf options

| Option | Meaning |
|---|---|
| `-x COL` | Independent variable (name or column number). Default: the first numeric column |
| `-y COL[:MODE] ...` | Traces to plot. Default: every other numeric column |
| `--plot-as MODE` | Mode for traces without one. `auto` plots values as-is, and magnitude for complex data |
| `--subplots` | One stacked axes per trace |
| `--xlabel`, `--ylabel`, `--title` | Override labels (`--ylabel` takes one, or one per subplot) |
| `--legend LABEL ...` | Override trace labels, in order |
| `--logx`, `--logy`, `--no-grid` | Axis scales and grid |

Modes: `raw`, `real`, `imag`, `mag`, `db` (20 log10), `db10` (10 log10), `phase` (degrees),
`phase-rad`, `unwrap` (unwrapped degrees). Axis labels include units when they're known.

### Touchstone

`-f ts` writes Touchstone 2.0 (`.ts`); `-f snp`, or `-o name.s2p`, writes Touchstone 1.1, named
`.s1p`, `.s2p`, `.s3p`... after the number of ports. yoink finds the data from the column names:

- **S-parameters** in any of these forms, before or after rules like `complex` and `polar`:
  complex columns, real/imaginary pairs (`re(S(2,1))`, `S21_re`, `real(S21)`), or magnitude/dB with
  phase (`dB(S21)` + `ang_deg(S21)`, `S21_mag` + `S21_phase`, `S21 [dB]` + `S21 [rad]`). Units in
  the name or the units table decide dB vs. linear and degrees vs. radians.
- **Names**: `S21`, `S(2,1)`, `S[2,1]`, `S(2;1)`, `S2,1`, `S2_1`, CST's `S2(1),1(1)`, and qualified
  families such as HFSS terminal `St(2,1)` or mixed-mode `Sdd21`. Ports with two or more digits
  need a separator: `S10_1`, `S(10,1)`. If a file has more than one family with usable data (say
  `S` and `St`, or `Sdd` and `Scc`), pick one with `--sparam St`; yoink won't mix them.
- **Ports**: the highest index found. A Touchstone needs every Sij, so missing ones are an error
  unless `--ts-fill` says otherwise.
- **Frequency**: the column named `freq`, `frequency` or `f`, in the unit from its name or units
  (`Freq [GHz]`, `Frequency (MHz)`, `Freq_GHz`). Without one, Hz is assumed, with a warning.

| Option | Meaning |
|---|---|
| `--freq COL` | Frequency column, if it isn't named freq / frequency / f |
| `--freq-unit UNIT` | Unit of the frequency values: `Hz`, `kHz`, `MHz`, `GHz` or `THz` |
| `--z0 OHMS` | Reference impedance (default 50) |
| `--ts-format FMT` | `RI` real/imaginary (default; values are written exactly), `MA` magnitude/angle, `DB` dB/angle |
| `--ts-fill MODE` | Missing S-parameters: `none` (error, default), `reciprocal` (Sij = Sji), `symmetric` (also S22 = S11 for a 2-port, e.g. a line or through), `zero`. Assumptions are written into the file as comments |
| `--sparam NAME` | Which family to write when there are several: `S`, `St`, `Sdd`, ... |

Repeated frequencies are an error. HFSS exports with a swept design variable repeat every
frequency, so split them into one file per sweep first. Rows out of order are sorted, and NaN
values are refused. Only S-parameters are written: Touchstone 1.x and 2.0 treat Z and Y data
differently, which makes silent mistakes too easy.

## Python API

```python
import yoink

t = yoink.load("sweep.csv", rules=["hfss"])          # -> yoink.Table
t.names(), t.units, t["S21"], t.header_lines
yoink.save(t, "sweep.tome")
yoink.save(t, "sweep.graf", graf={"xaxis": "Freq", "plot": ["S21:db"], "title": "S21"})
yoink.save(t, "sweep.s2p", touchstone={"z0": 50, "data_format": "MA"})   # format from the extension

yoink.load(text=csv_text, rules=["skip-lines:n=3", {"type": "scale", "col": ["f"], "factor": 1e9}])
```

## Notes

- yoink never overwrites a file (an output, rule or alias) without `-F`/`--force`.
- The PyPI package is `yoink-data` because `yoink` was taken. The unrelated `yoink` package also
  imports as `yoink`, so don't install both in one environment.

## License

BSD 2-Clause. See [LICENSE](https://github.com/Grant-Giesbrecht/yoink/blob/main/LICENSE).
