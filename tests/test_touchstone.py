"""Touchstone output: finding S-parameters, and files that scikit-rf reads back exactly."""

import warnings

import numpy as np
import pytest

import yoink
from yoink import touchstone
from yoink.cli import main
from yoink.core import YoinkError

skrf = pytest.importorskip("skrf")
warnings.filterwarnings("ignore", module="skrf")


def read(path):
	return skrf.Network(str(path))


def s_from(text, rules=(), **opts):
	return touchstone.find_network(yoink.load(text=text, rules=list(rules)), touchstone.TouchstoneOptions(**opts))


HFSS_FULL = '''"Freq [GHz]","re(S(1,1)) []","im(S(1,1)) []","re(S(2,1)) []","im(S(2,1)) []","re(S(1,2)) []","im(S(1,2)) []","re(S(2,2)) []","im(S(2,2)) []"
1,0.1,0.2,0.5,0.1,0.4,0.0,0.3,-0.1
2,0.2,0.1,0.6,-0.2,0.5,0.1,0.2,0.0
'''
S_FULL = np.array([[[0.1 + 0.2j, 0.4], [0.5 + 0.1j, 0.3 - 0.1j]],
				   [[0.2 + 0.1j, 0.5 + 0.1j], [0.6 - 0.2j, 0.2]]])


@pytest.mark.parametrize("fmt, ext", [("ts", ".ts"), ("snp", ".s2p")])
@pytest.mark.parametrize("data_format", ["RI", "MA", "DB"])
def test_two_port_roundtrip(isolated, fmt, ext, data_format):
	(isolated / "h.csv").write_text(HFSS_FULL, encoding="utf-8")
	assert main(["h.csv", "-f", fmt, "--ts-format", data_format, "--z0", "75", "-q"]) == 0
	n = read(isolated / f"h{ext}")
	assert np.allclose(n.f, [1e9, 2e9])
	assert np.allclose(n.s, S_FULL, atol=1e-9)
	assert np.allclose(n.z0, 75)


def test_ts_header(isolated):
	(isolated / "h.csv").write_text(HFSS_FULL, encoding="utf-8")
	main(["h.csv", "-f", "ts", "-q"])
	text = (isolated / "h.ts").read_text(encoding="utf-8")
	for line in ["[Version] 2.0", "# GHz S RI R 50", "[Number of Ports] 2", "[Two-Port Data Order] 21_12",
				 "[Number of Frequencies] 2", "[Network Data]", "[End]"]:
		assert line in text
	assert text.startswith("! Created by yoink")


