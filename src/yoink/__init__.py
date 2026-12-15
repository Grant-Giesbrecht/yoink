"""yoink - pull the data out of messy CSV exports and into .tome, .npz, .graf or Touchstone files.

Python API:
	>>> import yoink
	>>> t = yoink.load("sweep.csv", rules=["hfss"])      # -> yoink.Table
	>>> t.names(), t.units, t["S21"]
	>>> yoink.save(t, "sweep.tome")
	>>> yoink.save(t, "sweep.graf", graf={"xaxis": "Freq", "plot": ["S21:db"]})
	>>> yoink.save(t, "sweep.s2p", touchstone={"z0": 50, "data_format": "MA"})

Rules may be names ("skip-lines:n=3"), paths to .toml rule files, or inline dicts
({"type": "scale", "col": ["Freq"], "factor": 1e9}).
"""

import os
from pathlib import Path

import numpy as np

from .core import TYPES, Table, YoinkError, decode_text, run_steps
from . import registry, writers
from . import touchstone as ts_mod

__version__ = "0.1.0"
__all__ = ["load", "save", "check_examples", "Table", "YoinkError", "TYPES", "__version__"]


def _steps(rules, index):
	"""Resolve rules into steps. Without a read rule, the 'auto' rule reads the file, so a project
	or user rule named auto changes the default."""
	index = index or registry.Index()
	steps = [s for spec in (rules or []) for s in index.resolve(spec)]
	if not any(s.type.kind == "read" for s in steps):
		steps = index.resolve("auto") + steps
	return steps


def load(path=None, rules=(), text=None, renames=None, index=None):
	"""Read a file (or text=...) with the given rules and return a Table.

	renames: {old: new} applied after all rules, like --rename on the command line.
	The rules that ran are recorded in table.info["rules"].
	"""
	if text is None:
		if path is None:
			raise YoinkError("give a path or text=")
		try:
			text = decode_text(Path(path).read_bytes())
		except OSError as e:
			raise YoinkError(f"could not read {path}: {e}")
	table, applied = run_steps(text, _steps(rules, index), renames)
	table.info["rules"] = applied
	table.info["source"] = str(path) if path else ""
	return table


def save(table, path, format=None, graf=None, touchstone=None):
	"""Write a Table to path (used exactly as given).

	format:     tome, npz, graf, ts (Touchstone 2.0) or snp (Touchstone 1.1). Default: from the
	            extension (.s2p etc. mean snp).
	graf:       options for .graf output, a writers.GrafOptions or a dict of its arguments
	            (xaxis, plot, plot_as, subplots, xlabel, ylabel, title, legend, logx, logy, grid).
	touchstone: options for .ts/.sNp output, a touchstone.TouchstoneOptions or a dict of its
	            arguments (freq, freq_unit, z0, data_format, fill).
	"""
	fmt = (format or writers.format_of(path) or os.path.splitext(str(path))[1].lstrip(".")).lower()
	if fmt not in writers.FORMATS:
		raise YoinkError(f"unknown format '{fmt}' (use one of {', '.join(writers.FORMATS)})")
	source = table.info.get("source", "")
	applied = table.info.get("rules", [])
	if fmt in ("ts", "snp"):
		opts = touchstone if isinstance(touchstone, ts_mod.TouchstoneOptions) else \
			ts_mod.TouchstoneOptions(**(touchstone or {}))
		comments = [f"Created by yoink {__version__}" + (f" from {os.path.basename(source)}" if source else "")]
		if applied:
			comments.append("rules: " + ", ".join(applied))
		comments += [f"source: {ln.strip()}" for ln in table.header_lines]
		ts_mod.write_touchstone(table, path, opts, version=2 if fmt == "ts" else 1, comments=comments)
	elif fmt == "graf":
		opts = graf if isinstance(graf, writers.GrafOptions) else writers.GrafOptions(**(graf or {}))
		writers.write_graf(table, path, opts, source, applied, __version__)
	else:
		meta = writers.build_meta(table, source, applied, __version__)
		{"tome": writers.write_tome, "npz": writers.write_npz}[fmt](table, path, meta)


def _expected(v):
	"""An example value from TOML: numbers stay numbers, '1+2j' strings become complex."""
	if isinstance(v, str):
		try:
			return complex(v.replace(" ", ""))
		except ValueError:
			return v
	return v


def check_examples(rule_name, index=None):
	"""Run the [[examples]] in a rule file. Returns a list of (number, passed, message).

	An example looks like:
		[[examples]]
		input = '''
		"Freq [GHz]",re(S21),im(S21)
		1,0.5,0.1
		'''
		spec = "hfss"                       # optional: what to run (default: the rule itself)
		columns = ["Freq", "S21"]           # optional: exact column names, in order
		units = { Freq = "GHz" }            # optional: units that must be set
		values = { S21 = ["0.5+0.1j"] }     # optional: column values (numbers compared approximately)
	Rules that are not read rules run after the default reader (auto).
	"""
	index = index or registry.Index()
	entry = index.get(rule_name)
	if not isinstance(entry.target, registry.RuleFile):
		return []
	results = []
	for i, ex in enumerate(entry.target.examples, 1):
		if "input" not in ex:
			results.append((i, False, "example has no input"))
			continue
		try:
			table = load(text=ex["input"], rules=[ex.get("spec", entry.target.name)], index=index)
		except YoinkError as e:
			results.append((i, False, f"error: {e}"))
			continue
		problems = []
		if "columns" in ex and table.names() != list(ex["columns"]):
			problems.append(f"columns {table.names()} != expected {list(ex['columns'])}")
		for col, unit in ex.get("units", {}).items():
			if table.units.get(col, "") != unit:
				problems.append(f"unit of '{col}' is {table.units.get(col, '')!r}, expected {unit!r}")
		for col, vals in ex.get("values", {}).items():
			if col not in table.cols:
				problems.append(f"no column '{col}'")
				continue
			actual = table.cols[col]
			want = [_expected(v) for v in vals]
			if isinstance(actual, np.ndarray) and all(isinstance(w, (int, float, complex)) for w in want):
				ok = actual.shape == (len(want),) and np.allclose(actual, np.array(want), rtol=1e-6, atol=1e-12,
																   equal_nan=True)
			else:
				ok = [str(a) for a in actual] == [str(w) for w in vals]
			if not ok:
				problems.append(f"'{col}' is {list(actual)}, expected {vals}")
		results.append((i, not problems, "; ".join(problems) or "ok"))
	return results
