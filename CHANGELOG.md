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
- Touchstone output: `-f ts` (Touchstone 2.0) and `-f snp` / `-o name.s2p` (1.1). S-parameters are
  found from column names in complex, re/im, mag/phase or dB/phase form, the port count from the
  highest index, and the frequency unit from the column. Options `--freq`, `--freq-unit`, `--z0`,
  `--ts-format` (RI/MA/DB), `--ts-fill` (none/reciprocal/symmetric/zero) and `--sparam`.
  Recognises qualified families (HFSS terminal `St(2,1)`, mixed-mode `Sdd21`), bracket and
  separator variants (`S[2,1]`, `S2,1`, CST's `S2(1),1(1)`), and writes values exactly.
- Python API: `yoink.load`, `yoink.save`, `yoink.check_examples`.