@pytest.mark.parametrize("nports", [1, 3, 5])
def test_n_ports(isolated, nports):
	header = "f [MHz]," + ",".join(f"S{i}_{j}_re,S{i}_{j}_im" for i in range(1, nports + 1) for j in range(1, nports + 1))
	rows = [header]
	expect = np.zeros((2, nports, nports), dtype=complex)
	for k, f in enumerate([10, 20]):
		cells = []
		for i in range(1, nports + 1):
			for j in range(1, nports + 1):
				v = complex(i + k / 10, j) / 10
				expect[k, i - 1, j - 1] = v
				cells += [f"{v.real}", f"{v.imag}"]
		rows.append(f"{f}," + ",".join(cells))
	(isolated / "n.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
	assert main(["n.csv", "-f", "ts", "snp", "-q"]) == 0
	for path in (isolated / "n.ts", isolated / f"n.s{nports}p"):
		n = read(path)
		assert n.nports == nports
		assert np.allclose(n.f, [1e7, 2e7])
		assert np.allclose(n.s, expect, atol=1e-9)


@pytest.mark.parametrize("text, rules", [
	(HFSS_FULL, []),                         # raw HFSS names: re(S(2,1)) []
	(HFSS_FULL, ["hfss"]),                   # complex columns S11, S21, ...
	(HFSS_FULL, ["hfss", "sanitize"]),       # still S11
	(HFSS_FULL, ["strip-units", "sanitize"]),  # re_S_2_1, im_S_2_1
])
def test_names_in_any_state(text, rules):
	net = s_from(text, rules)
	assert net.unit == "GHz"
	assert np.allclose(net.s, S_FULL)


@pytest.mark.parametrize("header, row, expect", [
	("f,S11_dB,S11_deg", "1,-20,90", 0.1j),
	("f,dB(S11),ang_rad(S11)", "1,-20,3.141592653589793", -0.1),
	("f,S11_mag,S11_phase", "1,0.5,0", 0.5),
	('f,"mag(S(1,1))","phase(S(1,1))"', "1,2,-90", -2j),
	("f,S11 [dB],S11 [deg]", "1,0,180", -1),
	("f,real(S11),imag(S11)", "1,1,2", 1 + 2j),
	("f,s11_re,s11_im", "1,1,-1", 1 - 1j),
])
def test_part_conventions(header, row, expect):
	net = s_from(f"{header}\n{row}\n", freq_unit="GHz")
	assert np.isclose(net.s[0, 0, 0], expect)


def test_units_table_decides_db_and_rad():
	net = s_from('"S11_mag [dB]","S11_ang [rad]",f\n-20,3.141592653589793,1\n', ["strip-units"], freq_unit="Hz")
	assert np.isclose(net.s[0, 0, 0], -0.1)


def test_frequency_detection_and_override():
	assert s_from("Frequency (MHz),S11_re,S11_im\n1,0,0\n").unit == "MHz"
	assert s_from("Freq_GHz,S11_re,S11_im\n1,0,0\n").unit == "GHz"
	assert s_from("x,S11_re,S11_im\n5,0,0\n", freq="x", freq_unit="kHz").freq[0] == 5
	with pytest.raises(YoinkError, match="could not find a frequency column"):
		s_from("x,S11_re,S11_im\n5,0,0\n")
	with pytest.raises(YoinkError, match="not one Touchstone supports"):
		s_from("f,S11_re,S11_im\n5,0,0\n", freq_unit="rad/s")


def test_missing_parameters():
	text = "f [GHz],S11_re,S11_im,S21_re,S21_im\n1,0.1,0,0.5,0.5\n"
	with pytest.raises(YoinkError, match="missing S12, S22"):
		s_from(text)
	with pytest.raises(YoinkError, match="missing S22"):
		s_from(text, fill="reciprocal")
	net = s_from(text, fill="zero")
	assert net.s[0, 0, 1] == 0 and net.s[0, 1, 1] == 0
	net = s_from("f [GHz],S11_re,S11_im,S21_re,S21_im,S22_re,S22_im\n1,0,0,0.5,0.5,0,0\n", fill="reciprocal")
	assert net.s[0, 0, 1] == 0.5 + 0.5j


def test_bad_data():
	with pytest.raises(YoinkError, match="frequencies repeat"):
		s_from("f [GHz],S11_re,S11_im\n1,0,0\n1,0,0\n")
	with pytest.raises(YoinkError, match="NaN"):
		s_from("f [GHz],S11_re,S11_im\n1,,0\n2,0.5,0\n")
	with pytest.raises(YoinkError, match="no S-parameter columns"):
		s_from("f [GHz],V,I\n1,0,0\n")
	with pytest.raises(YoinkError, match="none with both parts"):
		s_from("f [GHz],dB(S21)\n1,0\n")


def test_unsorted_frequencies_sorted():
	net = s_from("f [GHz],S11_re,S11_im\n2,0.2,0\n1,0.1,0\n")
	assert list(net.freq) == [1, 2] and np.allclose(net.s[:, 0, 0], [0.1, 0.2])


def test_lookalike_columns_ignored():
	# 'Sweeps1' is not an S-parameter; a bare real S21 has no part marker and is skipped
	net = s_from("f [GHz],Sweeps12,S11_re,S11_im\n1,7,0.5,0\n")
	assert net.nports == 1


def test_snp_name_follows_port_count(isolated, capsys):
	(isolated / "one.csv").write_text("f [GHz],S11_re,S11_im\n1,0.5,0\n", encoding="utf-8")
	assert main(["one.csv", "-o", "out.s2p", "-q"]) == 0       # .s2p asked, data is 1-port
	assert (isolated / "out.s1p").is_file()
	assert "different port count" in capsys.readouterr().err
	assert main(["one.csv", "-o", "out.s1p", "-q"]) == 1       # exists now
	assert main(["one.csv", "-o", "out.s1p", "-q", "-F"]) == 0


def test_header_lines_become_comments(isolated):
	(isolated / "c.csv").write_text("# VNA: Foo 9000\nf [GHz],S11_re,S11_im\n1,0.5,0\n", encoding="utf-8")
	main(["c.csv", "-f", "snp", "-q"])
	assert "! source: # VNA: Foo 9000" in (isolated / "c.s1p").read_text(encoding="utf-8")


def test_api_save(isolated):
	t = yoink.load(text=HFSS_FULL, rules=["hfss"])
	yoink.save(t, isolated / "api.s2p", touchstone={"data_format": "DB", "z0": 25})
	n = read(isolated / "api.s2p")
	assert np.allclose(n.s, S_FULL, atol=1e-9) and np.allclose(n.z0, 25)


# ----------------------------------------------------------------------------- looser names

TERMINAL = '''"Freq [GHz]","re(St(1,1)) []","im(St(1,1)) []","re(St(2,1)) []","im(St(2,1)) []"
0,-0.00949818205958829,0,0.999954701059843,0
0.08,-0.0095515951486446,-0.00297787941528447,0.999867192529461,-0.0109930947779518
0.16,-0.00966419264539285,-0.00597433528920252,0.999642837026892,-0.0219875324223401
'''


def test_hfss_terminal_sparams(isolated, capsys):
	(isolated / "t.csv").write_text(TERMINAL, encoding="utf-8")
	assert main(["t.csv", "-f", "ts", "-q"]) == 1
	assert "missing St12, St22" in capsys.readouterr().err
	assert main(["t.csv", "-f", "ts", "--ts-fill", "symmetric", "-q"]) == 0
	text = (isolated / "t.ts").read_text(encoding="utf-8")
	assert "! S-parameters from the St columns" in text
	assert "! assumed by --ts-fill symmetric: St12 = St21, St22 = St11" in text
	assert "0.999954701059843" in text           # full precision
	n = read(isolated / "t.ts")
	assert np.allclose(n.f, [0, 8e7, 1.6e8])
	s11 = -0.0095515951486446 - 0.00297787941528447j
	s21 = 0.999867192529461 - 0.0109930947779518j
	assert np.allclose(n.s[1], [[s11, s21], [s21, s11]], rtol=0, atol=1e-15)


@pytest.mark.parametrize("name", [
	"S21", "s21", "S(2,1)", "S[2,1]", "S{2,1}", "S(2;1)", "S(2 1)", "S2,1", "S2:1", "S2_1", "S_2_1",
	"St(2,1)", "St21", "Sdd21", "Scc(2,1)", "S2(1),1(1)", "S 2,1",
])
def test_token_forms(name):
	text = f'"f [GHz]","re({name})","im({name})"\n1,0.5,0.25\n'
	net = s_from(text, fill="zero")
	assert net.nports == 2 and net.s[0, 1, 0] == 0.5 + 0.25j


@pytest.mark.parametrize("name", ["Sweeps12", "Step12", "VS21", "S", "Sample"])
def test_not_sparams(name):
	with pytest.raises(YoinkError, match="no S-parameter columns"):
		s_from(f'"f [GHz]","{name}_re","{name}_im"\n1,0.5,0.25\n')


def test_several_families_need_choosing():
	text = '"f [GHz]","re(S(1,1))","im(S(1,1))","re(St(1,1))","im(St(1,1))"\n1,0.1,0,0.2,0\n'
	with pytest.raises(YoinkError, match="several kinds of S-parameters: S .*St .*--sparam"):
		s_from(text)
	assert s_from(text, sparam="st").s[0, 0, 0] == 0.2
	assert s_from(text, sparam="S").s[0, 0, 0] == 0.1
	with pytest.raises(YoinkError, match="no 'Sdd' S-parameters"):
		s_from(text, sparam="Sdd")


def test_mixed_mode_choice():
	cols = [f"{k}{i}{j}_{p}" for k in ("Sdd", "Scc") for i in (1, 2) for j in (1, 2) for p in ("re", "im")]
	vals = ["0.1" if "Sdd" in c and c.endswith("re") else "0" for c in cols]
	text = "f [GHz]," + ",".join(cols) + "\n1," + ",".join(vals) + "\n"
	with pytest.raises(YoinkError, match="several kinds"):
		s_from(text)
	net = s_from(text, sparam="Sdd")
	assert net.family == "Sdd" and np.allclose(net.s[0], 0.1)


def test_incomplete_family_does_not_count():
	# a lone dB(St21) can't be written, so plain S is chosen without asking
	net = s_from('"f [GHz]","dB(St(2,1))",S11_re,S11_im\n1,0,0.5,0\n')
	assert net.family == "S" and net.nports == 1


def test_duplicate_columns_warned(capsys):
	net = s_from('"f [GHz]",S11_re,S11_im,"re(S(1,1))"\n1,0.5,0,0.9\n')
	assert net.s[0, 0, 0] == 0.5
	assert "both look like S11" in capsys.readouterr().err


def test_symmetric_only_fills_two_port_diagonal():
	cols = ",".join(f"S{i}{j}_re,S{i}{j}_im" for i, j in [(1, 1), (2, 1), (3, 1), (3, 2)])
	with pytest.raises(YoinkError, match="only fills the diagonal of a 2-port"):
		s_from(f"f [GHz],{cols}\n1," + ",".join(["0.1"] * 8) + "\n", fill="symmetric")
