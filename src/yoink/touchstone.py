"""Finding S-parameters in a Table and writing them as Touchstone (.ts v2.0, or .sNp v1.1).

S-parameters are recognised whatever state the rules left them in:

	complex columns     S21, S(2,1), S[2,1], S2,1, S2_1, S_2_1, S10_1 (multi-digit ports need a
	                    separator), with an optional qualifier: St(2,1) (HFSS terminal), Sdd21 (mixed
	                    mode), and CST's mode numbers: S2(1),1(1)
	real/imaginary      re(S(2,1)), S21_re, S21 imag, real_S21, ...
	magnitude/phase     mag(S21), S21_mag, abs(S21)   with   ang_deg(S21), S21_phase, S21 (deg), ang_rad(S21), ...
	dB/phase            dB(S(2,1)), S21_dB, dB_S21    with the same phase columns

Units in the name ('[deg]') or the units table decide dB vs linear and degrees vs radians when the
name doesn't. Columns are grouped by their S prefix (S, St, Sdd, ...); when more than one group has
usable data, TouchstoneOptions.sparam (--sparam) picks one. The frequency column is the first one named freq / frequency / f (any case, units
allowed), or whatever --freq names.
"""

import re

import numpy as np

from .core import YoinkError, warn

FREQ_UNITS = {"hz": ("Hz", 1.0), "khz": ("kHz", 1e3), "mhz": ("MHz", 1e6), "ghz": ("GHz", 1e9), "thz": ("THz", 1e12)}

# Each alternative captures (row, column). Compact S21 only for single-digit ports.
# An S-parameter token: S plus an optional qualifier (the "family": St for HFSS terminal
# S-parameters, Sdd/Scc/Sdc/Scd for mixed mode, ...), then the two port numbers. In brackets any
# qualifier of up to three letters is accepted (Sxy(2,1)); without brackets only the known ones, so
# a column like Step12 isn't mistaken for S-parameters. A port may carry a mode number in
# parentheses, as CST writes it: S1(1),2(1).
_PORT = r"(\d+)(?:\(\d+\))?"
_QUALIFIER = r"(?:dd|dc|cd|cc|t|m|d|c)?"
_S_TOKEN = re.compile(rf"""
	(?<![A-Za-z0-9])
	(?:
		(?P<fam1>[Ss][A-Za-z]{{0,3}}?)\s*
		[\(\[\{{]\s*{_PORT}\s*[,;:_\s]\s*{_PORT}\s*[\)\]\}}]       # S(2,1) St(2,1) S[2,1] S(2;1) S(2 1)
	|
		(?P<fam2>[Ss]{_QUALIFIER})\s*
		(?:
			{_PORT}\s*[,;:_]\s*{_PORT}(?!\d)                           # S2,1 S2_1 S10_1 S1(1),2(1)
			| _(\d+)_(\d+)(?!\d)                                       # S_2_1 (after sanitize)
			| (\d)(\d)(?!\d)                                           # S21 St21 Sdd21 (single-digit ports)
		)
	)""", re.VERBOSE | re.IGNORECASE)
_UNIT_IN_NAME = re.compile(r"\[([^\[\]]*)\]")

_PART_WORDS = {
	"re": "re", "real": "re",
	"im": "im", "imag": "im", "imaginary": "im",
	"mag": "mag", "abs": "mag", "magnitude": "mag", "lin": "mag",
	"db": "db", "db20": "db", "dbmag": "db", "magdb": "db",
	"ang": "deg", "angle": "deg", "angdeg": "deg", "cangdeg": "deg", "phase": "deg", "phasedeg": "deg",
	"deg": "deg", "degrees": "deg", "arg": "deg", "argdeg": "deg",
	"angrad": "rad", "cangrad": "rad", "phaserad": "rad", "rad": "rad", "radians": "rad", "argrad": "rad",
}

_FREQ_NAME = re.compile(r"\s*(freq(uency)?|f)(?![a-z]).*", re.IGNORECASE)
_FREQ_UNIT_IN_NAME = re.compile(r"(?<![a-z])(thz|ghz|mhz|khz|hz)(?![a-z])", re.IGNORECASE)


class TouchstoneOptions:
	"""What to write. Mirrors the CLI's touchstone options."""

	def __init__(self, freq=None, freq_unit=None, z0=50.0, data_format="RI", fill="none", sparam=None):
		self.freq = freq                # frequency column (default: detected)
		self.freq_unit = freq_unit      # unit of that column's values (default: from the table)
		self.z0 = float(z0)             # reference impedance, ohms
		self.data_format = data_format.upper()   # RI, MA or DB
		self.fill = fill                # none, reciprocal, symmetric or zero: what to do with missing S-parameters
		self.sparam = sparam            # which S family to write (S, St, Sdd, ...) when there are several


