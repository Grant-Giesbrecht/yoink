"""The data model, the CSV reader, and the rule types.

A rule *type* is a Python function with declared parameters. A rule is a TOML file that picks a
type and sets some of those parameters (see registry.py). Types come in three kinds, which run in
this order:

	read       text -> Table. Exactly one per file; the last one given wins.
	rename     change column names.
	transform  change the data.

rename and transform steps run in the order they are given.
"""

import csv
import re
import sys
from collections import Counter

import numpy as np


class YoinkError(Exception):
	"""A problem with the input, a rule or an option. Reported without a traceback."""


_warned = set()


def warn(msg):
	"""Print a warning once (writing several formats would otherwise repeat it)."""
	if msg not in _warned:
		_warned.add(msg)
		print(f"yoink: warning: {msg}", file=sys.stderr)


# =============================================================================
# Table

class Table:
	"""Ordered columns plus their units and the header lines the reader skipped."""

	def __init__(self):
		self.cols = {}          # name -> np.ndarray, or list[str] for text columns
		self.units = {}         # name -> unit string
		self.header_lines = []  # comment / skipped lines, kept for the record
		self.info = {}          # reader details, e.g. the detected delimiter

	def __repr__(self):
		return f"<yoink.Table {len(self.cols)} columns x {self.nrows()} rows: {', '.join(self.cols)}>"

	def __getitem__(self, name):
		return self.cols[name]

	def names(self):
		return list(self.cols)

	def nrows(self):
		return max((len(v) for v in self.cols.values()), default=0)

	def is_numeric(self, name):
		v = self.cols[name]
		return isinstance(v, np.ndarray) and v.dtype.kind in "iufc"

	def find(self, key):
		"""Column name for key: exact name, then case-insensitive, then column number."""
		key = str(key)
		if key in self.cols:
			return key
		folded = [n for n in self.cols if n.casefold() == key.casefold()]
		if len(folded) == 1:
			return folded[0]
		if re.fullmatch(r"-?\d+", key) and -len(self.cols) <= int(key) < len(self.cols):
			return self.names()[int(key)]
		return None

	def unique(self, name, ignore=None):
		"""name, or name_2, name_3... so it does not collide with another column."""
		taken = set(self.cols) - {ignore}
		if name not in taken:
			return name
		i = 2
		while f"{name}_{i}" in taken:
			i += 1
		return f"{name}_{i}"

	def rename(self, old, new):
		if new == old:
			return old
		final = self.unique(new, ignore=old)
		if final != new:
			warn(f"renaming '{old}' to '{new}' would collide with an existing column; used '{final}'")
		self.cols = {(final if k == old else k): v for k, v in self.cols.items()}
		if old in self.units:
			self.units[final] = self.units.pop(old)
		return final

	def drop(self, name):
		self.cols.pop(name)
		self.units.pop(name, None)

	def insert(self, name, values, index=None, unit=None):
		name = self.unique(name)
		items = list(self.cols.items())
		items.insert(len(items) if index is None else index, (name, values))
		self.cols = dict(items)
		if unit:
			self.units[name] = unit
		return name


# =============================================================================
# Parameters

def _to_bool(v):
	if isinstance(v, bool):
		return v
	s = str(v).strip().lower()
	if s in ("1", "true", "yes", "y", "on"):
		return True
	if s in ("0", "false", "no", "n", "off"):
		return False
	raise ValueError(f"expected true/false, got '{v}'")


def _to_list(v):
	if isinstance(v, (list, tuple)):
		return [str(x) for x in v]
	return [x.strip() for x in str(v).split("+") if x.strip()]


def _to_map(v):
	if isinstance(v, dict):
		return {str(k): str(x) for k, x in v.items()}
	out = {}
	for pair in _to_list(v):
		old, sep, new = pair.rpartition(":")
		if not sep:
			raise ValueError(f"map entries look like old:new, got '{pair}'")
		out[old.strip()] = new.strip()
	return out


def _to_str(v):
	if isinstance(v, (dict, list)):
		raise ValueError(f"expected a single value, got {v!r}")
	return str(v)


PARAM_TYPES = {"int": int, "float": float, "str": _to_str, "bool": _to_bool, "list": _to_list, "map": _to_map}
KINDS = ("read", "rename", "transform", "chain")


