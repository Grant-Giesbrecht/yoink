"""The yoink command line."""

import argparse
import glob
import os
import re
import shutil
import sys
from pathlib import Path

import numpy as np

from . import __version__, check_examples, load, save, registry, writers
from . import touchstone as ts_mod
from .core import KINDS, TYPES, YoinkError, warn
from .registry import ALIAS_FILE, Index, RuleFile, _toml_value

EPILOG = """examples:
  yoink capture.csv                              auto-detect everything, write capture.tome
  yoink capture.csv -n                           dry run: show what would be read
  yoink sweep.csv -r hfss -f tome graf -y S21:db S11:db
  yoink sweep.csv -f ts                          Touchstone 2.0; -o sweep.s2p for Touchstone 1.1
  yoink log.txt -r skip-lines:n=12 -r sanitize -o log_clean.npz
  yoink *.csv -r header-comments -o converted/
  yoink --alias RigolScope skip-header-comments  save a name for a rule (or several)
  yoink --new my_scope --type read               write a commented rule template

rule specs:  name  or  name:key=value,key=value   (lists: a+b+c, maps: old:new+old2:new2)
             Quote specs whose column names contain spaces, brackets or parentheses.
plot specs:  column[:mode], mode one of auto, raw, real, imag, mag, db, db10, phase, phase-rad, unwrap
"""


