# Changelog

## [0.1.0] - unreleased

First release, moved out of ResearchTools' `scripts/yoink.py`.

### Added

- `yoink` command: read CSV and other delimited exports with a chain of rules and write
  `.tome`, `.npz` and `.graf` files. Dry runs (`-n`), batch conversion, overwrite protection.
- Rules are TOML files built on rule types (`read`, `strip-units`, `rename`, `regex-rename`,
  `sparam-names`, `sanitize`, `complex`, `polar`, `scale`, `drop`, `select`, `expr`, `chain`).
- 20 built-in rules, including `auto`, `skip-lines`, `skip-header-comments`, `units-row`,
  `decimal-comma` and `hfss`, each with examples that run as tests.
- Rules and aliases from `YOINK_RULES`, `.yoink/rules` in a project, a personal folder, rule packs
  (`yoink.rules` entry point) and the built-ins, in that order.
- Rule management: `--list`, `--show`, `--explain`, `--types`, `--where`, `--new`, `--add`,
  `--alias`, `--unalias`, `--project`, `--test`.
- Python API: `yoink.load`, `yoink.save`, `yoink.check_examples`.
