"""The command line: converting files, and managing rules and aliases."""

import json

import numpy as np
import pytest

import yoink
from yoink import registry
from yoink.cli import main


# ----------------------------------------------------------------------------- converting

def test_default_tome(hfss_csv):
	from stardust.tome import tome_to_dict
	assert main([str(hfss_csv), "-r", "HFSS"]) == 0
	d = tome_to_dict(str(hfss_csv.with_suffix(".tome")))
	assert d["columns"] == ["Freq", "S11", "S21"]
	assert d["units"] == {"Freq": "GHz"}
	assert np.allclose(d["data"]["S21"], [0.5 + 0.1j, 0.6 - 0.2j, 0.7])
	assert d["meta"]["rules"] == ["auto", "strip-units", "complex", "polar", "sparam-names"]
	assert d["meta"]["source_file"] == str(hfss_csv.resolve())


def test_header_lines_kept(scope_csv):
	from stardust.tome import tome_to_dict
	assert main([str(scope_csv)]) == 0
	d = tome_to_dict(str(scope_csv.with_suffix(".tome")))
	assert d["meta"]["header_lines"] == ["# Instrument: FooScope 3000", "# Timebase: 1us/div"]


def test_npz(scope_csv):
	assert main([str(scope_csv), "-r", "units", "-o", "out.npz"]) == 0
	z = np.load("out.npz", allow_pickle=False)
	assert set(z.files) == {"Time", "CH1", "CH2", "__yoink__"}
	info = json.loads(str(z["__yoink__"]))
	assert info["columns"] == ["Time", "CH1", "CH2"] and info["units"]["CH1"] == "V"


def test_npz_column_named_file(isolated):
	(isolated / "a.csv").write_text("file,status\n7,ok\n", encoding="utf-8")
	assert main(["a.csv", "-f", "npz"]) == 0
	z = np.load("a.npz", allow_pickle=False)
	assert z["file"][0] == 7 and z["status"][0] == "ok"


def test_overwrite_protection(scope_csv, capsys):
	assert main([str(scope_csv)]) == 0
	assert main([str(scope_csv)]) == 1
	assert "already exists" in capsys.readouterr().err
	assert main([str(scope_csv), "-F"]) == 0


def test_several_formats_and_inputs(hfss_csv, scope_csv, isolated):
	(isolated / "out").mkdir()
	assert main(["*.csv", "-o", "out", "-f", "tome", "npz", "-q"]) == 0
	assert sorted(p.name for p in (isolated / "out").iterdir()) == \
		["scope.npz", "scope.tome", "sweep.npz", "sweep.tome"]


def test_dry_run_writes_nothing(scope_csv, isolated, capsys):
	assert main([str(scope_csv), "-n"]) == 0
	assert "CH1 (V)" in capsys.readouterr().out
	assert not list(isolated.glob("*.tome"))


def test_rename_option(scope_csv):
	t_path = scope_csv.with_suffix(".tome")
	assert main([str(scope_csv), "-r", "units", "--rename", "CH1=signal"]) == 0
	from stardust.tome import tome_to_dict
	assert tome_to_dict(str(t_path))["columns"] == ["Time", "signal", "CH2"]


def test_graf(hfss_csv):
	graf = pytest.importorskip("graf")
	import matplotlib
	matplotlib.use("Agg")
	assert main([str(hfss_csv), "-r", "hfss", "-f", "graf", "-y", "S21:db", "S11:phase", "--title", "T"]) == 0
	fig = graf.load_graf(str(hfss_csv.with_suffix(".graf")))
	ax = fig.axes[0]
	assert [l.get_label() for l in ax.get_lines()] == ["|S21| (dB)", "arg(S11) (deg)"]
	assert ax.get_xlabel() == "Freq (GHz)"
	assert np.allclose(ax.get_lines()[1].get_ydata(), [90, 0, 180])


def test_graf_overrides(scope_csv):
	graf = pytest.importorskip("graf")
	import matplotlib
	matplotlib.use("Agg")
	assert main([str(scope_csv), "-r", "units", "-o", "s.graf", "--subplots", "--legend", "A", "B",
				 "--ylabel", "a", "b", "--xlabel", "t", "--logx"]) == 0
	fig = graf.load_graf("s.graf")
	assert [a.get_ylabel() for a in fig.axes] == ["a", "b"]
	assert fig.axes[-1].get_xlabel() == "t" and fig.axes[0].get_xscale() == "log"


def test_graf_bad_column(scope_csv, capsys):
	pytest.importorskip("graf")
	assert main([str(scope_csv), "-f", "graf", "-y", "nope"]) == 1
	assert "no column 'nope'" in capsys.readouterr().err


def test_api_save_roundtrip(hfss_csv, isolated):
	t = yoink.load(hfss_csv, ["hfss"])
	yoink.save(t, isolated / "api.npz")
	assert json.loads(str(np.load(isolated / "api.npz")["__yoink__"]))["meta"]["rules"][0] == "auto"