class RuleType:
	def __init__(self, name, kind, func, params, help):
		self.name = name
		self.kind = kind
		self.func = func
		self.params = params    # key -> (type name, default, help)
		self.help = help

	def coerce(self, key, value, where):
		if key not in self.params:
			valid = ", ".join(self.params) or "(none)"
			raise YoinkError(f"{where}: type '{self.name}' has no parameter '{key}'. Valid: {valid}")
		try:
			return PARAM_TYPES[self.params[key][0]](value)
		except (ValueError, TypeError) as e:
			raise YoinkError(f"{where}, parameter '{key}': {e}")

	def defaults(self):
		return {k: p[1] for k, p in self.params.items()}

	def run(self, target, params):
		return self.func(target, **{**self.defaults(), **params})


TYPES = {}  # name -> RuleType


def rule_type(name, kind, params=None, help=""):
	"""Decorator that registers a rule type."""
	assert kind in KINDS
	def register(func):
		TYPES[name] = RuleType(name, kind, func, dict(params or {}), help or (func.__doc__ or "").strip())
		return func
	return register


# 'chain' has no function: the registry expands it into its steps.
TYPES["chain"] = RuleType("chain", "chain", None, {}, "Run other rules in order (rules = [...]).")


# =============================================================================
# read

def decode_text(raw):
	if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
		return raw.decode("utf-16")
	try:
		return raw.decode("utf-8-sig")
	except UnicodeDecodeError:
		return raw.decode("latin-1")


_DELIM_NAMES = {"comma": ",", "semicolon": ";", "tab": "\t", "\\t": "\t", "pipe": "|",
				"space": " ", "whitespace": " ", "ws": " "}
_INT_RE = re.compile(r"[+-]?\d+")


def _number(s, decimal):
	if decimal != ".":
		s = s.replace(decimal, ".")
	try:
		float(s)
		return True
	except ValueError:
		return False


def _detect_delimiter(lines, decimal):
	sample = lines[:50]
	for d in ("\t", ";", ",", "|"):   # first that splits every line the same way wins
		if d == decimal:
			continue
		counts = [len(r) - 1 for r in csv.reader(sample, delimiter=d)]
		if not counts:
			continue
		count, freq = Counter(counts).most_common(1)[0]
		if count >= 1 and freq >= 0.8 * len(counts):
			return d
	if sum(len(ln.split()) > 1 for ln in sample) >= 0.8 * len(sample):
		return " "
	return ","


def _convert(values, decimal):
	"""Turn a column of strings into an int, float or complex array, or leave it as text."""
	norm = [v.replace(decimal, ".") for v in values] if decimal != "." else values
	if norm and all(_INT_RE.fullmatch(v) for v in norm):
		try:
			return np.array([int(v) for v in norm], dtype=np.int64)
		except OverflowError:
			pass
	try:
		return np.array([float(v) if v else np.nan for v in norm], dtype=float)
	except ValueError:
		pass
	try:
		return np.array([complex(re.sub(r"[iI]$", "j", v.replace(" ", ""))) if v else np.nan for v in norm])
	except ValueError:
		return list(values)