def build_parser():
	p = argparse.ArgumentParser(
		prog="yoink",
		description="Pull data out of a CSV (or other delimited text) export and save it as a .tome, .npz, .graf or "
		"Touchstone (.ts / .sNp) file.",
		formatter_class=argparse.RawDescriptionHelpFormatter, epilog=EPILOG)
	p.add_argument("inputs", nargs="*", help="Input file(s). Wildcards are expanded on Windows too.")
	p.add_argument("-o", "--output", help="Output file, or a directory when converting several files. "
				   "Default: the input name with the new extension.")
	p.add_argument("-f", "--format", nargs="+", choices=writers.FORMATS, help="Output format(s): tome, npz, graf, "
				   "ts (Touchstone 2.0) or snp (Touchstone 1.1, named .s1p, .s2p, ...). Default: from the -o extension, "
				   "else tome. Several formats write several files.")
	p.add_argument("-r", "--rule", action="append", default=[], metavar="SPEC",
				   help="Apply a rule or alias (repeatable, applied in order).")
	p.add_argument("--rename", action="append", default=[], metavar="OLD=NEW",
				   help="Rename a column after all rules have run (repeatable).")
	p.add_argument("-F", "--force", action="store_true", help="Overwrite existing files (outputs, or with --new/--add/--alias).")
	p.add_argument("-n", "--dry-run", action="store_true", help="Parse and describe the data; write nothing.")
	p.add_argument("-q", "--quiet", action="store_true", help="Only print errors.")
	p.add_argument("-V", "--version", action="version", version=f"yoink {__version__}")

	mg = p.add_argument_group("managing rules")
	mg.add_argument("-l", "--list", action="store_true", help="List rules and aliases, grouped by where they come from.")
	mg.add_argument("--show", metavar="RULE", help="Print a rule's file (or an alias's definition).")
	mg.add_argument("--explain", metavar="NAME", help="Describe a rule's parameters, an alias's expansion, or a rule type.")
	mg.add_argument("--types", action="store_true", help="List the rule types rules can be built from.")
	mg.add_argument("--where", action="store_true", help="Show the folders rules are loaded from, in priority order.")
	mg.add_argument("--new", metavar="NAME", help="Create a rule from a commented template (see --type).")
	mg.add_argument("--type", default="read", choices=list(TYPES), metavar="TYPE",
					help="Rule type for --new (default: read). See --types.")
	mg.add_argument("--add", nargs="+", metavar="FILE", help="Copy rule files (or an aliases.toml, which is merged) "
					"into your rules folder.")
	mg.add_argument("--alias", nargs="+", metavar=("NAME", "SPEC"), help="Save NAME as another name for one rule "
					"spec, or a chain of several. With only NAME, show what it means.")
	mg.add_argument("--unalias", metavar="NAME", help="Remove an alias saved with --alias.")
	mg.add_argument("--project", action="store_true", help="With --new/--add/--alias/--unalias: use ./.yoink/rules "
					"instead of your personal folder.")
	mg.add_argument("--test", nargs="*", metavar="RULE", help="Check rules against their [[examples]] (all if none named).")

	g = p.add_argument_group("graf options", "Used when writing .graf. Default: first numeric column vs. all the rest.")
	g.add_argument("-x", "--xaxis", metavar="COL", help="Independent variable (name or column number).")
	g.add_argument("-y", "--plot", nargs="+", metavar="COL[:MODE]", help="Columns to plot, e.g. -y S21:db S11:db.")
	g.add_argument("--plot-as", default="auto", choices=list(writers.PLOT_MODES), metavar="MODE",
				   help="Default mode for traces without :MODE. auto = values as-is, magnitude for complex data.")
	g.add_argument("--subplots", action="store_true", help="One stacked axes per trace instead of all on one.")
	g.add_argument("--xlabel", help="Override the x-axis label.")
	g.add_argument("--ylabel", nargs="+", help="Override the y-axis label (one, or one per subplot).")
	g.add_argument("--title", help="Figure title.")
	g.add_argument("--legend", nargs="+", metavar="LABEL", help="Override trace labels, one per trace in order.")
	g.add_argument("--logx", action="store_true", help="Logarithmic x axis.")
	g.add_argument("--logy", action="store_true", help="Logarithmic y axis.")
	g.add_argument("--no-grid", action="store_true", help="Turn off the grid.")
	
	t = p.add_argument_group("touchstone options", "Used when writing .ts (Touchstone 2.0) or .sNp (1.1). "
							 "S-parameters and frequency are found from the column names.")
	t.add_argument("--freq", metavar="COL", help="Frequency column (default: the one named freq, frequency or f).")
	t.add_argument("--freq-unit", choices=["Hz", "kHz", "MHz", "GHz", "THz"], help="Unit of the frequency "
				   "column's values (default: from its units or name, else Hz).")
	t.add_argument("--z0", type=float, default=50.0, help="Reference impedance in ohms (default 50).")
	t.add_argument("--ts-format", default="RI", type=str.upper, choices=["RI", "MA", "DB"],
				   help="Data format: RI real/imag (default), MA magnitude/angle, DB dB/angle.")
	t.add_argument("--ts-fill", default="none", choices=["none", "reciprocal", "symmetric", "zero"],
				   help="Missing S-parameters: error (none), copy Sij from Sji (reciprocal), also S22 from S11 for "
						"a symmetric 2-port (symmetric), or write 0 (zero).")
	t.add_argument("--sparam", metavar="NAME", help="Which S-parameters to write when the file has several kinds, "
				   "e.g. St (HFSS terminal), Sdd (mixed mode), or S.")
	return p


# =============================================================================
# Managing rules

def _first_sentence(text):
	return re.split(r"\.\s+(?=[A-Z])", " ".join(text.split()))[0].strip().rstrip(".") + "." if text else ""


def _spec_text(spec):
	return spec if isinstance(spec, str) else _toml_value(spec)


def cmd_list(index):
	current = None
	for e in index.all:
		if e.source != current:
			current = e.source
			print(f"\n{current}:")
		mark = "  (shadowed)" if e.shadowed else ""
		if e.kind == "rule":
			rf = e.target
			aka = f"  (aka {', '.join(rf.aliases)})" if rf.aliases else ""
			print(f"  {rf.name:22s}{rf.type.name:13s}{rf.description}{aka}{mark}")
		elif e.kind == "alias-file":
			print(f"  {e.name:22s}{'alias':13s}-> {' -> '.join(_spec_text(s) for s in e.target)}{mark}")
		elif e.shadowed:
			print(f"  {e.name:22s}{'alias':13s}-> {e.target.name}{mark}")
	for source, path, msg in index.errors:
		print(f"\nyoink: could not load {path}: {msg}", file=sys.stderr)
	print("\nyoink --explain NAME shows a rule's parameters; yoink --where shows these folders.")