class Network:
	"""Frequencies, their unit, and an (n_freq, n_ports, n_ports) complex S matrix."""

	def __init__(self, freq, unit, s, sources, family="S"):
		self.freq = freq
		self.unit = unit
		self.s = s
		self.sources = sources   # (i, j) -> description of the columns used, for messages
		self.family = family     # the S prefix the data came from (S, St, Sdd, ...)
		self.notes = []          # assumptions made while filling missing S-parameters

	@property
	def nports(self):
		return self.s.shape[1]


def _classify(name, unit):
	"""(family, i, j, part) for an S-parameter column name, or None. part is '' for a bare name;
	family is the S prefix as written (S, St, Sdd, ...)."""
	m = _S_TOKEN.search(name)
	if not m:
		return None
	fam = m.group("fam1") or m.group("fam2")
	digits = [g for i, g in enumerate(m.groups(), 1) if g is not None and i not in
			  (_S_TOKEN.groupindex["fam1"], _S_TOKEN.groupindex["fam2"])]
	i, j = int(digits[0]), int(digits[1])
	rest = name[:m.start()] + " " + name[m.end():]
	in_name_unit = _UNIT_IN_NAME.search(rest)
	unit = (in_name_unit.group(1) if in_name_unit else "") or unit
	rest = _UNIT_IN_NAME.sub(" ", rest)
	word = re.sub(r"[^a-z0-9]", "", rest.lower())
	if word and word not in _PART_WORDS:
		# A trailing unit in parentheses, e.g. 'S21 (deg)', or a word we don't know.
		paren = re.fullmatch(r"\s*\(\s*([^()]*)\s*\)\s*", rest)
		if paren:
			unit, word = paren.group(1), ""
		else:
			return None
	part = _PART_WORDS.get(word, "")
	u = unit.strip().lower()
	if part in ("", "mag") and u == "db":
		part = "db"
	elif part in ("", "deg") and u in ("rad", "radian", "radians"):
		part = "rad"
	elif part == "" and u in ("deg", "degree", "degrees"):
		part = "deg"
	return fam, i, j, part


def _complete(p):
	return "complex" in p or ("re" in p and "im" in p) or \
		(("mag" in p or "db" in p) and ("deg" in p or "rad" in p))


def _find_freq(table, opts, warn=warn):
	if opts.freq:
		col = table.find(opts.freq)
		if col is None:
			raise YoinkError(f"no frequency column '{opts.freq}'. Columns: {', '.join(table.names())}")
	else:
		col = next((n for n in table.names() if _FREQ_NAME.fullmatch(n) and table.is_numeric(n)), None)
		if col is None:
			raise YoinkError("could not find a frequency column (named freq, frequency or f); "
							 "name one with --freq")
	if not table.is_numeric(col):
		raise YoinkError(f"frequency column '{col}' is not numeric")

	unit = opts.freq_unit or table.units.get(col) or (m.group(1) if (m := _FREQ_UNIT_IN_NAME.search(col)) else "")
	if not unit:
		warn(f"frequency column '{col}' has no unit; assuming Hz (use --freq-unit to say otherwise)")
		unit = "Hz"
	if unit.strip().lower() not in FREQ_UNITS:
		raise YoinkError(f"frequency unit '{unit}' is not one Touchstone supports (Hz, kHz, MHz, GHz, THz); "
						 "use --freq-unit or a scale rule")
	return col, FREQ_UNITS[unit.strip().lower()][0], np.real(table.cols[col]).astype(float)