@rule_type("read", "read", {
	"skip":       ("int",  0,         "Lines to discard unconditionally at the top of the file (kept in meta)."),
	"comment":    ("str",  "#!%",     "Characters that start a comment line. Comment lines are skipped and "
	                                  "kept in meta. Empty string disables."),
	"comments_anywhere": ("bool", True, "Skip comment lines anywhere in the file, not only before the data."),
	"delimiter":  ("str",  "auto",    "auto, comma, semicolon, tab, space (runs of whitespace), pipe, "
	                                  "or the literal character."),
	"header":     ("str",  "auto",    "Does the first row hold column names? auto, yes or no."),
	"units_row":  ("bool", False,     "The row after the header holds units."),
	"orient":     ("str",  "columns", "columns: one series per column. rows: one series per row, named by its "
	                                  "first cell."),
	"skip_footer": ("int", 0,         "Lines to discard at the end of the file."),
	"decimal":    ("str",  ".",       "Decimal separator in numbers (',' for many European locales)."),
})
def read_table(text, skip=0, comment="#!%", comments_anywhere=True, delimiter="auto", header="auto",
			   units_row=False, orient="columns", skip_footer=0, decimal="."):
	"""Parse delimited text into columns. Every read rule is this type with some parameters preset."""
	t = Table()
	lines = text.splitlines()
	if skip_footer > 0:
		lines = lines[:-skip_footer]
	t.header_lines = lines[:skip]
	body, leading = [], True
	for ln in lines[skip:]:
		s = ln.strip()
		if not s:
			continue
		if comment and s[0] in comment and (leading or comments_anywhere):
			t.header_lines.append(ln)
			continue
		leading = False
		body.append(ln)
	if not body:
		raise YoinkError("no data rows found (everything was skipped or blank)")

	d = delimiter if delimiter == "auto" else _DELIM_NAMES.get(delimiter.lower(), delimiter)
	if d == "auto":
		d = _detect_delimiter(body, decimal)
	if len(d) != 1:
		raise YoinkError(f"delimiter must be a single character or a name, got '{delimiter}'")
	if d == decimal:
		raise YoinkError(f"delimiter and decimal separator are both '{d}'")
	t.info["delimiter"] = {" ": "whitespace", "\t": "tab"}.get(d, d)

	if d == " ":
		rows = list(csv.reader((ln.replace("\t", " ").strip() for ln in body), delimiter=" ", skipinitialspace=True))
	else:
		rows = list(csv.reader(body, delimiter=d, skipinitialspace=True))
	rows = [[c.strip() for c in r] for r in rows if r]
	width = max(len(r) for r in rows)
	rows = [r + [""] * (width - len(r)) for r in rows]

	if orient == "rows":
		rows = [list(c) for c in zip(*rows)]
		width = len(rows[0])
	elif orient != "columns":
		raise YoinkError(f"orient must be 'columns' or 'rows', got '{orient}'")

	header = header.lower()
	if header == "auto":
		def text_cells(r):
			return sum(1 for c in r if c and not _number(c, decimal))
		probe = 2 if units_row else 1
		if len(rows) > probe:
			has_header = text_cells(rows[0]) > text_cells(rows[probe])
		else:
			has_header = text_cells(rows[0]) > 0
	elif header in ("yes", "true", "1", "y"):
		has_header = True
	elif header in ("no", "false", "0", "n"):
		has_header = False
	else:
		raise YoinkError(f"header must be auto, yes or no, got '{header}'")

	names = rows.pop(0) if has_header else [""] * width
	units = rows.pop(0) if units_row and rows else [""] * width

	for j in range(width):
		values = [r[j] for r in rows]
		if not any(values):
			continue   # an empty column, e.g. from a trailing delimiter
		name = t.unique(names[j] or f"col{j}")
		t.cols[name] = _convert(values, decimal)
		if units[j]:
			t.units[name] = units[j]
	if not t.cols:
		raise YoinkError("every column was empty")
	return t


# =============================================================================
# rename

@rule_type("strip-units", "rename", {
	"parens": ("bool", True, "Also strip a trailing '(unit)' when a space comes before it."),
})
def _strip_units(t, parens):
	"""Move a trailing '[unit]' (or ' (unit)') out of each column name and into the units table.
	'Freq [GHz]' -> 'Freq' with units GHz. 'V(out)' is left alone (no space before the parenthesis)."""
	for name in t.names():
		m = re.fullmatch(r"(.*?)\s*\[([^\[\]]*)\]\s*", name)
		if not m and parens:
			m = re.fullmatch(r"(.*\S)\s+\(([^()]*)\)\s*", name)
		if m and m.group(1):
			new = t.rename(name, m.group(1))
			if m.group(2).strip():
				t.units[new] = m.group(2).strip()
	return t