def cmd_where(index):
	print("Rules are looked up in this order (first match wins):")
	for label, d in index.sources:
		state = "" if d.is_dir() else "  (does not exist)"
		print(f"  {label:10s}{d}{state}")
	print(f"\nEach folder may also contain {ALIAS_FILE}. YOINK_RULES adds folders "
		  f"(separated by '{os.pathsep}'); .yoink/rules in a project applies inside that project.")


def cmd_show(index, name):
	e = index.get(name)
	if e.kind == "alias-file":
		print(f"# {e.name}: alias in {e.path}")
		print(f"{e.name} = {_toml_value(e.target if len(e.target) > 1 else e.target[0])}")
		return
	if e.kind == "alias":
		print(f"# {e.name} is an alias of rule '{e.target.name}'")
	print(f"# {e.target.path}")
	print(Path(e.target.path).read_text(encoding="utf-8").rstrip())


def _print_params(rtype, values=None, args=None):
	values = values or {}
	if not rtype.params:
		print("  (no parameters)")
		return
	short = {v: k for k, v in (args or {}).items()}
	for key, (ptype, default, help) in rtype.params.items():
		val = values.get(key, default)
		shown = _toml_value(val) if val not in ({}, []) else "-"
		tag = " *" if key in values else ""
		name = f"{key} ({short[key]})" if key in short else key
		print(f"  {name:20s}{ptype:6s}{shown + tag:14s}{help}")


def cmd_explain(index, name):
	if ":" in name and not os.path.isfile(name):   # a spec with parameters: show what it resolves to
		steps = index.resolve(name)
		print(f"{name} runs:")
		for step in steps:
			params = ", ".join(f"{k}={_toml_value(v)}" for k, v in step.params.items()
							   if v != step.type.params[k][1])
			print(f"  {step.type.name:14s}{params or '(defaults)'}")
		return
	try:
		e = index.get(name)
	except YoinkError:
		if name in TYPES:
			return cmd_explain_type(name)
		raise
	if e.kind == "alias-file":
		print(f"{e.name}: alias from {e.path}")
	else:
		rf = e.target
		print(f"{rf.name}: a {rf.type.name} rule from {rf.source} ({rf.path})")
		if e.kind == "alias":
			print(f"  ('{e.name}' is an alias of it)")
		if rf.description:
			print(f"\n  {rf.description}")
		if rf.aliases:
			print(f"  aliases: {', '.join(rf.aliases)}")
		if rf.type.name != "chain":
			print(f"\n  parameters (* = set by this rule; name in parentheses = short form):")
			_print_params(rf.type, rf.params, rf.args)
			first = next(iter(rf.args), None) or next(iter(rf.type.params), None)
			if first:
				print(f"\n  usage: -r {rf.name}:{first}=...")
			return
	print("\n  runs:")
	for step in index.resolve(name):
		print(f"    {step.label}")


def cmd_explain_type(name):
	t = TYPES[name]
	print(f"{t.name}  ({t.kind} type)\n\n  {' '.join(t.help.split())}\n\n  parameters:")
	_print_params(t)
	print(f"\n  yoink --new my_rule --type {t.name} writes a rule of this type to start from.")


def cmd_types():
	for kind in KINDS:
		print(f"\n{kind}:")
		for t in TYPES.values():
			if t.kind == kind:
				print(f"  {t.name:14s}{_first_sentence(t.help)}")
	print("\nRead types run first (one per file), then rename and transform rules in the order given.")
	print("yoink --explain TYPE lists a type's parameters.")


