"""Finding, loading and resolving rules and aliases.

A rule is a TOML file named <rule-name>.toml that picks a rule type and sets its parameters:

	description = "Skip the first n lines, whatever they contain, then parse normally."
	type = "read"
	aliases = ["skip"]        # other names for this rule (optional)
	args = { n = "skip" }     # short names for parameters on the command line (optional)
	skip = 0                  # any other key is a parameter of the type

A rule of type "chain" runs other rules: rules = ["auto", "strip-units", { rule = "scale", ... }].

Rule folders are searched in this order, first match wins:

	1. env      Folders in the YOINK_RULES environment variable (os.pathsep separated)
	2. project  .yoink/rules in the current folder or any parent
	3. user     Your personal rules folder (see user_rules_dir())
	4. <pack>   Rule packs installed from PyPI, registered under the "yoink.rules" entry point
	5. builtin  Rules shipped with yoink

Each folder may also hold an aliases.toml mapping extra names to rule specs:

	RigolScope = "skip-header-comments"
	KeysightScope = ["units-row", "rename:map=x-axis:time"]
"""

import difflib
import json
import os
import re
import sys
import tomllib
from importlib import resources
from importlib.metadata import entry_points
from pathlib import Path

from .core import TYPES, Step, YoinkError, decode_text

ENTRY_POINT_GROUP = "yoink.rules"
ALIAS_FILE = "aliases.toml"
RESERVED = {"description", "type", "aliases", "args", "examples", "rules"}


# =============================================================================
# Where rules live

def user_rules_dir():
	"""Platform-appropriate personal rules folder."""
	if sys.platform == "win32":
		base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
	else:
		base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
	return Path(base) / "yoink" / "rules"


def project_rules_dir(start=None):
	"""Nearest .yoink/rules folder at or above the current directory, or None."""
	here = Path(start or os.getcwd()).resolve()
	for d in (here, *here.parents):
		cand = d / ".yoink" / "rules"
		if cand.is_dir():
			return cand
	return None


def builtin_rules_dir():
	return resources.files("yoink") / "rules"


def _pack_dirs():
	"""(pack name, directory) for each installed rule pack.

	A pack registers in its pyproject.toml:
		[project.entry-points."yoink.rules"]
		mypack = "mypack_package"           # a package whose folder holds the .toml files
	The entry point may also name a str/Path attribute or a function returning a directory.
	"""
	out = []
	for ep in entry_points(group=ENTRY_POINT_GROUP):
		try:
			obj = ep.load()
			if callable(obj):
				obj = obj()
			if hasattr(obj, "__path__") or hasattr(obj, "__file__"):
				obj = resources.files(obj)
			out.append((ep.name, Path(str(obj)) if isinstance(obj, str) else obj))
		except Exception as e:  # a broken pack shouldn't break yoink
			print(f"yoink: skipping rule pack '{ep.name}': {e}", file=sys.stderr)
	return out


def rule_sources():
	"""Ordered list of (source label, directory). Directories may not exist."""
	sources = []
	env = os.environ.get("YOINK_RULES")
	if env:
		sources.extend(("env", Path(d)) for d in env.split(os.pathsep) if d)
	proj = project_rules_dir()
	if proj:
		sources.append(("project", proj))
	sources.append(("user", user_rules_dir()))
	sources.extend(_pack_dirs())
	sources.append(("builtin", builtin_rules_dir()))
	return sources


# =============================================================================
# Rule files

class RuleFile:
	"""A loaded, validated rule."""

	def __init__(self, name, data, path=None, source="file"):
		self.name = name
		self.data = data
		self.path = path
		self.source = source
		where = f"rule '{name}'" + (f" ({path})" if path else "")

		tname = data.get("type")
		if not isinstance(tname, str) or tname not in TYPES:
			raise YoinkError(f"{where}: 'type' must be one of {', '.join(TYPES)} (got {tname!r})")
		self.type = TYPES[tname]
		self.description = str(data.get("description", ""))

		aliases = data.get("aliases", [])
		if isinstance(aliases, str):
			aliases = [aliases]
		if not isinstance(aliases, list) or not all(isinstance(a, str) and a for a in aliases):
			raise YoinkError(f"{where}: 'aliases' must be a list of names")
		self.aliases = aliases

		args = data.get("args", {})
		if not isinstance(args, dict) or not all(isinstance(v, str) for v in args.values()):
			raise YoinkError(f"{where}: 'args' must be a table of short_name = \"parameter\"")
		for short, param in args.items():
			if param not in self.type.params:
				raise YoinkError(f"{where}: args maps '{short}' to '{param}', which type '{tname}' does not have")
		self.args = args

		if self.type.name == "chain":
			steps = data.get("rules")
			if not isinstance(steps, list) or not steps or not all(isinstance(s, (str, dict)) for s in steps):
				raise YoinkError(f"{where}: a chain needs rules = [\"rule\", {{ rule = \"other\", param = 1 }}, ...]")
		elif "rules" in data:
			raise YoinkError(f"{where}: only chain rules have 'rules'")

		self.params = {}
		for key, value in data.items():
			if key in RESERVED:
				continue
			if self.type.name == "chain":
				raise YoinkError(f"{where}: unknown key '{key}' (a chain only has description, aliases, rules, examples)")
			self.params[key] = self.type.coerce(key, value, where)

		examples = data.get("examples", [])
		if not isinstance(examples, list) or not all(isinstance(e, dict) for e in examples):
			raise YoinkError(f"{where}: examples must be [[examples]] tables")
		self.examples = examples