@rule_type("rename", "rename", {
	"map":    ("map",  {}, "Pairs old:new joined by +, e.g. map=x-axis:t+1:CH1. In a rule file, a table."),
	"from":   ("str",  "", "Single column to rename (with 'to')."),
	"to":     ("str",  "", "New name for 'from'."),
	"strict": ("bool", False, "Fail if a column is missing instead of skipping it."),
})
def rename_columns(t, map, strict, **kw):
	"""Rename columns by name (case-insensitive fallback; a number selects by position)."""
	pairs = dict(map)
	if kw.get("from"):
		pairs[kw["from"]] = kw["to"]
	for old, new in pairs.items():
		found = t.find(old)
		if found is None:
			if strict:
				raise YoinkError(f"rename: no column '{old}'. Columns: {', '.join(t.names())}")
			continue
		t.rename(found, new)
	return t


@rule_type("regex-rename", "rename", {
	"pattern": ("str", "", "Python regular expression matched against each name."),
	"repl":    ("str", "", "Replacement (\\1 etc. for groups)."),
})
def _regex_rename(t, pattern, repl):
	"""Apply re.sub(pattern, repl, name) to every column name."""
	if not pattern:
		raise YoinkError("regex-rename needs a pattern")
	try:
		rx = re.compile(pattern)
	except re.error as e:
		raise YoinkError(f"regex-rename: bad pattern '{pattern}': {e}")
	for name in t.names():
		t.rename(name, rx.sub(repl, name))
	return t


@rule_type("sparam-names", "rename", {})
def _sparam_names(t):
	"""Shorten S-parameter names: S(2,1) -> S21 anywhere in a name (S(10,1) -> S10_1)."""
	def short(m):
		a, b = m.group(1), m.group(2)
		return f"S{a}{b}" if len(a) == 1 and len(b) == 1 else f"S{a}_{b}"
	for name in t.names():
		t.rename(name, re.sub(r"S\((\d+)\s*,\s*(\d+)\)", short, name))
	return t


@rule_type("sanitize", "rename", {
	"lower": ("bool", False, "Also lower-case the names."),
})
def _sanitize(t, lower):
	"""Make names safe identifiers: runs of anything but letters, digits and _ become one _.
	'dB(S21)' -> 'dB_S21', 'Time (s)' -> 'Time_s'."""
	for name in t.names():
		new = re.sub(r"\W+", "_", name).strip("_") or "col"
		if new[0].isdigit():
			new = "_" + new
		t.rename(name, new.lower() if lower else new)
	return t


# =============================================================================
# transform

_CPLX_PATTERNS = [   # (real part, imaginary part), each capturing the base name
	(r"re\((.+)\)", r"im\((.+)\)"),
	(r"real\((.+)\)", r"imag\((.+)\)"),
	(r"re[ _](.+)", r"im[ _](.+)"),
	(r"real[ _](.+)", r"imag[ _](.+)"),
	(r"(.+?)[ _.]?re", r"(.+?)[ _.]?im"),
	(r"(.+?)[ _.]?real", r"(.+?)[ _.]?imag"),
]

# Each entry: (pattern, which group is the keyword, which is the base name)
_POLAR_MAG = [(r"(mag|db|abs)\((.+)\)", 1, 2), (r"(.+?)[ _](mag|db|abs)", 2, 1)]
_POLAR_PHASE = [(r"(ang_deg|ang_rad|cang_deg|cang_rad|phase|ang|arg)\((.+)\)", 1, 2),
				(r"(.+?)[ _](phase_deg|phase_rad|phase|ang|arg|deg|rad)", 2, 1)]


def _base(pattern, name):
	m = re.fullmatch(pattern, name, re.IGNORECASE)
	return m.group(1) if m else None


def _polar_parts(patterns, name):
	"""(keyword, base name) if name looks like a magnitude/phase column, else None."""
	for p, kw, base in patterns:
		m = re.fullmatch(p, name, re.IGNORECASE)
		if m:
			return m.group(kw), m.group(base)
	return None


def _numeric(t, name, rule_name):
	if not t.is_numeric(name):
		raise YoinkError(f"{rule_name}: column '{name}' is not numeric")
	return t.cols[name]


def _find_or_fail(t, key, rule_name):
	found = t.find(key)
	if found is None:
		raise YoinkError(f"{rule_name}: no column '{key}'. Columns: {', '.join(t.names())}")
	return found