# ----------------------------------------------------------------------------- managing rules

def user_dir():
	return registry.user_rules_dir()


def test_alias_lifecycle(scope_csv, capsys):
	assert main(["--alias", "FooScope", "header-comments", "units"]) == 0
	assert 'FooScope = ["header-comments", "units"]' in (user_dir() / "aliases.toml").read_text(encoding="utf-8")
	t = yoink.load(scope_csv, ["fooscope"])            # case-insensitive
	assert t.names() == ["Time", "CH1", "CH2"]
	assert main(["--alias", "FooScope", "auto"]) == 2   # exists
	assert main(["--alias", "FooScope", "auto", "--force"]) == 0
	assert main(["--unalias", "fooscope"]) == 0
	assert main(["--alias", "auto", "skip-lines"]) == 2  # a rule's name
	assert main(["--alias", "Bad", "nope"]) == 2          # spec must resolve
	assert "Bad" not in (user_dir() / "aliases.toml").read_text(encoding="utf-8")


def test_single_rule_alias_passes_params():
	assert main(["--alias", "Tek", "skip-lines"]) == 0
	assert yoink.load(text="a\nb\nt,v\n0,1\n", rules=["Tek:n=2"]).names() == ["t", "v"]


def test_project_alias_and_rule_shadow_builtin(isolated):
	assert main(["--alias", "P", "whitespace", "--project"]) == 0
	assert (isolated / ".yoink" / "rules" / "aliases.toml").is_file()
	(isolated / ".yoink" / "rules" / "auto.toml").write_text('type = "read"\nheader = "no"\n', encoding="utf-8")
	assert yoink.load(text="a,b\n1,2\n").names() == ["col0", "col1"]


def test_new_templates_load(isolated):
	from yoink.core import TYPES
	for tname in TYPES:
		assert main(["--new", f"t_{tname}", "--type", tname]) == 0
		registry.load_rule_file(user_dir() / f"t_{tname}.toml")   # the template is a valid rule
	assert main(["--new", "t_read"]) == 2                          # exists
	assert yoink.load(text="a,b\n1,2\n", rules=["t_chain"]).names() == ["a", "b"]


def test_add_rule_and_aliases(isolated, capsys):
	share = isolated / "share"
	share.mkdir()
	(share / "lab.toml").write_text('type = "read"\naliases = ["LabScope"]\nunits_row = true\n', encoding="utf-8")
	(share / "aliases.toml").write_text('Tek = "skip-lines:n=15"\n', encoding="utf-8")
	(share / "bad.toml").write_text('type = "nope"\n', encoding="utf-8")
	assert main(["--add", str(share / "lab.toml"), str(share / "aliases.toml"), str(share / "bad.toml")]) == 1
	assert (user_dir() / "lab.toml").is_file() and not (user_dir() / "bad.toml").exists()
	assert yoink.load(text="t,v\ns,V\n0,1\n", rules=["labscope"]).units == {"t": "s", "v": "V"}
	assert registry.read_aliases(user_dir() / "aliases.toml") == {"Tek": ["skip-lines:n=15"]}


def test_broken_rule_reported_by_name(isolated):
	d = isolated / ".yoink" / "rules"
	d.mkdir(parents=True)
	(d / "broken.toml").write_text('type = "read"\nfoo = 1\n', encoding="utf-8")
	with pytest.raises(yoink.YoinkError, match="could not be loaded.*no parameter 'foo'"):
		yoink.load(text="a\n1\n", rules=["broken"])
	assert yoink.load(text="a\n1\n").names() == ["a"]   # other rules still work


def test_env_rules(isolated, monkeypatch):
	d = isolated / "envrules"
	d.mkdir()
	(d / "envrule.toml").write_text('type = "read"\nheader = "no"\n', encoding="utf-8")
	monkeypatch.setenv("YOINK_RULES", str(d))
	assert yoink.load(text="a,b\n1,2\n", rules=["envrule"]).names() == ["col0", "col1"]


@pytest.mark.parametrize("args", [["--list"], ["--where"], ["--types"], ["--show", "hfss"], ["--explain", "polar"],
								  ["--explain", "read"], ["--explain", "skip:n=3"], ["--test", "hfss"]])
def test_info_commands(args, capsys):
	assert main(args) == 0
	assert capsys.readouterr().out.strip()


def test_user_test_failure_reported(capsys):
	d = user_dir()
	d.mkdir(parents=True)
	(d / "wrong.toml").write_text('type = "read"\n[[examples]]\ninput = "a\\n1\\n"\ncolumns = ["b"]\n',
								  encoding="utf-8")
	assert main(["--test", "wrong"]) == 1
	assert "FAIL" in capsys.readouterr().out
