"""The reader, the rule types, and every built-in rule's [[examples]]."""

import numpy as np
import pytest

import yoink
from yoink import registry
from yoink.core import YoinkError


def builtin_rule_names():
	index = registry.Index([("builtin", registry.builtin_rules_dir())])
	return [e.name for e in index.all if e.kind == "rule"]


@pytest.mark.parametrize("name", builtin_rule_names())
def test_builtin_examples(name):
	results = yoink.check_examples(name)
	assert results, f"built-in rule '{name}' has no [[examples]]"
	for i, ok, msg in results:
		assert ok, f"{name} example {i}: {msg}"


def test_every_type_has_a_builtin_rule():
	index = registry.Index([("builtin", registry.builtin_rules_dir())])
	used = {e.target.type.name for e in index.all if e.kind == "rule"}
	assert set(yoink.TYPES) <= used


def test_auto_reads_types_and_keeps_header_lines():
	t = yoink.load(text="# note\nn,x,label,z\n1,1.5,a,1+2j\n2,,b,3-1j\n")
	assert t["n"].dtype == np.int64
	assert np.isnan(t["x"][1])
	assert t["label"] == ["a", "b"]
	assert t["z"].dtype.kind == "c"
	assert t.header_lines == ["# note"]


def test_trailing_delimiter_column_dropped():
	t = yoink.load(text="a,b,\n1,2,\n3,4,\n")
	assert t.names() == ["a", "b"]


def test_duplicate_and_blank_names():
	t = yoink.load(text="v,v,\n1,2,3\n")
	assert t.names() == ["v", "v_2", "col2"]


def test_utf16_and_latin1(isolated):
	(isolated / "u16.csv").write_text("Temp (°C)\tV\n1\t2\n", encoding="utf-16")
	(isolated / "l1.csv").write_bytes("Phase (°)\n1\n".encode("latin-1"))
	assert yoink.load("u16.csv", ["strip-units"]).units == {"Temp": "°C"}
	assert yoink.load("l1.csv", ["units"]).units == {"Phase": "°"}


def test_slash_in_names_replaced():
	t = yoink.load(text="V/I,b\n1,2\n")
	assert t.names() == ["V_I", "b"]


def test_last_read_rule_wins():
	t = yoink.load(text="junk\nt,v\n0,1\n", rules=["hfss", "skip-lines:n=1"])
	assert t.names() == ["t", "v"]


def test_params_and_args():
	t = yoink.load(text="a\nb\nt,v\n0,1\n", rules=["skip:n=2"])          # alias + short arg name
	assert t.names() == ["t", "v"]
	t = yoink.load(text="a\nb\nt,v\n0,1\n", rules=["skip-lines:skip=2"])  # the type's own name
	assert t.names() == ["t", "v"]


def test_explicit_complex_and_polar():
	t = yoink.load(text="a,b,m,p\n1,2,-20,90\n", rules=["complex:re=a,im=b,name=z", "polar:mag=m,phase=p,db=yes"])
	assert t.names() == ["z", "m"]
	assert t["z"][0] == 1 + 2j
	assert np.isclose(t["m"][0], 0.1j)


def test_polar_uses_units():
	t = yoink.load(text='"mag(Z) [dB]","phase(Z) [rad]"\n20,0\n', rules=["strip-units", "polar"])
	assert np.isclose(t["Z"][0], 10)


def test_inline_rule_and_rule_file(isolated):
	t = yoink.load(text="f\n2\n", rules=[{"type": "scale", "col": ["f"], "factor": 10}])
	assert t["f"][0] == 20
	(isolated / "mine.toml").write_text('type = "scale"\ncol = ["f"]\nfactor = 3\n', encoding="utf-8")
	assert yoink.load(text="f\n2\n", rules=["mine.toml"])["f"][0] == 6


@pytest.mark.parametrize("spec, message", [
	("nope", "unknown rule"),
	("skip-lines:m=3", "no parameter 'm'"),
	("skip-lines:n=abc", "parameter 'skip'"),
	("hfss:delimiter=tab", "cannot take parameters"),
	("scale", "needs col"),
	("select:cols=missing", "no column 'missing'"),
	("expr:name=x,expr=nothing + 1", "failed"),
])
def test_errors(spec, message):
	with pytest.raises(YoinkError, match=message):
		yoink.load(text="a,b\n1,2\n", rules=[spec])


def test_spec_parsing_keeps_commas_in_values():
	assert registry.parse_spec("polar:mag=dB(S(1,1)) [],phase=ang(S(1,1))") == \
		("polar", {"mag": "dB(S(1,1)) []", "phase": "ang(S(1,1))"})