@rule_type("complex", "transform", {
	"re":   ("str",  "", "Real-part column. Leave re and im empty to find pairs automatically."),
	"im":   ("str",  "", "Imaginary-part column."),
	"name": ("str",  "", "Name of the new column (default: the shared base name)."),
	"keep": ("bool", False, "Keep the original real and imaginary columns."),
})
def _complex(t, keep, name, **parts):
	"""Combine real and imaginary columns into one complex column. Automatic pairing recognises
	re(X)/im(X), real(X)/imag(X), re_X/im_X, X_re/X_im and X_real/X_imag."""
	pairs = []
	if parts["re"] or parts["im"]:
		r_col = _find_or_fail(t, parts["re"], "complex")
		i_col = _find_or_fail(t, parts["im"], "complex")
		pairs.append((r_col, i_col, name or r_col))
	else:
		used = set()
		for col in t.names():
			for rp, ip in _CPLX_PATTERNS:
				base = _base(rp, col)
				if base is None or col in used:
					continue
				partner = next((c for c in t.names() if c not in used and c != col and _base(ip, c) == base), None)
				if partner and t.is_numeric(col) and t.is_numeric(partner):
					pairs.append((col, partner, base))
					used.update((col, partner))
					break
	for r_col, i_col, new in pairs:
		values = _numeric(t, r_col, "complex") + 1j * _numeric(t, i_col, "complex")
		index = t.names().index(r_col)
		unit = t.units.get(r_col)
		if not keep:
			t.drop(r_col)
			t.drop(i_col)
		t.insert(new, values, index, unit)
	return t


@rule_type("polar", "transform", {
	"mag":   ("str",  "", "Magnitude column. Leave mag and phase empty to find pairs automatically."),
	"phase": ("str",  "", "Phase column."),
	"name":  ("str",  "", "Name of the new column (default: the shared base name)."),
	"db":    ("str",  "auto", "Magnitude is in dB (20*log10): auto (from the unit, else the name), yes or no."),
	"deg":   ("str",  "auto", "Phase is in degrees: auto (from the unit, else the name; default degrees), yes or no."),
	"keep":  ("bool", False, "Keep the original magnitude and phase columns."),
})
def _polar(t, mag, phase, name, db, deg, keep):
	"""Combine magnitude and phase columns into one complex column. Automatic pairing recognises
	mag(X)/dB(X) with ang_deg(X)/ang_rad(X)/phase(X), and X_mag/X_db with X_phase/X_deg/X_rad."""
	pairs = []   # (mag col, phase col, new name, mag keyword, phase keyword)
	if mag or phase:
		m_col, p_col = _find_or_fail(t, mag, "polar"), _find_or_fail(t, phase, "polar")
		mk = _polar_parts(_POLAR_MAG, m_col) or ("", m_col)
		pk = _polar_parts(_POLAR_PHASE, p_col) or ("", p_col)
		pairs.append((m_col, p_col, name or mk[1], mk[0], pk[0]))
	else:
		used = set()
		for col in t.names():
			mp = _polar_parts(_POLAR_MAG, col)
			if not mp or col in used or not t.is_numeric(col):
				continue
			for c in t.names():
				pp = _polar_parts(_POLAR_PHASE, c)
				if c not in used and c != col and pp and pp[1] == mp[1] and t.is_numeric(c):
					pairs.append((col, c, mp[1], mp[0], pp[0]))
					used.update((col, c))
					break
	for m_col, p_col, new, mkw, pkw in pairs:
		# auto: the column's unit decides if it has one, else a dB / rad keyword in the name
		m_unit, p_unit = t.units.get(m_col, "").lower(), t.units.get(p_col, "").lower()
		if db != "auto":
			is_db = _to_bool(db)
		elif m_unit:
			is_db = m_unit == "db"
		else:
			is_db = mkw.lower() == "db" or bool(re.search(r"(?<![a-z])db(?![a-z])", m_col, re.IGNORECASE))
		if deg != "auto":
			is_deg = _to_bool(deg)
		elif p_unit in ("rad", "radian", "radians"):
			is_deg = False
		elif p_unit:
			is_deg = True
		else:
			is_deg = not ("rad" in pkw.lower() or re.search(r"(?<![a-z])(ang_)?rad(ians?)?(?![a-z])", p_col, re.IGNORECASE))
		magnitude = _numeric(t, m_col, "polar").real
		angle = _numeric(t, p_col, "polar").real
		if is_db:
			magnitude = 10 ** (magnitude / 20)
		if is_deg:
			angle = np.radians(angle)
		index = t.names().index(m_col)
		if not keep:
			t.drop(m_col)
			t.drop(p_col)
		t.insert(new, magnitude * np.exp(1j * angle), index)
	return t