def target_dir(project):
	return Path(os.getcwd()) / ".yoink" / "rules" if project else registry.user_rules_dir()


def template(name, tname):
	t = TYPES[tname]
	out = [f"# {name}: a \"{tname}\" rule. {' '.join(t.help.split())}",
		   f"# Try it with:  yoink some_file.csv -n -r {name}", "",
		   f"description = \"Describe what {name} does (shown in yoink --list)\"",
		   f"type = \"{tname}\"",
		   "# aliases = [\"MyInstrument\", \"MyInstrument-v2\"]   # other names for this rule (case-insensitive)"]
	if tname == "chain":
		out += ["", "# Rules to run, in order: names, name:key=value specs, or tables with parameters.",
				"rules = [",
				"\t\"auto\",",
				"\t\"strip-units\",",
				"\t{ rule = \"rename\", map = { \"x-axis\" = \"time\" } },",
				"]"]
	else:
		if tname == "read":
			out.append("# args = { n = \"skip\" }   # short names for parameters: -r " + name + ":n=3")
		out += ["", "# Parameters (uncomment to change the default):"]
		for key, (ptype, default, help) in t.params.items():
			out.append(f"# {key} = {_toml_value(default)}".ljust(32) + f"# {help}")
	out += ["", "# Examples double as tests: yoink --test " + name,
			"# [[examples]]",
			"# input = '''",
			"# Time (s),CH1 (V)",
			"# 0,0.1",
			"# 1e-6,0.2",
			"# '''",
			"# columns = [\"Time (s)\", \"CH1 (V)\"]       # exact names, in order",
			"# units = {}                                # e.g. { Time = \"s\" }",
			"# values = { \"CH1 (V)\" = [0.1, 0.2] }     # numbers are compared approximately", ""]
	return "\n".join(out)


def cmd_new(name, tname, project, force):
	if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name.lower() == "aliases":
		raise YoinkError(f"'{name}' is not a usable rule name (letters, digits, _ . - only; not 'aliases')")
	path = target_dir(project) / f"{name}.toml"
	if path.exists() and not force:
		raise YoinkError(f"{path} already exists (use --force to overwrite)")
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(template(name, tname), encoding="utf-8")
	print(f"Created {path}\nEdit it, then try: yoink some_file.csv -n -r {name}")


def cmd_add(files, project, force):
	dest = target_dir(project)
	failures = 0
	for f in files:
		src = Path(f)
		try:
			if src.name.lower() == ALIAS_FILE:
				incoming = registry.read_aliases(src)
				path = dest / ALIAS_FILE
				current = registry.read_aliases(path) if path.is_file() else {}
				merged = 0
				for name, specs in incoming.items():
					same = next((k for k in current if k.casefold() == name.casefold()), None)
					if same is not None and current[same] != specs and not force:
						print(f"yoink: kept your existing alias '{same}' (use --force to replace it)", file=sys.stderr)
						continue
					if same is not None:
						del current[same]
					current[name] = specs
					merged += 1
				registry.write_aliases(path, current)
				print(f"Merged {merged} of {len(incoming)} alias(es) from {src} into {path}")
				continue
			registry.load_rule_file(src)   # validate before copying
			target = dest / (src.stem + ".toml")
			if target.exists() and not force:
				raise YoinkError(f"{target} already exists (use --force to overwrite)")
			dest.mkdir(parents=True, exist_ok=True)
			shutil.copyfile(src, target)
			print(f"Added {target}")
		except (YoinkError, OSError) as e:
			print(f"yoink: error: {f}: {e}", file=sys.stderr)
			failures += 1
	return 1 if failures else 0