def find_network(table, opts=None, quiet=False):
	"""Assemble the S matrix from whatever S-parameter columns the table has."""
	opts = opts or TouchstoneOptions()
	if quiet:
		def warn(msg):
			pass
	else:
		from .core import warn
	f_col, unit, freq = _find_freq(table, opts, warn)

	families = {}   # casefolded family -> {"name": as written, "parts": {(i, j): {part: column}}}
	for name in table.names():
		if name == f_col or not table.is_numeric(name):
			continue
		c = _classify(name, table.units.get(name, ""))
		if c is None:
			continue
		fam, i, j, part = c
		if part == "" and table.cols[name].dtype.kind != "c":
			warn(f"column '{name}' looks like an S-parameter but is real-valued with no re/im/mag/dB/phase "
				 "marker; ignored")
			continue
		family = families.setdefault(fam.casefold(), {"name": fam, "parts": {}})
		slot = family["parts"].setdefault((i, j), {})
		key = part or "complex"
		if key in slot:
			warn(f"columns '{slot[key]}' and '{name}' both look like {fam}{i}{j} ({key}); using '{slot[key]}'")
			continue
		slot[key] = name
	if not families:
		raise YoinkError("no S-parameter columns found (expected names like S21, S(2,1), St(2,1), re(S21), "
						 f"S21_dB, ...). Columns: {', '.join(table.names())}")
	
	if opts.sparam:
		chosen = families.get(opts.sparam.casefold())
		if chosen is None:
			raise YoinkError(f"no '{opts.sparam}' S-parameters; found: {', '.join(f['name'] for f in families.values())}")
	else:
		usable = [f for f in families.values() if any(_complete(p) for p in f["parts"].values())]
		if len(usable) > 1:
			found = "; ".join(f"{f['name']} ({len(f['parts'])} entries)" for f in usable)
			raise YoinkError(f"found several kinds of S-parameters: {found}. Choose one with --sparam "
							 f"(e.g. --sparam {usable[0]['name']})")
		chosen = usable[0] if usable else next(iter(families.values()))
	family_name, parts = chosen["name"], chosen["parts"]

	values, sources, incomplete = {}, {}, []
	for (i, j), p in sorted(parts.items()):
		if "complex" in p:
			values[i, j], sources[i, j] = table.cols[p["complex"]], p["complex"]
		elif "re" in p and "im" in p:
			values[i, j] = np.real(table.cols[p["re"]]) + 1j * np.real(table.cols[p["im"]])
			sources[i, j] = f"{p['re']} + j {p['im']}"
		elif ("mag" in p or "db" in p) and ("deg" in p or "rad" in p):
			mag = np.real(table.cols[p["mag"]]) if "mag" in p else 10 ** (np.real(table.cols[p["db"]]) / 20)
			ang_col = p.get("deg") or p.get("rad")
			ang = np.real(table.cols[ang_col])
			if "deg" in p:
				ang = np.radians(ang)
			values[i, j] = mag * np.exp(1j * ang)
			sources[i, j] = f"{p.get('mag') or p.get('db')} / {ang_col}"
		else:
			incomplete.append(f"{family_name}{i}{j} ({', '.join(p.values())})")
	if incomplete:
		warn("S-parameters without enough columns to make complex values (need re+im, or magnitude/dB + phase), "
			 f"skipped: {'; '.join(incomplete)}")
	if not values:
		raise YoinkError("found S-parameter columns, but none with both parts: " + "; ".join(incomplete))

	nports = max(max(i, j) for i, j in values)
	if min(min(i, j) for i, j in values) < 1:
		raise YoinkError("S-parameter port numbers start at 1")
	def label(i, j):
		return f"{family_name}{i}{j}" if max(i, j) < 10 else f"{family_name}{i}_{j}"
	
	missing = [(i, j) for i in range(1, nports + 1) for j in range(1, nports + 1) if (i, j) not in values]
	filled = []
	if missing and opts.fill in ("reciprocal", "symmetric"):
		for i, j in list(missing):
			if (j, i) in values:
				values[i, j], sources[i, j] = values[j, i], f"= {label(j, i)} (reciprocal)"
				filled.append(f"{label(i, j)} = {label(j, i)}")
		if opts.fill == "symmetric" and nports == 2:   # a symmetric two-port: S22 = S11
			for i, j in ((1, 1), (2, 2)):
				o = 3 - i
				if (i, j) not in values and (o, o) in values:
					values[i, j], sources[i, j] = values[o, o], f"= {label(o, o)} (symmetric)"
					filled.append(f"{label(i, j)} = {label(o, o)}")
		missing = [m for m in missing if m not in values]
		if filled:
			warn(f"--ts-fill {opts.fill} assumed {', '.join(filled)}")
	if missing:
		names = ", ".join(label(i, j) for i, j in missing)
		if opts.fill != "zero":
			if opts.fill == "none":
				hint = (" Use --ts-fill reciprocal (Sij = Sji), symmetric (also S22 = S11, e.g. for a line or "
						"a through), or zero.")
			elif opts.fill == "symmetric" and nports != 2:
				hint = " symmetric only fills the diagonal of a 2-port; --ts-fill zero fills the rest with 0."
			else:
				hint = " --ts-fill symmetric or zero can fill the rest."
			raise YoinkError(f"a {nports}-port Touchstone needs every S-parameter; missing {names}.{hint}")
		warn(f"missing {names}; written as 0")
		for m in missing:
			values[m], sources[m] = np.zeros(len(freq), dtype=complex), "0 (filled)"
	
	s = np.zeros((len(freq), nports, nports), dtype=complex)
	for (i, j), v in values.items():
		s[:, i - 1, j - 1] = v

	if np.any(~np.isfinite(freq)) or np.any(~np.isfinite(s)):
		raise YoinkError("frequency or S-parameter data contain NaN or inf, which Touchstone cannot hold; "
						 "remove those rows first")
	if len(freq) > 1:
		if np.any(np.diff(freq) == 0):
			raise YoinkError("frequencies repeat. Exports with several sweeps (e.g. a swept design variable) "
							 "need splitting into one file per sweep first")
		if np.any(np.diff(freq) < 0):
			warn("frequencies were not in increasing order; sorted")
			order = np.argsort(freq)
			freq, s = freq[order], s[order]
	net = Network(freq, unit, s, sources, family_name)
	if filled:
		net.notes.append(f"assumed by --ts-fill {opts.fill}: {', '.join(filled)}")
	if missing:
		net.notes.append(f"not in the source, written as 0: {', '.join(label(i, j) for i, j in missing)}")
	return net