def load_rule_file(path, name=None, source="file"):
	path = Path(str(path)) if not hasattr(path, "read_bytes") else path
	try:
		data = tomllib.loads(decode_text(path.read_bytes()))
	except tomllib.TOMLDecodeError as e:
		raise YoinkError(f"invalid TOML in {path}: {e}")
	except OSError as e:
		raise YoinkError(f"could not read rule file {path}: {e}")
	return RuleFile(name or Path(str(path)).stem, data, str(path), source)


def read_aliases(path):
	"""{alias name: [spec, ...]} from an aliases.toml."""
	path = Path(str(path)) if not hasattr(path, "read_bytes") else path
	try:
		data = tomllib.loads(decode_text(path.read_bytes()))
	except tomllib.TOMLDecodeError as e:
		raise YoinkError(f"invalid TOML in {path}: {e}")
	out = {}
	for name, specs in data.items():
		if isinstance(specs, (str, dict)):
			specs = [specs]
		if not isinstance(specs, list) or not specs or not all(isinstance(s, (str, dict)) for s in specs):
			raise YoinkError(f"{path}: alias '{name}' must be a rule spec or a list of them")
		out[name] = specs
	return out


def _toml_key(k):
	return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def _toml_value(v):
	if isinstance(v, bool):
		return "true" if v else "false"
	if isinstance(v, (int, float)):
		return repr(v)
	if isinstance(v, str):
		return json.dumps(v, ensure_ascii=False)
	if isinstance(v, list):
		return "[" + ", ".join(_toml_value(x) for x in v) + "]"
	if isinstance(v, dict):
		return "{ " + ", ".join(f"{_toml_key(str(k))} = {_toml_value(x)}" for k, x in v.items()) + " }"
	raise YoinkError(f"cannot write {v!r} to TOML")


def write_aliases(path, aliases):
	"""Rewrite an aliases.toml. Comments in the file are not preserved."""
	path = Path(path)
	path.parent.mkdir(parents=True, exist_ok=True)
	lines = ["# yoink aliases: name = rule spec, or a list of specs applied in order.",
			 "# Managed by 'yoink --alias' / 'yoink --unalias'; edits by hand are fine, but comments are not kept.", ""]
	for name, specs in aliases.items():
		value = specs[0] if len(specs) == 1 else specs
		lines.append(f"{_toml_key(name)} = {_toml_value(value)}")
	path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# =============================================================================
# Specs

# A spec is "name" or "name:key=value,key=value". Commas only split parameters when followed by
# "word=", so values such as dB(S(1,1)) survive.
_PARAM_SPLIT = re.compile(r",(?=\s*[A-Za-z_][\w-]*\s*=)")


def parse_spec(spec):
	"""Return (name, {param: raw value}) for a string or {rule = ..., ...} spec."""
	if isinstance(spec, dict):
		spec = dict(spec)
		if "rule" not in spec:
			raise YoinkError(f"rule spec {spec} needs a 'rule' key (or 'type' for an inline rule)")
		return str(spec.pop("rule")), spec
	name, _, rest = str(spec).partition(":")
	params = {}
	if rest.strip():
		for part in _PARAM_SPLIT.split(rest):
			key, sep, value = part.partition("=")
			if not sep:
				raise YoinkError(f"bad parameter '{part}' in rule '{spec}' (expected key=value)")
			params[key.strip()] = value.strip()
	return name.strip(), params


def _label(name, raw):
	if not raw:
		return name
	def fmt(v):
		if isinstance(v, dict):
			return "+".join(f"{a}:{b}" for a, b in v.items())
		if isinstance(v, list):
			return "+".join(map(str, v))
		return str(v)
	return name + ":" + ",".join(f"{k}={fmt(v)}" for k, v in raw.items())


def _is_rule_path(spec):
	return isinstance(spec, str) and (spec.lower().endswith(".toml") or os.path.isfile(spec))