def cmd_alias(index, name, specs, project, force):
	if not specs:
		return cmd_explain(index, name)
	if not re.fullmatch(r"[A-Za-z0-9_.+-]+", name):
		raise YoinkError(f"'{name}' is not a usable alias name (letters, digits, _ . + - only)")
	existing = index.entries.get(name.casefold())
	if existing and existing.kind == "rule":
		raise YoinkError(f"'{name}' is already a rule ({existing.target.path}); pick another name")
	for spec in specs:
		index.resolve(spec)   # fail now rather than at the next conversion
	path = target_dir(project) / ALIAS_FILE
	current = registry.read_aliases(path) if path.is_file() else {}
	same = next((k for k in current if k.casefold() == name.casefold()), None)
	if same is not None and not force:
		raise YoinkError(f"alias '{same}' already exists in {path}: "
						 f"{' -> '.join(_spec_text(s) for s in current[same])} (use --force to replace it)")
	if same is not None:
		del current[same]
	current[name] = list(specs)
	registry.write_aliases(path, current)
	if existing and existing.path != str(path):
		print(f"Note: this hides the {existing.source} alias '{existing.name}' from {existing.path}")
	print(f"Saved alias {name} -> {' -> '.join(specs)} in {path}")
	return 0


def cmd_unalias(index, name, project):
	path = target_dir(project) / ALIAS_FILE
	current = registry.read_aliases(path) if path.is_file() else {}
	same = next((k for k in current if k.casefold() == name.casefold()), None)
	if same is None:
		e = index.entries.get(name.casefold())
		where = f"; it is defined in {e.path}" if e else ""
		raise YoinkError(f"no alias '{name}' in {path}{where}")
	del current[same]
	registry.write_aliases(path, current)
	print(f"Removed alias {same} from {path}")
	return 0


def cmd_test(index, names):
	if not names:
		names = [e.name for e in index.all if e.kind == "rule" and not e.shadowed and e.target.examples]
	failed = 0
	for name in names:
		results = check_examples(name, index)
		if not results:
			print(f"  {name}: no examples")
			continue
		for i, ok, msg in results:
			print(f"  {'PASS' if ok else 'FAIL'}  {name} example {i}" + ("" if ok else f": {msg}"))
			failed += not ok
	print(f"\n{'All examples passed.' if not failed else f'{failed} example(s) failed.'}")
	return 1 if failed else 0


# =============================================================================
# Converting files

def describe(table, path):
	print(f"{path}")
	print(f"  rules:     {', '.join(table.info.get('rules', []))}")
	print(f"  delimiter: {table.info.get('delimiter', '?')!r}    header lines kept: {len(table.header_lines)}    "
		  f"rows: {table.nrows()}")
	rows = []
	for name, v in table.cols.items():
		if isinstance(v, np.ndarray):
			kind = str(v.dtype)
			preview = ", ".join(f"{x:.6g}" for x in v[:3])
		else:
			kind, preview = "text", ", ".join(repr(x) for x in v[:3])
		rows.append((name, table.units.get(name, ""), kind, str(len(v)), preview + (", ..." if len(v) > 3 else "")))
	head = ("column", "units", "type", "len")
	widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(head)]
	print("  " + "  ".join(h.ljust(w) for h, w in zip(head, widths)) + "  first values")
	for r in rows:
		print("  " + "  ".join(c.ljust(w) for c, w in zip(r[:4], widths)) + "  " + r[4])


def output_paths(src, out, formats, multiple):
	"""Map each format to its output path for input file src."""
	if out and (multiple or os.path.isdir(out)):
		if not os.path.isdir(out):
			raise YoinkError("with several input files, -o must be an existing directory")
		stem = os.path.join(out, os.path.splitext(os.path.basename(src))[0])
	elif out:
		root, ext = os.path.splitext(out)
		stem = root if writers.format_of(out) or ext.lower() == ".snp" else out
	else:
		stem = os.path.splitext(src)[0]
	return {f: f"{stem}.{f}" for f in formats}   # .snp becomes .s<N>p once the port count is known


def expand_inputs(patterns):
	files = []
	for pat in patterns:
		hits = sorted(glob.glob(pat)) if any(ch in pat for ch in "*?[") else [pat]
		if not hits:
			raise YoinkError(f"no files match '{pat}'")
		files.extend(hits)
	return files