def _num(x):
	"""Shortest text that reads back as exactly the same float (1.0 -> '1')."""
	x = float(x)
	if x == 0:
		return "0"
	return str(int(x)) if x.is_integer() and abs(x) < 1e15 else repr(x)


def _pairs(values, fmt):
	if fmt == "RI":
		a, b = values.real, values.imag
	elif fmt == "MA":
		a, b = np.abs(values), np.degrees(np.angle(values))
	elif fmt == "DB":
		with np.errstate(divide="ignore"):
			a, b = 20 * np.log10(np.abs(values)), np.degrees(np.angle(values))
		a = np.where(np.isfinite(a), a, -999.0)   # |S| = 0: -inf dB has no Touchstone spelling
	else:
		raise YoinkError(f"data format must be RI, MA or DB, got '{fmt}'")
	return [f"{_num(x)} {_num(y)}" for x, y in zip(a, b)]


def _data_lines(net, fmt):
	"""Network data lines, v1.1 layout (also valid for v2.0 with 21_12 two-port order)."""
	n = net.nports
	lines = []
	for k, f in enumerate(net.freq):
		m = net.s[k]
		fstr = _num(f)
		if n == 1:
			lines.append(f"{fstr} {_pairs(m[0:1, 0], fmt)[0]}")
		elif n == 2:   # S11 S21 S12 S22 on one line
			lines.append(f"{fstr} " + " ".join(_pairs(np.array([m[0, 0], m[1, 0], m[0, 1], m[1, 1]]), fmt)))
		else:          # row by row, at most four pairs per line
			for i in range(n):
				row = _pairs(m[i, :], fmt)
				chunks = [row[c:c + 4] for c in range(0, n, 4)]
				for c, chunk in enumerate(chunks):
					lead = fstr if (i == 0 and c == 0) else " " * len(fstr)
					lines.append(f"{lead} " + " ".join(chunk))
	return lines


def write_touchstone(table, path, opts=None, version=2, comments=()):
	"""Write .ts (Touchstone 2.0, version=2) or .sNp (Touchstone 1.1, version=1). Returns the Network."""
	opts = opts or TouchstoneOptions()
	net = find_network(table, opts)
	fmt = opts.data_format
	option_line = f"# {net.unit} S {fmt} R {opts.z0:g}"
	out = [f"! {c}" for c in comments]
	if net.family != "S":
		out.append(f"! S-parameters from the {net.family} columns")
	out += [f"! {n}" for n in net.notes]
	if version == 2:
		out += ["[Version] 2.0", option_line, f"[Number of Ports] {net.nports}"]
		if net.nports == 2:
			out.append("[Two-Port Data Order] 21_12")
		out += [f"[Number of Frequencies] {len(net.freq)}", "[Network Data]"]
		out += _data_lines(net, fmt)
		out.append("[End]")
	else:
		out.append(option_line)
		out += _data_lines(net, fmt)
	with open(path, "w", encoding="utf-8", newline="\n") as f:
		f.write("\n".join(out) + "\n")
	return net


def count_ports(table, opts=None):
	"""Number of ports the table's S-parameters describe (for naming .sNp files). Quiet: the
	warnings come when the file is written."""
	return find_network(table, opts, quiet=True).nports