# =============================================================================
# The index of everything that can be named

class Entry:
	def __init__(self, name, kind, source, target, path=None):
		self.name = name        # as written
		self.kind = kind        # "rule", "alias" (declared in a rule file) or "alias-file"
		self.source = source    # source label
		self.target = target    # RuleFile, or list of specs for an aliases.toml entry
		self.path = path
		self.shadowed = False


class Index:
	"""Every rule and alias from every source. Names are case-insensitive; the first source wins."""

	def __init__(self, sources=None):
		self.entries = {}   # casefolded name -> winning Entry
		self.all = []       # every Entry, including shadowed ones, in source order
		self.errors = []    # (source, path, message) for files that failed to load
		self.sources = rule_sources() if sources is None else sources
		for label, d in self.sources:
			if not d.is_dir():
				continue
			rules = []
			for f in sorted(d.iterdir(), key=lambda p: p.name.lower()):
				if not f.name.lower().endswith(".toml") or f.name.lower() == ALIAS_FILE:
					continue
				try:
					rules.append(load_rule_file(f, source=label))
				except YoinkError as e:
					self.errors.append((label, str(f), str(e)))
			for rf in rules:
				self._add(Entry(rf.name, "rule", label, rf, rf.path))
			for rf in rules:
				for a in rf.aliases:
					if a.casefold() == rf.name.casefold():
						continue   # names are case-insensitive already
					self._add(Entry(a, "alias", label, rf, rf.path))
			alias_path = d / ALIAS_FILE
			if alias_path.is_file():
				try:
					for name, specs in read_aliases(alias_path).items():
						self._add(Entry(name, "alias-file", label, specs, str(alias_path)))
				except YoinkError as e:
					self.errors.append((label, str(alias_path), str(e)))

	def _add(self, entry):
		key = entry.name.casefold()
		if key in self.entries:
			entry.shadowed = True
		else:
			self.entries[key] = entry
		self.all.append(entry)

	def get(self, name):
		entry = self.entries.get(name.casefold())
		if entry is None:
			for _source, path, msg in self.errors:
				if Path(path).stem.casefold() == name.casefold():
					raise YoinkError(f"rule '{name}' could not be loaded: {msg}")
			close = difflib.get_close_matches(name.casefold(), list(self.entries), n=3)
			hint = f" Did you mean: {', '.join(self.entries[c].name for c in close)}?" if close else ""
			raise YoinkError(f"unknown rule or alias '{name}'.{hint} (see yoink --list)")
		return entry

	def resolve(self, spec, _depth=0):
		"""Expand a spec (name, name:params, path to a .toml, or dict) into a list of Steps."""
		if _depth > 20:
			raise YoinkError(f"rules nest too deeply (circular chain or alias?) at '{spec}'")
		if isinstance(spec, dict) and "type" in spec:
			return self._expand(RuleFile("<inline>", spec), {}, _depth)
		if _is_rule_path(spec):
			if not os.path.isfile(spec):
				raise YoinkError(f"rule file not found: {spec}")
			return self._expand(load_rule_file(spec), {}, _depth)
		name, raw = parse_spec(spec)
		entry = self.get(name)
		if isinstance(entry.target, RuleFile):
			return self._expand(entry.target, raw, _depth, label_name=name)
		if raw and len(entry.target) == 1:
			# An alias for one rule passes its parameters through, so the rule's args still apply.
			sub_name, sub_raw = parse_spec(entry.target[0])
			return self.resolve({"rule": sub_name, **sub_raw, **raw}, _depth + 1)
		steps = [s for sub in entry.target for s in self.resolve(sub, _depth + 1)]
		return self._with_params(steps, raw, entry.name)

	def _expand(self, rf, raw, depth, label_name=None):
		if rf.type.name == "chain":
			steps = [s for sub in rf.data["rules"] for s in self.resolve(sub, depth + 1)]
			return self._with_params(steps, raw, rf.name)
		explicit = {}
		for key, value in raw.items():
			param = rf.args.get(key, key)
			explicit[param] = rf.type.coerce(param, value, f"rule '{rf.name}'")
		return [Step(rf.type, {**rf.params, **explicit}, _label(label_name or rf.name, raw))]

	@staticmethod
	def _with_params(steps, raw, name):
		if not raw:
			return steps
		if len(steps) != 1:
			raise YoinkError(f"'{name}' expands to {len(steps)} rules, so it cannot take parameters; "
							 "give the parameters to the individual rule instead")
		s = steps[0]
		extra = {k: s.type.coerce(k, v, f"'{name}'") for k, v in raw.items()}
		return [Step(s.type, {**s.params, **extra}, _label(name, raw))]