def convert(args, index):
	steps_rules = list(args.rule)
	for spec in steps_rules:
		index.resolve(spec)   # report bad rules once, before touching any file
	renames = {}
	for item in args.rename:
		old, sep, new = item.rpartition("=")
		if not sep or not old or not new:
			raise YoinkError(f"--rename expects OLD=NEW, got '{item}'")
		renames[old] = new
	if args.format:
		formats = list(dict.fromkeys(args.format))
	elif args.output and writers.format_of(args.output):
		formats = [writers.format_of(args.output)]
	else:
		formats = ["tome"]
	inputs = expand_inputs(args.inputs)
	if args.output and len(inputs) > 1 and not os.path.isdir(args.output):
		raise YoinkError("with several input files, -o must be an existing directory")
	ts_opts = ts_mod.TouchstoneOptions(freq=args.freq, freq_unit=args.freq_unit, z0=args.z0,
									   data_format=args.ts_format, fill=args.ts_fill,
									   sparam=args.sparam)
	graf_opts = writers.GrafOptions(xaxis=args.xaxis, plot=args.plot, plot_as=args.plot_as, subplots=args.subplots,
									xlabel=args.xlabel, ylabel=args.ylabel, title=args.title, legend=args.legend,
									logx=args.logx, logy=args.logy, grid=not args.no_grid)

	failures = 0
	for src in inputs:
		try:
			if not os.path.isfile(src):
				raise YoinkError("file not found")
			table = load(src, steps_rules, renames=renames, index=index)
			if args.dry_run:
				describe(table, src)
				continue
			targets = output_paths(src, args.output, formats, len(inputs) > 1)
			if "snp" in targets:
				n = ts_mod.count_ports(table, ts_opts)
				explicit = writers.format_of(args.output) == "snp" and len(inputs) == 1 and not os.path.isdir(args.output)
				if explicit and not args.output.lower().endswith(f".s{n}p"):
					warn(f"{args.output} names a different port count; the data has {n} ports, so writing .s{n}p")
				targets["snp"] = targets["snp"][:-len(".snp")] + f".s{n}p"
			for dst in targets.values():
				if os.path.abspath(dst) == os.path.abspath(src):
					raise YoinkError(f"output {dst} would overwrite the input")
				if os.path.exists(dst) and not args.force:
					raise YoinkError(f"{dst} already exists (use -F to overwrite)")
			for fmt, dst in targets.items():
				save(table, dst, fmt, graf=graf_opts, touchstone=ts_opts)
				if not args.quiet:
					print(f"{src} -> {dst}  ({len(table.cols)} columns x {table.nrows()} rows)")
		except YoinkError as e:
			print(f"yoink: error: {src}: {e}", file=sys.stderr)
			failures += 1
	return 1 if failures else 0


def main(argv=None):
	parser = build_parser()
	args = parser.parse_args(argv)
	try:
		if args.types:
			cmd_types()
			return 0
		if args.new:
			cmd_new(args.new, args.type, args.project, args.force)
			return 0
		if args.add:
			return cmd_add(args.add, args.project, args.force)
		index = Index()
		if args.list:
			cmd_list(index)
			return 0
		if args.where:
			cmd_where(index)
			return 0
		if args.show:
			cmd_show(index, args.show)
			return 0
		if args.explain:
			cmd_explain(index, args.explain)
			return 0
		if args.alias:
			return cmd_alias(index, args.alias[0], args.alias[1:], args.project, args.force) or 0
		if args.unalias:
			return cmd_unalias(index, args.unalias, args.project)
		if args.test is not None:
			return cmd_test(index, args.test)
		if not args.inputs:
			parser.print_usage()
			print("yoink: error: give an input file (or see yoink --help)", file=sys.stderr)
			return 2
		return convert(args, index)
	except YoinkError as e:
		print(f"yoink: error: {e}", file=sys.stderr)
		return 2