@rule_type("scale", "transform", {
	"col":    ("list",  [], "Column(s) to scale, joined by +."),
	"factor": ("float", 1.0, "Multiply by this."),
	"offset": ("float", 0.0, "Then add this."),
	"unit":   ("str",   "", "New unit for the column(s), e.g. Hz after scaling GHz by 1e9."),
})
def _scale(t, col, factor, offset, unit):
	"""values * factor + offset, e.g. scale:col=Freq,factor=1e9,unit=Hz."""
	if not col:
		raise YoinkError("scale needs col=")
	for key in col:
		found = _find_or_fail(t, key, "scale")
		t.cols[found] = _numeric(t, found, "scale") * factor + offset
		if unit:
			t.units[found] = unit
	return t


@rule_type("drop", "transform", {
	"cols": ("list", [], "Columns to remove, joined by +."),
})
def _drop(t, cols):
	"""Remove columns. Missing columns are ignored."""
	for key in cols:
		found = t.find(key)
		if found is not None:
			t.drop(found)
	return t


@rule_type("select", "transform", {
	"cols": ("list", [], "Columns to keep, in this order, joined by +."),
})
def _select(t, cols):
	"""Keep only the listed columns, in the listed order."""
	found = [_find_or_fail(t, key, "select") for key in cols]
	t.cols = {k: t.cols[k] for k in found}
	t.units = {k: v for k, v in t.units.items() if k in t.cols}
	return t


@rule_type("expr", "transform", {
	"name": ("str", "", "Name of the new (or replaced) column."),
	"expr": ("str", "", "numpy expression. Columns are available by name if the name is an identifier, "
	                    "and always as col['name']. np is numpy."),
	"unit": ("str", "", "Unit of the new column."),
})
def _expr(t, name, expr, unit):
	"""Compute a column from others, e.g. expr:name=P,expr=V*I,unit=W."""
	if not name or not expr:
		raise YoinkError("expr needs name= and expr=")
	cols = {k: (v if isinstance(v, np.ndarray) else np.array(v)) for k, v in t.cols.items()}
	scope = {k: v for k, v in cols.items() if k.isidentifier()}
	scope.update(np=np, col=cols)
	try:
		values = np.asarray(eval(expr, {"__builtins__": {}}, scope))
	except Exception as e:
		raise YoinkError(f"expr '{expr}' failed: {e}")
	if values.ndim == 0:
		values = np.full(t.nrows(), values)
	if name in t.cols:
		t.cols[name] = values
		if unit:
			t.units[name] = unit
	else:
		t.insert(name, values, unit=unit or None)
	return t


# =============================================================================
# Running a pipeline

class Step:
	"""One resolved rule: a type, its full parameters, and a label for the record."""

	def __init__(self, rtype, params, label):
		self.type = rtype
		self.params = params
		self.label = label

	def __repr__(self):
		return f"<Step {self.label}>"


def run_steps(text, steps, renames=None):
	"""Apply resolved steps to text. Returns (Table, labels of the steps that ran)."""
	reads = [s for s in steps if s.type.kind == "read"]
	others = [s for s in steps if s.type.kind != "read"]
	read = reads[-1] if reads else Step(TYPES["read"], {}, "auto")
	table = read.type.run(text, read.params)
	applied = [read.label]
	for s in others:
		table = s.type.run(table, s.params)
		applied.append(s.label)
	if renames:
		rename_columns(table, map=renames, strict=True)
		applied.append("rename:map=" + "+".join(f"{a}:{b}" for a, b in renames.items()))
	# '/' is the group separator inside HDF5, so a name containing it would nest.
	for name in table.names():
		if "/" in name:
			new = table.rename(name, name.replace("/", "_"))
			warn(f"column '{name}' renamed to '{new}' ('/' cannot appear in a tome key)")
	return table, applied
