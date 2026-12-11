import os

import pytest


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
	"""Every test gets an empty personal rules folder and runs in an empty project folder."""
	home = tmp_path / "config"
	monkeypatch.setenv("APPDATA", str(home))
	monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
	monkeypatch.delenv("YOINK_RULES", raising=False)
	work = tmp_path / "work"
	work.mkdir()
	monkeypatch.chdir(work)
	return work


HFSS = '''"Freq [GHz]","dB(S(1,1)) []","ang_deg(S(1,1)) [deg]","re(S(2,1)) []","im(S(2,1)) []"
1,-20,90,0.5,0.1
2,-40,0,0.6,-0.2
3,-20,180,0.7,0.0
'''

SCOPE = '''# Instrument: FooScope 3000
# Timebase: 1us/div
Time (s),CH1 (V),CH2 (V)
0.0,0.1,0.2
1e-6,0.15,0.25
2e-6,0.12,0.22,
'''


@pytest.fixture
def hfss_csv(isolated):
	p = isolated / "sweep.csv"
	p.write_text(HFSS, encoding="utf-8")
	return p


@pytest.fixture
def scope_csv(isolated):
	p = isolated / "scope.csv"
	p.write_text(SCOPE, encoding="utf-8")
	return p
