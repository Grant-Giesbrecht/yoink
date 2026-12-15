"""Saving a Table as .tome, .npz or .graf."""

import datetime
import json
import os
import re
import zipfile

import numpy as np

from .core import YoinkError

FORMATS = ("tome", "npz", "graf", "ts", "snp")   # ts: Touchstone 2.0; snp: Touchstone 1.1 (.s1p, .s2p, ...)
_SNP_EXT = re.compile(r"\.s\d+p$", re.IGNORECASE)


def format_of(path):
	"""Output format implied by a file name, or None."""
	ext = os.path.splitext(str(path))[1].lower()
	if _SNP_EXT.fullmatch(ext):
		return "snp"
	return ext.lstrip(".") if ext.lstrip(".") in FORMATS and ext != ".snp" else None


def build_meta(table, source, applied, version):
	return {
		"source_file": os.path.abspath(source) if source else "",
		"created": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
		"yoink_version": version,
		"rules": list(applied),
		"header_lines": list(table.header_lines),
		"delimiter": table.info.get("delimiter", ""),
	}


def write_tome(table, path, meta):
	"""{data: {column: values}, columns: [order], units: {column: unit}, meta: {...}}"""
	try:
		from stardust.tome import dict_to_tome
	except ImportError:
		raise YoinkError("writing .tome needs stardust-tools: pip install stardust-tools")
	doc = {
		"data": dict(table.cols),
		"columns": table.names(),
		"units": dict(table.units),
		"meta": meta,
	}
	if not dict_to_tome(doc, str(path)):
		raise YoinkError(f"stardust could not write {path}")


def write_npz(table, path, meta):
	"""One array per column, plus __yoink__: a JSON string with columns, units and meta.
	Written by hand rather than with np.savez so any column name works (even 'file')."""
	info = {"columns": table.names(), "units": table.units, "meta": meta}
	arrays = {name: np.asarray(v) for name, v in table.cols.items()}
	arrays["__yoink__"] = np.array(json.dumps(info))
	with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
		for name, arr in arrays.items():
			with zf.open(name + ".npy", "w", force_zip64=True) as f:
				np.lib.format.write_array(f, arr, allow_pickle=False)


PLOT_MODES = {
	# mode: (function, label template, unit or None for the column's own unit, axis category)
	"auto":      None,
	"raw":       (lambda v: v,                                  "{}",      None,  ""),
	"real":      (lambda v: np.real(v),                         "Re({})",  None,  "Real part"),
	"imag":      (lambda v: np.imag(v),                         "Im({})",  None,  "Imaginary part"),
	"mag":       (lambda v: np.abs(v),                          "|{}|",    None,  "Magnitude"),
	"db":        (lambda v: 20 * np.log10(np.abs(v)),           "|{}|",    "dB",  "Magnitude"),
	"db10":      (lambda v: 10 * np.log10(np.abs(v)),           "|{}|",    "dB",  "Magnitude"),
	"phase":     (lambda v: np.degrees(np.angle(v)),            "arg({})", "deg", "Phase"),
	"phase-rad": (lambda v: np.angle(v),                        "arg({})", "rad", "Phase"),
	"unwrap":    (lambda v: np.degrees(np.unwrap(np.angle(v))), "arg({})", "deg", "Phase"),
}


class GrafOptions:
	"""What to plot. Mirrors the CLI's graf options."""

	def __init__(self, xaxis=None, plot=None, plot_as="auto", subplots=False, xlabel=None, ylabel=None,
				 title=None, legend=None, logx=False, logy=False, grid=True):
		self.xaxis = xaxis
		self.plot = plot
		self.plot_as = plot_as
		self.subplots = subplots
		self.xlabel = xlabel
		self.ylabel = [ylabel] if isinstance(ylabel, str) else ylabel
		self.title = title
		self.legend = legend
		self.logx = logx
		self.logy = logy
		self.grid = grid


def _parse_trace(table, spec, default_mode):
	"""'S21' or 'S21:db' -> (column, mode). A column whose name contains ':' still works."""
	col = table.find(spec)
	mode = default_mode
	if col is None:
		base, sep, m = spec.rpartition(":")
		if sep and m.lower() in PLOT_MODES:
			col, mode = table.find(base), m.lower()
		if col is None:
			raise YoinkError(f"no column '{spec}' to plot. Columns: {', '.join(table.names())}")
	if not table.is_numeric(col):
		raise YoinkError(f"column '{col}' is text and cannot be plotted")
	if mode == "auto":
		mode = "mag" if table.cols[col].dtype.kind == "c" else "raw"
	return col, mode


