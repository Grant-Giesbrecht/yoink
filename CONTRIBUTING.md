# Contributing to yoink

## Contributing a rule

Rules for instruments and tools that many people use are welcome as built-in rules: oscilloscopes,
VNAs, simulators, spreadsheet exports, and so on.

1. Write and try it locally:
   ```
   yoink --new keysight_dsox --type read    # or --type chain for a full recipe
   yoink sample.csv -n -r keysight_dsox
   ```
2. Add at least one `[[examples]]` block with a realistic (shortened) export and the expected
   `columns`, `units` and `values`, then check it with `yoink --test keysight_dsox`.
3. Copy the file to `src/yoink/rules/keysight_dsox.toml` and open a pull request. Say which
   instrument model and firmware or software version produced the sample.

Guidelines:
- **Name**: lower case, describing the format (`skip-lines`) or the source (`hfss`). Put other
  common names, like the vendor's, in `aliases`.
- **`description`**: one line, shown by `yoink --list`.
- **Comments**: show what the raw export looks like at the top of the file. Rule files are read
  by users as examples.
- **Prefer chains of existing rules** over new parameters. A new rule type is only needed when
  no combination of the existing ones can do the job.

The test suite runs every built-in rule's `[[examples]]` automatically, and requires every built-in
rule to have at least one.

Rules that only make sense for one lab are better shipped as a
[rule pack](README.md#sharing-rules) or kept in a project's `.yoink/rules/`.

## Contributing code

```
pip install -e ".[dev]"
pytest
```

- A rule type is a function registered with `@rule_type(name, kind, params)` in
  `src/yoink/core.py`. `kind` is `read` (text -> `Table`), `rename` or `transform`
  (`Table` -> `Table`). `params` maps each parameter to `(type, default, help)`, where type is one
  of `int`, `float`, `str`, `bool`, `list` or `map`. Those declarations drive validation,
  `yoink --explain` and the `yoink --new` templates.
- Each new type should come with a built-in rule of the same name, with examples (the tests check
  for one).
- `src/yoink/registry.py` finds and resolves rules and aliases; `src/yoink/writers.py` writes the
  output formats; `src/yoink/cli.py` is the command line.