def write_graf(table, path, opts, source="", applied=(), version=""):
	try:
		import matplotlib
		matplotlib.use("Agg")
		import matplotlib.pyplot as plt
		import graf
	except ImportError:
		raise YoinkError("writing .graf needs graf-format: pip install \"yoink-data[graf]\"")

	numeric = [n for n in table.names() if table.is_numeric(n)]
	if not numeric:
		raise YoinkError("no numeric columns to plot")
	if opts.xaxis:
		x_col = table.find(opts.xaxis)
		if x_col is None:
			raise YoinkError(f"no column '{opts.xaxis}' for the x axis. Columns: {', '.join(table.names())}")
		if not table.is_numeric(x_col):
			raise YoinkError(f"x-axis column '{x_col}' is not numeric")
	else:
		x_col = numeric[0]

	trace_specs = opts.plot or [n for n in numeric if n != x_col]
	if not trace_specs:
		raise YoinkError("nothing to plot: the x-axis column is the only numeric column")
	traces = [_parse_trace(table, s, opts.plot_as) for s in trace_specs]
	if opts.legend and len(opts.legend) != len(traces):
		raise YoinkError(f"--legend got {len(opts.legend)} labels for {len(traces)} traces")

	x = np.real(table.cols[x_col])
	n_ax = len(traces) if opts.subplots else 1
	if opts.ylabel and len(opts.ylabel) not in (1, n_ax):
		raise YoinkError(f"--ylabel takes one label, or one per subplot ({n_ax})")

	fig, axes = plt.subplots(n_ax, 1, sharex=True, squeeze=False, figsize=(6.4, max(4.8, 2.4 * n_ax)))
	axes = axes[:, 0]
	labelled = []   # (ax, label, unit, category) per trace
	for i, (col, mode) in enumerate(traces):
		_, template, unit, category = PLOT_MODES[mode]
		unit = table.units.get(col, "") if unit is None else unit
		labelled.append((axes[i if opts.subplots else 0], template.format(col), unit, category))
	for i, ((col, mode), (ax, name, unit, _)) in enumerate(zip(traces, labelled)):
		mixed_units = len({lab[2] for lab in labelled if lab[0] is ax}) > 1
		if opts.legend:
			label = opts.legend[i]
		else:
			label = f"{name} ({unit})" if mixed_units and unit else name
		with np.errstate(divide="ignore", invalid="ignore"):
			y = np.real(PLOT_MODES[mode][0](table.cols[col]))
		ax.plot(x, y, label=label)

	for i, ax in enumerate(axes):
		mine = [lab for lab in labelled if lab[0] is ax]
		if opts.ylabel:
			ylabel = opts.ylabel[i if len(opts.ylabel) > 1 else 0]
		elif len(mine) == 1:
			_, name, unit, _ = mine[0]
			ylabel = f"{name} ({unit})" if unit else name
		else:
			units = {m[2] for m in mine}
			cats = {m[3] for m in mine}
			ylabel = cats.pop() if len(cats) == 1 else ""
			if len(units) == 1 and (u := units.pop()):
				ylabel = f"{ylabel} ({u})".strip()
		ax.set_ylabel(ylabel)
		if len(mine) > 1 or opts.legend:
			ax.legend()
		ax.grid(opts.grid)
		if opts.logy:
			ax.set_yscale("log")
		if opts.logx:
			ax.set_xscale("log")
	x_unit = table.units.get(x_col, "")
	axes[-1].set_xlabel(opts.xlabel if opts.xlabel else (f"{x_col} ({x_unit})" if x_unit else x_col))
	if opts.title:
		fig.suptitle(opts.title)
	fig.tight_layout()
	try:
		graf.save_graf(fig, str(path), description=f"yoinked from {os.path.basename(source)}" if source else "",
					   source_app=f"yoink {version}", source_file=os.path.abspath(source) if source else None,
					   source_format="csv; rules: " + ", ".join(applied), action="yoink")
	finally:
		plt.close(fig)
