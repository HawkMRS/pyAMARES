# tests/test_regressions.py
import concurrent.futures
import contextlib
import csv
import functools
import io
import multiprocessing
import os
import re
import subprocess
import sys

import lmfit
import matplotlib.figure
import numpy as np
import pandas as pd
import pytest
from loguru import logger

import pyAMARES
from pyAMARES.kernel.fid import multieq6, simulate_fid, uninterleave
from pyAMARES.kernel.PriorKnowledge import evaluate_expression_with_units
from pyAMARES.util.visualization import plot_fit

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
PK = os.path.join(CURRENT_DIR, "singlet.csv")
FID_31P = os.path.join(CURRENT_DIR, "fid.txt")
PK_31P = os.path.join(CURRENT_DIR, "example_human_brain_31P_7T.csv")
MHZ, SW = 120.0, 1250.0
# At sw=1250 Hz, np.arange(0, dwelltime * 242, dwelltime) returns 243 points
FID_LEN = 242


def quiet(func, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        return func(*args, **kwargs)


def make_fid(params=None):
    if params is None:
        params = quiet(
            pyAMARES.initialize_FID, fid=None, priorknowledgefile=PK, MHz=MHZ, sw=SW
        ).initialParams
    np.random.seed(0)
    return simulate_fid(
        params, MHz=MHZ, sw=SW, fid_len=FID_LEN, snr_target=50, pts_noise=50
    )


def init(fid, **kwargs):
    return quiet(
        pyAMARES.initialize_FID,
        fid=fid,
        priorknowledgefile=PK,
        MHz=MHZ,
        sw=SW,
        deadtime=0.0,
        **kwargs,
    )


def fit(fid_parameters, params=None, **kwargs):
    params = fid_parameters.initialParams if params is None else params
    return quiet(
        pyAMARES.fitAMARES,
        fid_parameters,
        params,
        ifplot=False,
        inplace=False,
        **kwargs,
    )


@pytest.fixture(scope="module")
def fid():
    return make_fid()


def test_timeaxis_length_matches_fid(fid):
    """Time axes had fid_len + 1 points for some lengths, e.g. 242 at sw=1250 Hz."""
    assert fid.shape == (FID_LEN,)
    fid_parameters = init(np.concatenate([np.zeros(8), fid]), truncate_initial_points=8)
    assert fid_parameters.timeaxis.shape == fid_parameters.fid.shape == (FID_LEN,)


def test_numeric_noise_var(fid):
    """A float noise_var crashed evaluateCRB; it must match the equivalent string."""
    crlb_float = fit(init(fid, noise_var=2.5)).crlb
    crlb_str = fit(init(fid, noise_var="2.5")).crlb
    np.testing.assert_allclose(crlb_float, crlb_str)


def test_fit_range_with_default_objective(fid):
    """fit_range with the default objective raised a TypeError."""
    fid_parameters = init(fid)
    result = fit(fid_parameters, fit_range=(7, -5))
    expected = fit(
        fid_parameters, fit_range=(7, -5), objective_func=pyAMARES.objective_range
    )
    np.testing.assert_allclose(
        result.result_multiplets["amplitude"], expected.result_multiplets["amplitude"]
    )


def test_filter_param_by_ppm_exact_names():
    """Keeping peak '7' also kept '27' because peaks were matched by name suffix."""
    from lmfit import Parameters

    params = Parameters()
    for name, freq in (("7", 100.0), ("27", -500.0)):
        for prefix, value in (("ak", 1.0), ("freq", freq), ("dk", 10.0), ("phi", 0.0)):
            params.add(f"{prefix}_{name}", value=value)
    kept = pyAMARES.filter_param_by_ppm(params, fit_ppm=(0, 1), MHz=MHZ, delta=0)
    assert sorted(kept) == ["ak_7", "dk_7", "freq_7", "phi_7"]


def test_snr_uses_numeric_noise_var(fid):
    """With a numeric noise_var, SNR = amplitude / sqrt(2 * noise_var)."""
    result = fit(init(fid, noise_var=2.5)).result_multiplets
    np.testing.assert_allclose(result["SNR"], result["amplitude"] / np.sqrt(5.0))


def test_phase_wrapped_into_own_bounds():
    """A wide phase bound on one peak changed the reported phase of the other."""
    fid_parameters = init(None)
    params = fid_parameters.initialParams
    params["phi_Peak_A"].value = np.deg2rad(-69)
    params["phi_Peak_B"].set(min=-2 * np.pi, max=2 * np.pi)
    fid_parameters = init(make_fid(params))
    result = fit(fid_parameters, params=params).result_multiplets
    assert -180 <= result.loc["Peak_A", "phase(deg)"] < 0


def test_simulated_noise_is_complex():
    """Noise was only added to the real part of the FID."""
    n = 200000
    pure = np.zeros(2 * n, dtype=complex)  # Its last half has no signal
    pure[:n] = np.linspace(9, 1, n) * np.exp(0.5j)
    window = (n // 2, n)
    np.random.seed(0)
    noisy = pyAMARES.add_noise_FID(pure, snr_target=20, indsignal=window)
    noise = noisy - pure
    # The SD of the complex noise is signal / 20, split over two channels
    expected = np.abs(pure[slice(*window)]).mean() / 20 / np.sqrt(2)
    for channel in (noise.real, noise.imag):
        np.testing.assert_allclose(channel.std(), expected, rtol=0.01)
        assert abs(channel.mean()) < 0.01 * expected
        assert abs(np.corrcoef(channel[1:], channel[:-1])[0, 1]) < 0.01
    assert abs(np.corrcoef(noise.real, noise.imag)[0, 1]) < 0.01
    snr = pyAMARES.fidSNR(noisy, indsignal=window, pts_noise=n)
    np.testing.assert_allclose(snr, 20, rtol=0.01)


def test_fidsnr_uses_its_windows():
    fid = np.array([100, 100, 4, 4, 50, 50, 1, -1, 1, -1], dtype=complex)
    assert pyAMARES.fidSNR(fid, indsignal=(2, 4), pts_noise=4) == 4


def test_crlb_without_links_between_peaks(fid):
    """The CRLBs treated the fixed g as unknown if no parameters were linked."""
    result = fit(init(fid), method="leastsq")
    vary = result.resultpd["vary"].to_numpy()
    # The standard error of lmfit only includes the parameters that were fitted. Use
    # resultpd, because the sd columns of the other tables can be filled in from the CRLB.
    std = result.resultpd["std"].to_numpy(dtype=float)
    assert vary.sum() == 8 and np.all(std[vary] > 0)
    np.testing.assert_allclose(result.crlb[vary], std[vary], rtol=0.05)
    np.testing.assert_array_equal(result.crlb[~vary], 0)


def make_params(**parameters):
    from lmfit import Parameters

    params = Parameters()
    for name, options in parameters.items():
        params.add(name, **options)
    return params


def pmatrix_and_numerical(params):
    """The P-matrix, and the same derivatives from small changes of the lmfit parameters"""
    from pyAMARES.util.crlb import create_pmatrix

    def changed(name, step):
        new = params.copy()
        new[name].value += step
        return np.array([p.value for p in new.values()])

    step = 1e-5
    numerical = [
        (changed(name, step) - changed(name, -step)) / (2 * step)
        for name in params
        if params[name].vary
    ]
    pmatrix = create_pmatrix(pyAMARES.parameters_to_dataframe(params))
    return pmatrix, np.array(numerical).T


@pytest.mark.parametrize(
    "links",
    [
        {},
        # After a link to a fixed or a linked parameter, links were assigned to the wrong one
        {"c": "fixed/2", "d": "a/2", "e": "d*3", "f": "b", "g": "10-e"},
        {"c": "(a + 1) / 2", "d": "a+b", "e": "a+a", "f": "2.5e-3*a", "g": "3"},
        {"c": "a**2", "d": "1/a", "e": "a*b", "f": "-c**0.5"},
        {"c": "fixed**2", "d": "1/fixed", "e": "c*a"},
        {"E": "a/2", "c": "E*3"},  # sympy reads E as a constant
        {"Integer": "b", "c": "a/2"},  # sympy uses this name for numbers
    ],
)
def test_pmatrix_matches_numerical_derivatives(links):
    params = make_params(
        fixed=dict(value=2.0, vary=False),
        a=dict(value=2.5),
        b=dict(value=5.0),
        **{name: dict(expr=expr) for name, expr in links.items()},
    )
    pmatrix, numerical = pmatrix_and_numerical(params)
    assert pmatrix.shape == (3 + len(links), 2)
    np.testing.assert_allclose(pmatrix, numerical, atol=1e-7)


def test_pmatrix_of_clipped_links():
    """The slope of a link was used even if a bound kept the parameter constant."""
    params = make_params(
        a=dict(value=2.0),
        above=dict(expr="a*3", max=5),
        below=dict(expr="a-3", min=0),
        after_clipped=dict(expr="above/2"),
        inside=dict(expr="a/2", min=0, max=5),
        clipped_last=dict(expr="inside*3", max=2),
    )
    pmatrix, numerical = pmatrix_and_numerical(params)
    np.testing.assert_allclose(numerical.ravel(), [1, 0, 0, 0, 0.5, 0], atol=1e-7)
    np.testing.assert_allclose(pmatrix, numerical, atol=1e-7)


def test_pmatrix_of_links_exactly_at_a_bound():
    """Peaks that share a parameter are still linked if it reaches their common bound."""
    from pyAMARES.util.crlb import create_pmatrix

    params = make_params(
        a=dict(value=5.0, min=0, max=5), b=dict(expr="a", min=0, max=5)
    )
    for value, expected in (
        (5.0, 1),
        (np.nextafter(5.0, 6), 1),  # Only a rounding error
        (5.001, 0),
    ):
        table = pyAMARES.parameters_to_dataframe(params)
        table.loc[0, "value"] = value
        np.testing.assert_array_equal(create_pmatrix(table), [[1], [expected]])


def test_pmatrix_ignores_missing_values_in_other_columns():
    """A missing value in any column assigned the next links to the wrong parameter."""
    from pyAMARES.util.crlb import create_pmatrix

    params = make_params(a=dict(value=2.0), b=dict(expr="a/2"), c=dict(expr="3*a"))
    table = pyAMARES.parameters_to_dataframe(params)
    table["stderr"] = [1, np.nan, 1]
    np.testing.assert_allclose(create_pmatrix(table), [[1], [0.5], [3]])


@pytest.mark.parametrize(
    "expr", ["sinc(a)", "a if flag else 3*a", "a if a > 1 else 1", "a % 2", "pi*a"]
)
def test_pmatrix_names_the_link_it_cannot_use(expr):
    """sympy and lmfit disagree about some of these, so the CRLBs would be wrong."""
    from pyAMARES.util.crlb import create_pmatrix

    params = make_params(
        a=dict(value=2.5), flag=dict(value=0, vary=False), b=dict(expr=expr)
    )
    with pytest.raises(ValueError, match=re.escape(f"b={expr}.")):
        create_pmatrix(pyAMARES.parameters_to_dataframe(params))


def test_crlb_of_a_link():
    """Two amplitudes, a and a/2, that are each measured with a noise SD of 1"""
    from pyAMARES.util.crlb import calculateCRB, create_pmatrix

    params = make_params(a=dict(value=2.0), b=dict(expr="a/2"))
    pmatrix = create_pmatrix(pyAMARES.parameters_to_dataframe(params))
    jacobian = np.zeros((4, 2))
    jacobian[::2] = np.eye(2)
    sd = 1 / np.sqrt(1 + 0.5**2)
    np.testing.assert_allclose(calculateCRB(jacobian, 1.0, pmatrix), [sd, sd / 2])


def test_crlb_with_all_parameters_fixed(fid):
    fid_parameters = init(fid)
    params = fid_parameters.initialParams.copy()
    for param in params.values():
        param.vary = False
    result = fit(fid_parameters, params=params, method="leastsq")
    np.testing.assert_array_equal(result.crlb, np.zeros(10))
    from pyAMARES.util.crlb import calculateCRB

    assert not calculateCRB(np.eye(4, 2), 1.0, np.empty((2, 0)), cond=True)


# Creates a file called "marker" in the working directory if it is ever run as Python code
PAYLOAD = "__import__('pathlib').Path('marker').touch()"


def load_pk(folder, cell, section):
    """Load singlet.csv with the Peak_A amplitude cell of one section replaced."""
    with open(PK, newline="") as f:
        rows = list(csv.reader(f))
    start = [row[0] for row in rows].index(section)
    row = next(row for row in rows[start:] if row[0] == "amplitude")
    row[1] = cell
    path = str(folder / "pk.csv")
    with open(path, "w", newline="") as f:
        csv.writer(f).writerows(rows)
    return quiet(
        pyAMARES.initialize_FID, fid=None, priorknowledgefile=path, MHz=MHZ, sw=SW
    ).initialParams


@pytest.mark.parametrize(
    "cell", [f"({PAYLOAD}, 1)", f"({PAYLOAD},", f",{PAYLOAD})", "(0, np.inf)", "(0)"]
)
def test_bounds_reject_code(tmp_path, monkeypatch, cell):
    """Issue #20: bounds were passed to eval(), so a prior knowledge file could run code."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="Invalid bounds"):
        load_pk(tmp_path, cell, "Bounds")
    assert not (tmp_path / "marker").exists()


def test_initial_values_do_not_run_code(tmp_path, monkeypatch):
    """Issue #20: initial values were passed to eval() too."""
    monkeypatch.chdir(tmp_path)
    with contextlib.suppress(Exception):
        load_pk(tmp_path, PAYLOAD, "Initial Values")
    assert not (tmp_path / "marker").exists()


@pytest.mark.parametrize(
    "cell, expected",
    [
        ("(0,20)", (0, 20)),
        ("(-1.5e1, +20.5)", (-15, 20.5)),
        ("(5/2, 4*(3+2))", (2.5, 20)),
        ("(0, ", (0, np.inf)),
        (",100)", (-np.inf, 100)),
        (", 100)", (-np.inf, 100)),
    ],
)
def test_valid_bounds(tmp_path, cell, expected):
    parameter = load_pk(tmp_path, cell, "Bounds")["ak_Peak_A"]
    assert (parameter.min, parameter.max) == expected


@pytest.mark.parametrize(
    "expr, expected",
    [("A/2", -2.5), ("A-12Hz", -5.1), ("A + 0.5 ppm", -4.5), ("2*(A-B)", -16)],
)
def test_initial_value_expressions(expr, expected):
    row = pd.Series({"A": -5.0, "B": 3.0})
    assert evaluate_expression_with_units(expr, row, 120.0) == pytest.approx(expected)


@pytest.mark.parametrize("has_std", [True, False])
def test_crlb_of_flipped_phase(has_std):
    """CRLB(phase%) and the sd from the CRLB used the phase before it was flipped."""
    from pyAMARES.util.report import report_amares

    params = init(None).initialParams
    params["ak_Peak_A"].set(value=-10, min=-20)
    params["phi_Peak_A"].value = 0.2
    result = fit(init(make_fid(params)), params=params, method="leastsq")
    if not has_std:
        for param in result.fittedParams.values():
            param.stderr = None
        quiet(report_amares, result.fittedParams, result)
    table = result.result_multiplets
    phase = table["phase(deg)"]
    np.testing.assert_allclose(phase["Peak_A"], np.rad2deg(0.2) - 180, atol=2)
    crlb = np.rad2deg(result.crlb[[3, 8]])
    np.testing.assert_allclose(table["CRLB(phase%)"] / 100 * phase.abs(), crlb)
    np.testing.assert_allclose(table["sd(deg)"], crlb, rtol=0.05)
    sd_ppm = result.crlb[[1, 6]] / MHZ  # Was negative for negative chemical shifts
    np.testing.assert_allclose(table["sd(ppm)"], sd_ppm, rtol=0.05)


def test_phase_sd_larger_than_phase_bounds(fid):
    """The sd was wrapped into the bounds, as if it were a phase."""
    from pyAMARES.util.report import report_amares

    result = fit(init(fid), method="leastsq")
    for peak in ("Peak_A", "Peak_B"):
        result.fittedParams[f"phi_{peak}"].set(min=-0.3, max=0.3)
        result.fittedParams[f"phi_{peak}"].stderr = 0.5
    quiet(report_amares, result.fittedParams, result)
    np.testing.assert_allclose(result.result_multiplets["sd(deg)"], np.rad2deg(0.5))


@contextlib.contextmanager
def captured_warnings():
    messages = []
    handler = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    try:
        yield messages
    finally:
        logger.remove(handler)


def init_31p(scale=1.0):
    """The 31P brain example in other units"""
    return quiet(
        pyAMARES.initialize_FID,
        fid=pyAMARES.readmrs(FID_31P) * scale,
        priorknowledgefile=PK_31P,
        MHz=120.0,
        sw=10000,
        deadtime=300e-6,
        scale_amplitude=scale,
    )


STEPS = dict(truncate_initial_points=2, flip_axis=True, carrier=1.0, normalize_fid=True)


def test_preprocess_fid_repeats_initialize_fid(fid):
    from pyAMARES.kernel.PriorKnowledge import preprocess_fid

    shared = init(fid, **STEPS)
    np.testing.assert_allclose(preprocess_fid(fid, shared), shared.fid)
    # Normalized by the same number, so that the amplitudes can be compared
    np.testing.assert_allclose(preprocess_fid(fid / 2, shared), shared.fid / 2)


def test_batch_fit_of_raw_fids(fid, tmp_path):
    """The batch fit ignored the carrier, without a warning."""
    time = np.arange(FID_LEN) / SW
    raw = fid * np.exp(-2j * np.pi * 1.0 * MHZ * time)  # Centered at 1 ppm
    fids = np.array([raw, raw / 2])
    shared = init(raw, carrier=1.0)

    def batch(fids, **kwargs):
        with captured_warnings() as messages:
            tables = quiet(
                pyAMARES.run_parallel_fitting_with_progress,
                fids,
                FIDobj_shared=shared,
                initial_params=shared.initialParams,
                num_workers=2,
                logfilename=str(tmp_path / "batch.log"),
                notebook=False,
                **kwargs,
            )
        return tables, any("preprocess=False" in message for message in messages)

    tables, warned = batch(fids, preprocess=True)
    assert not warned
    for raw_fid, table in zip(fids, tables):
        single = fit(init(raw_fid, carrier=1.0), method="leastsq").result_multiplets
        for column in ("amplitude", "chem shift(ppm)", "CRLB(%)"):
            np.testing.assert_allclose(table[column], single[column], rtol=1e-3)

    assert batch(fids)[1]
    with pytest.raises(ValueError, match="points"):
        batch(fids[:, :-1])
    with pytest.raises(ValueError, match="raw FID has"):
        batch(fids[:, :-1], preprocess=True)


def test_leastsq_stopped_at_max_nfev():
    """lmfit returned its last trial step, sometimes with a first amplitude of 0."""
    fid_parameters = init_31p()
    start = np.sum(np.abs(fid_parameters.fidini - fid_parameters.fid) ** 2)
    with captured_warnings() as messages:
        result = fit(fid_parameters, method="leastsq", fit_kws={"max_nfev": 300})
    assert any("before it converged" in message for message in messages)
    assert result.out_obj.aborted
    residual = np.sum(np.abs(result.fitted_fid - result.fid) ** 2)
    assert residual <= start
    assert residual == pytest.approx(result.out_obj.chisqr)


@pytest.mark.parametrize("method", ["leastsq", "least_squares"])
@pytest.mark.parametrize("start", [0, 7.5e-13])
def test_amplitude_starting_at_zero(fid, method, start):
    """A peak that was fitted as 0 stayed at 0 in all fits that started from this result."""
    reference = fit(init(fid), method=method)
    params = reference.fittedParams.copy()
    params["ak_Peak_B"].value = start
    result = fit(init(fid), params, method=method).result_multiplets
    np.testing.assert_allclose(
        result["amplitude"], reference.result_multiplets["amplitude"], rtol=1e-3
    )
    assert params["ak_Peak_B"].value == start  # The input is not modified


def test_start_above_zero():
    from pyAMARES.kernel.lmfit import _start_above_zero

    def start(fid=np.ones(4), **amplitudes):
        params = lmfit.Parameters()
        for name, kws in amplitudes.items():
            params.add(f"ak_{name}", **kws)
        moved = _start_above_zero(params, fid)
        return [moved[f"ak_{name}"].value for name in amplitudes]

    zero, large = dict(value=0, min=0), dict(value=2, min=0)
    assert start(A=large, B=zero) == [2, 2e-3]
    assert start(A=large, B=dict(value=0.01, min=0)) == [2, 0.01]
    assert start(A=large, B=dict(zero, vary=False)) == [2, 0]  # Switched off
    assert start(A=large, B=dict(value=-1)) == [2, -1]  # No bounds
    assert start(A=large, B=dict(zero, max=1e-4)) == [2, 0]  # No room
    assert start(A=zero, B=dict(expr="ak_A / 2"), fid=np.full(4, 5j)) == [5e-3, 2.5e-3]


@pytest.mark.parametrize("method", ["leastsq", "least_squares"])
def test_legacy_stopping_rules(monkeypatch, method):
    """fit_kws="legacy" uses the default rules before 0.3.40, so that earlier results can be reproduced."""
    used, minimize = [], lmfit.Minimizer.minimize

    def spy(self, method, **kws):
        used.append((method, kws))
        return minimize(self, method=method, **kws)

    monkeypatch.setattr(lmfit.Minimizer, "minimize", spy)
    shared = init_31p()
    fit(shared, method=method, initialize_with_lm=True, fit_kws="legacy")
    tol = 1e-6 * np.sqrt(np.abs(np.max(shared.fid)))
    rules = {"max_nfev": 1000, "xtol": tol, "ftol": tol}
    assert used == [("leastsq", rules), (method, rules)]
    with pytest.raises(ValueError, match="'legacy'"):
        fit(shared, fit_kws="old")


def test_batch_fit_kws(tmp_path):
    """A batch uses the legacy rules by default. Other rules could not be set."""

    def batch(scale=1.0, **kwargs):
        shared = init_31p(scale)
        with captured_warnings() as messages:
            table = quiet(
                pyAMARES.run_parallel_fitting_with_progress,
                np.array([shared.fid]),
                FIDobj_shared=shared,
                initial_params=shared.initialParams,
                num_workers=1,
                logfilename=str(tmp_path / "batch.log"),
                notebook=False,
                **kwargs,
            )[0]
        return table["amplitude"], "".join(messages)

    stopped, units = "1 of 1 fits stopped", "Normalize the FIDs"
    for kwargs, rules in (
        ({}, "legacy"),
        ({"fit_kws": None}, None),
        ({"fit_kws": {"max_nfev": 100}}, {"max_nfev": 100}),
    ):
        amplitude, messages = batch(**kwargs)
        single = fit(init_31p(), method="leastsq", fit_kws=rules).result_multiplets
        np.testing.assert_allclose(amplitude, single["amplitude"])
        assert (stopped in messages) == isinstance(rules, dict)
        assert units not in messages
    assert units in batch(1e6)[1]
    assert units not in batch(1e6, fit_kws=None)[1]


BATCH_SCRIPT = """
import multiprocessing
import sys

import numpy as np

import pyAMARES
from pyAMARES.libs.logger import set_log_level

if __name__ == "__main__":
    start, level, pk, log = sys.argv[1:]
    multiprocessing.set_start_method(start)
    if level != "default":
        set_log_level(level)
    shared = pyAMARES.initialize_FID(None, priorknowledgefile=pk, MHz=120, sw=1250)
    noise = np.random.default_rng(0).normal(size=(2, len(shared.fid))) + 0j
    pyAMARES.run_parallel_fitting_with_progress(
        noise, shared, shared.initialParams, num_workers=2, logfilename=log,
        notebook=False, fit_kws={"max_nfev": 20},
    )
"""


@pytest.mark.parametrize("start", ["fork", "spawn"])
@pytest.mark.parametrize(
    "level, info, warning", [("default", 0, 2), ("info", 2, 2), ("ERROR", 0, 0)]
)
def test_log_level_of_the_workers(tmp_path, start, level, info, warning):
    """The workers printed INFO messages for each FID. With spawn, they ignored set_log_level."""
    if start not in multiprocessing.get_all_start_methods():
        pytest.skip(f"no {start} on this system")
    script = tmp_path / "batch.py"
    script.write_text(BATCH_SCRIPT)
    arguments = [start, level, PK, str(tmp_path / "batch.log")]
    output = subprocess.run(
        [sys.executable, str(script), *arguments],
        env={**os.environ, "PYTHONPATH": os.path.dirname(CURRENT_DIR)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert output.count("lmfit gave no standard errors, so") == info
    assert output.count("before it converged") == warning


def test_fit_does_not_depend_on_units():
    """The tolerance and the CRLBs depended on the units of the FID."""
    reference = fit(init_31p()).result_multiplets
    for scale in (1e-6, 1e6):
        table = fit(init_31p(scale)).result_multiplets
        np.testing.assert_allclose(
            table["amplitude"] / scale, reference["amplitude"], rtol=1e-3
        )
        np.testing.assert_allclose(table["CRLB(%)"], reference["CRLB(%)"], rtol=1e-3)


@pytest.mark.parametrize("seed", [2, 7])
def test_fit_of_small_values_converges(seed):
    """With a tolerance of 1e-6, the fit stopped far away from the best parameters."""
    scale, noise_sd = 1e-4, 0.2
    truth = init_31p()
    params, time = truth.initialParams, truth.timeaxis
    rng = np.random.default_rng([seed, 20])
    for name, par in params.items():  # Not at the starting values, but in the bounds
        if not par.vary:
            continue
        if name.startswith("ak"):
            par.value *= rng.uniform(0.7, 1.4)
        elif name.startswith("phi"):
            par.value = rng.uniform(-0.4, 0.4)
        else:
            par.value = par.min + (par.max - par.min) * rng.uniform(0.2, 0.8)
    noise = rng.normal(0, noise_sd, len(time)) + 1j * rng.normal(0, noise_sd, len(time))
    fid_parameters = init_31p(scale)
    fid_parameters.fid = (uninterleave(multieq6(params, time)) + noise) * scale
    result = fit(fid_parameters, method="least_squares")
    # The best fit cannot be worse than the true parameters
    residual = np.sum(np.abs(result.fitted_fid - result.fid) ** 2)
    assert residual < np.sum(np.abs(noise * scale) ** 2)


@pytest.mark.parametrize("method", ["leastsq", "least_squares"])
def test_peak_switched_off(method):
    """A peak with a fixed amplitude of 0 raised a LinAlgError."""
    params = init(None).initialParams
    params["ak_Peak_B"].set(value=0, vary=False)
    result = fit(init(make_fid(params)), params=params, method=method)
    # The FID has no information about the frequency, linewidth and phase of Peak_B
    assert np.isnan(result.crlb[[6, 7, 8]]).all()
    assert np.isfinite(result.crlb[:4]).all() and (result.crlb[:4] > 0).all()
    assert result.result_multiplets["amplitude"]["Peak_B"] == 0


@pytest.mark.parametrize(
    "link, offset",
    [
        ("BATP2+0.1ppm", 12),
        ("BATP2-0.1ppm", -12),
        ("BATP2 + 15 Hz", 15),
        ("BATP2-15Hz", -15),
    ],
)
def test_links_with_an_offset(tmp_path, link, offset):
    """The plus sign was lost, and digits in a peak name were taken as the offset."""
    with open(PK, newline="") as f:
        rows = list(csv.reader(f))
    rows[1][1:3] = ["BATP2", "Other"]
    next(row for row in rows if row[0] == "chemicalshift")[2] = link
    path = str(tmp_path / "pk.csv")
    with open(path, "w", newline="") as f:
        csv.writer(f).writerows(rows)
    params = quiet(
        pyAMARES.initialize_FID, fid=None, priorknowledgefile=path, MHz=MHZ, sw=SW
    ).initialParams
    assert params["freq_Other"].expr is not None
    assert params["freq_Other"].value == pytest.approx(5 * MHZ + offset)


def test_xlsx_prior_knowledge(tmp_path):
    """openpyxl was not a dependency."""
    import openpyxl

    workbook = openpyxl.Workbook()
    with open(PK, newline="") as f:
        for row in csv.reader(f):
            workbook.active.append(row)
    path = str(tmp_path / "pk.xlsx")
    workbook.save(path)
    params = quiet(
        pyAMARES.initialize_FID, fid=None, priorknowledgefile=path, MHz=MHZ, sw=SW
    ).initialParams
    assert params.valuesdict() == init(None).initialParams.valuesdict()


def test_normalize_fid_keeps_the_phase(fid):
    """The FID was divided by its complex np.max."""
    normalized = init(fid * 1j, normalize_fid=True).fid
    assert np.max(np.abs(normalized)) == pytest.approx(1)
    np.testing.assert_allclose(normalized, fid * 1j / np.max(np.abs(fid)))


@pytest.mark.parametrize("fitted_before", [False, True])
def test_simple_df_after_hsvd(fid, fitted_before):
    """simple_df was None, or from an earlier fit with prior knowledge"""
    opts = init(fid)
    params = quiet(pyAMARES.HSVDinitializer, opts, num_of_component=2)
    if fitted_before:
        named = lmfit.Parameters()  # The same peak with a name instead of a number
        for name, p in opts.initialParams.items():
            named.add(name.split("_")[0] + "_PCr", p.value, min=p.min, max=p.max)
        opts = fit(opts, named)
        assert opts.metabolites == ["PCr"]
    result = fit(opts, params)
    table = result.simple_df.data
    assert list(table.index) == list(result.result_multiplets.index)
    pd.testing.assert_frame_equal(table, result.result_multiplets[table.columns])
    assert not hasattr(result, "result_sum") and not hasattr(result, "metabolites")


def test_phasing_does_not_change_the_residual():
    """The original and the fitted spectrum were phased separately, which made a false residual"""
    fid = pyAMARES.readmrs(FID_31P)
    opts = quiet(
        pyAMARES.initialize_FID, fid, PK_31P, MHz=120, sw=10000, deadtime=300e-6
    )
    model = uninterleave(multieq6(opts.initialParams, opts.timeaxis))
    lines = {}
    for ifphase in (False, True):
        opts.plotParameters.ifphase = ifphase
        ax = matplotlib.figure.Figure().subplots()
        plot_fit(ax, fid, model, opts.ppm, plotParameters=opts.plotParameters)
        fitted, original, residual = (line.get_ydata() for line in ax.lines)
        np.testing.assert_allclose(residual, original - fitted, atol=1e-9)
        ax = matplotlib.figure.Figure().subplots()
        plot_fit(
            ax, fid, model, opts.ppm, mode="abs", plotParameters=opts.plotParameters
        )
        lines[ifphase] = ax.lines[2].get_ydata()
    np.testing.assert_allclose(lines[True], lines[False], rtol=1e-6, atol=1e-6)


def test_verbose_crlb_without_prior_knowledge():
    """verbose=True raised an AttributeError without a prior knowledge matrix"""
    jacobian = np.random.default_rng(0).normal(size=(20, 3))
    expected = pyAMARES.util.crlb.calculateCRB(jacobian, 1.0)
    verbose = pyAMARES.util.crlb.calculateCRB(jacobian, 1.0, verbose=True)
    np.testing.assert_array_equal(verbose, expected)


TWO_PEAKS = """Index,A,B
Initial Values,,
amplitude,1,{amplitude}
chemicalshift,0,-2.5
linewidth,20,20
phase,0,{phase}
g,{g},{g}
Bounds,,
amplitude,"(0,","(0,"
chemicalshift,"(-0.2,0.2)","(-2.7,-2.3)"
linewidth,"(1,80)","(1,80)"
phase,"(-180,180)","(-180,180)"
g,"({g},{g})","({g},{g})"
"""


def two_peaks(tmp_path, fid=None, amplitude=0.5, phase=0, g=0, **kwargs):
    """31P at 3 T, two peaks with the amplitudes 1 and 0.5, and a phase of 0"""
    path = tmp_path / "two_peaks.csv"
    path.write_text(TWO_PEAKS.format(amplitude=amplitude, phase=phase, g=g))
    settings = dict(MHz=51.7, sw=5000, deadtime=3e-4)
    kwargs = dict(priorknowledgefile=str(path), g_global=False, **settings, **kwargs)
    if fid is None:
        params = quiet(pyAMARES.initialize_FID, fid=None, **kwargs).initialParams
        fid = simulate_fid(params, fid_len=1024, snr_target=None, **settings)
    opts = quiet(pyAMARES.initialize_FID, fid=fid, **kwargs)
    # Do not start at the true values. Without any residual, the CRLBs cannot be calculated
    opts.initialParams["dk_A"].value *= 1.2
    opts.initialParams["ak_A"].value *= 0.9
    return opts


def water_and_noise(opts, amplitude, sd, seed=0):
    """Another line at 20 ppm, outside the fitted range, and noise"""
    rng = np.random.default_rng(seed)
    noise = rng.normal(size=(2, len(opts.fid)), scale=sd)
    exponent = 2j * np.pi * 20 * opts.MHz - np.pi * 10
    water = amplitude * np.exp(exponent * opts.timeaxis)
    return opts.fid + water + noise[0] + 1j * noise[1]


@pytest.mark.parametrize("phase", [0, "A"])  # Free, or linked to the first peak
@pytest.mark.parametrize("g", [0, 0.5])
@pytest.mark.parametrize("ppm_range", [(10, -10), (5, -5)])
def test_filter_fid_by_ppm_keeps_the_peaks(tmp_path, phase, g, ppm_range):
    """The filter changed the amplitudes by up to 100% and the phases by up to 130 degrees"""
    opts = pyAMARES.filter_fid_by_ppm(two_peaks(tmp_path, phase=phase, g=g), ppm_range)
    result = fit(opts)
    table = result.result_multiplets
    np.testing.assert_allclose(table["amplitude"], [1, 0.5], rtol=1e-3)
    np.testing.assert_allclose(table["phase(deg)"], 0, atol=0.1)
    np.testing.assert_allclose(result.fitted_fid, opts.fid, atol=1e-3)


def test_filter_twice(tmp_path):
    opts = pyAMARES.filter_fid_by_ppm(two_peaks(tmp_path, phase="A"), (10, -10))
    opts = pyAMARES.filter_fid_by_ppm(opts, (6, -8))
    result = fit(opts)
    amplitudes = result.result_multiplets["amplitude"]
    np.testing.assert_allclose(amplitudes, [1, 0.5], rtol=1e-3)
    assert -8.2 < opts.ppm[result.fitted_points[0]] < -7.8
    assert 5.8 < opts.ppm[result.fitted_points[1] - 1] < 6.2


def test_hsvd_of_a_filtered_fid(tmp_path):
    """The components are those of the filtered FID, but the fit applies the filter to them"""
    opts = pyAMARES.filter_fid_by_ppm(two_peaks(tmp_path), (10, -10))
    params = quiet(pyAMARES.HSVDinitializer, opts, num_of_component=2)
    peaks = sorted(name[3:] for name in params if name.startswith("ak"))
    components = [params[f"ak_{p}"] * np.exp(1j * params[f"phi_{p}"]) for p in peaks]
    components = sorted(components, key=np.abs)
    np.testing.assert_allclose(components, [0.5, 1], atol=0.02)


def test_filter_needs_a_matching_objective(tmp_path):
    opts = pyAMARES.filter_fid_by_ppm(two_peaks(tmp_path), (10, -10))
    with pytest.raises(TypeError, match="fir_filters"):
        fit(opts, objective_func=lambda params, x, fid: multieq6(params, x, fid))
    # The FID is not filtered any more
    opts.fid = two_peaks(tmp_path).fid
    with captured_warnings() as messages:
        result = fit(opts)
    assert any("without the filter" in message for message in messages)
    assert result.fitted_points is None
    amplitudes = result.result_multiplets["amplitude"]
    np.testing.assert_allclose(amplitudes, [1, 0.5], rtol=1e-6)


@pytest.mark.parametrize("noise_var", ["OXSA", "jMRUI"])
@pytest.mark.parametrize("method", ["fit_range", "filter", "partial"])
def test_crlb_of_a_part_of_the_spectrum(tmp_path, method, noise_var):
    """The signal outside the range was counted as noise, or the noise removed by the filter was missing"""
    clean = two_peaks(tmp_path)
    fids = [water_and_noise(clean, amplitude, 0.02) for amplitude in (0, 10)]

    def crlbs(fid, noise_var):
        opts = two_peaks(tmp_path, fid, noise_var=noise_var)
        kwargs = {}
        if method == "filter":
            opts = pyAMARES.filter_fid_by_ppm(opts, (10, -10))
        elif method == "fit_range":
            kwargs = dict(fit_range=(10, -10))
        else:  # The only way to use a range in a batch
            first, last = pyAMARES.util.get_ppm_limit(opts.ppm, (10, -10))
            objective = functools.partial(
                pyAMARES.objective_range, fit_range=(first, last + 1)
            )
            kwargs = dict(objective_func=objective)
        table = fit(opts, **kwargs).result_multiplets
        return table["CRLB(%)"], 100 * table["sd"] / table["amplitude"]

    expected, _ = crlbs(fids[0], 0.02**2)  # From the true noise
    for fid in fids:
        crlb, sd = crlbs(fid, noise_var)
        if noise_var == "OXSA":
            np.testing.assert_allclose(crlb, sd, rtol=0.02)
        if method == "filter" or fid is fids[0]:
            np.testing.assert_allclose(crlb, expected, rtol=0.2)
        else:  # The tail of the other line inside the range remains. It was about 60% with the whole FID
            assert (crlb < 15).all()


def test_unlimited_crlb_is_unchanged(fid):
    """Without a range, the noise is still the SD of the real part of the residual, as in OXSA"""
    result = fit(init(fid))
    assert result.fitted_points is None
    residual = result.fitted_fid - result.fid
    assert result.variance == pytest.approx(np.var(residual.real), rel=1e-9)


@pytest.mark.parametrize("npts", [256, 255])
def test_frequency_axis(npts):
    """The axis was up to one point off, because it ended at sw / 2"""
    opts = init(np.ones(npts, dtype=complex))
    assert opts.ppm[npts // 2] == 0
    for point in (0, npts // 2, npts // 2 + 7, npts - 1):
        tone = np.exp(2j * np.pi * opts.Hz[point] * opts.timeaxis)
        spectrum = np.abs(np.fft.fftshift(np.fft.fft(tone)))
        assert spectrum.argmax() == point
        assert spectrum[point] == pytest.approx(npts)


def test_fit_range_uses_both_ends(fid):
    opts = init(fid)
    first, last = 100, 140
    result = fit(opts, fit_range=(opts.ppm[last], opts.ppm[first]))
    assert result.fitted_points == (first, last + 1)
    assert len(result.out_obj.residual) == 2 * (last + 1 - first)


def test_batch_with_filter(tmp_path):
    clean = two_peaks(tmp_path, phase="A")
    fids = np.array([water_and_noise(clean, 10, 0.02, seed) for seed in range(3)])
    shared = pyAMARES.filter_fid_by_ppm(two_peaks(tmp_path, fids[0]), (10, -10))
    run = functools.partial(
        quiet,
        pyAMARES.util.run_parallel_fitting_with_progress,
        FIDobj_shared=shared,
        initial_params=clean.initialParams,
        num_workers=2,
        notebook=False,
        logfilename=str(tmp_path / "batch.log"),
    )
    with captured_warnings() as messages:
        tables = run(fids, preprocess=True)
    assert not any("WARNING" in m for m in messages)  # "There is no styled_df!"
    for table in tables:
        np.testing.assert_allclose(table["amplitude"], [1, 0.5], rtol=0.05)
        assert (table["CRLB(%)"] < 5).all()
    single = fit(shared, clean.initialParams, method="leastsq", fit_kws="legacy")
    np.testing.assert_allclose(
        tables[0]["amplitude"], single.result_multiplets["amplitude"], rtol=1e-6
    )
    # As they are: nothing is known about their filter
    with captured_warnings() as messages:
        tables = run(np.array([clean.fid]), preprocess=False)
    assert any("filter_fid_by_ppm" in message for message in messages)
    np.testing.assert_allclose(tables[0]["amplitude"], [1, 0.5], rtol=1e-3)


@pytest.mark.parametrize("fit_kws", ["legacy", None, "dict"])
def test_batch_advice_for_unfinished_fits(tmp_path, fit_kws, monkeypatch):
    """It suggested fit_kws=None even if this was used"""
    import pyAMARES.util.multiprocessing as batch

    table = pd.DataFrame()
    table.attrs["aborted"] = True

    class Executor:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def submit(self, *args, **kwargs):
            future = concurrent.futures.Future()
            future.set_result(table)
            return future

    monkeypatch.setattr(batch, "ProcessPoolExecutor", Executor)
    opts = two_peaks(tmp_path)
    with captured_warnings() as messages:
        quiet(
            batch.run_parallel_fitting_with_progress,
            np.array([opts.fid]),
            opts,
            opts.initialParams,
            notebook=False,
            logfilename=str(tmp_path / "batch.log"),
            fit_kws={"max_nfev": 5} if fit_kws == "dict" else fit_kws,
        )
    (advice,) = [m for m in messages if "1 of 1 fits stopped" in m]
    assert "max_nfev" in advice
    assert ("fit_kws=None" in advice) == (fit_kws == "legacy")


@pytest.mark.parametrize("link", ["0.5*A", "A*0.5", "A/2", "(A)/2"])
def test_link_that_starts_with_a_number(tmp_path, link):
    """0.5*A raised a SyntaxError without any text"""
    result = fit(two_peaks(tmp_path, two_peaks(tmp_path).fid, amplitude=link))
    np.testing.assert_allclose(
        result.result_multiplets["amplitude"], [1, 0.5], rtol=1e-6
    )
    assert "ak_A" in result.fittedParams["ak_B"].expr


def test_value_with_a_unit_is_explained(tmp_path):
    with pytest.raises(ValueError, match="'0.5ppm', the amplitude of B"):
        two_peaks(tmp_path, amplitude="0.5ppm")


def doublet(tmp_path, ratio):
    path = tmp_path / "doublet.csv"
    text = TWO_PEAKS.format(amplitude=ratio, phase="A", g=0).replace("-2.5", "-0.3")
    text = text.replace('"(-2.7,-2.3)"', '"(-0.4,-0.2)"').replace(
        "(-0.2,0.2)", "(-0.1,0.1)"
    )
    path.write_text(text.replace("Index,A,B", "Index,A,A2"))
    settings = dict(MHz=51.7, sw=5000, deadtime=3e-4)
    kwargs = dict(priorknowledgefile=str(path), **settings)
    params = quiet(pyAMARES.initialize_FID, fid=None, **kwargs).initialParams
    np.random.seed(0)
    fid = simulate_fid(params, fid_len=1024, snr_target=20, **settings)
    return fit(quiet(pyAMARES.initialize_FID, fid=fid, **kwargs))


def test_crlb_of_a_multiplet(tmp_path):
    """It was the CRLB of the first line"""
    linked = doublet(tmp_path, "A*0.5")
    lines = linked.result_multiplets["CRLB(%)"]
    np.testing.assert_allclose(linked.result_sum.loc["A", "CRLB(%)"], lines, rtol=1e-6)

    free = doublet(tmp_path, 0.5)
    params = list(free.fittedParams.values())
    names = [p.name for p in params if p.vary]
    # From the Fisher matrix. Both lines have the same phase
    jacobian = uninterleave(pyAMARES.kernel.Jac6(free.fittedParams, free.timeaxis))
    columns = {p.name: jacobian[:, i].copy() for i, p in enumerate(params)}
    columns["phi_A"] += columns["phi_A2"]
    jacobian = np.array([columns[name] for name in names]).T
    fisher = np.real(jacobian.conj().T @ jacobian) / free.variance
    weights = np.array([name.startswith("ak") for name in names], dtype=float)
    expected = np.sqrt(weights @ np.linalg.inv(fisher) @ weights)
    table = free.result_sum.loc["A"]
    assert table["CRLB(%)"] == pytest.approx(100 * expected / table["amplitude"], 1e-4)
    assert table["CRLB(%)"] < 0.7 * free.result_multiplets["CRLB(%)"].min()


def test_delta_phase(tmp_path):
    """Some GE 7T scanners have an arbitrary phase"""
    settings = dict(MHz=120, sw=10000, deadtime=300e-6)
    fid = pyAMARES.readmrs(FID_31P)
    tables = []
    for angle in (0, 170):
        rotated = fid * np.exp(1j * np.deg2rad(angle))
        opts = quiet(
            pyAMARES.initialize_FID, rotated, PK_31P, delta_phase=angle, **settings
        )
        for name, p in opts.initialParams.items():
            if name.startswith("phi"):
                assert p.value == pytest.approx(np.deg2rad(angle))
                assert p.max == pytest.approx(np.pi)  # The limits do not change
        tables.append(fit(opts, method="leastsq").result_multiplets)
    np.testing.assert_allclose(
        tables[0]["amplitude"], tables[1]["amplitude"], rtol=1e-3, atol=1e-3
    )
    # Values outside the limits are set to the limit, and fixed phases are not shifted
    path = tmp_path / "limits.csv"
    text = TWO_PEAKS.format(amplitude=0.5, phase=0, g=0)
    path.write_text(text.replace('"(-180,180)","(-180,180)"', '"(-20,20)","(0,0)"'))
    params = quiet(pyAMARES.initialize_FID, None, str(path), delta_phase=90)
    params = params.initialParams
    assert params["phi_A"].value == pytest.approx(np.deg2rad(20))
    assert params["phi_B"].value == 0 and not params["phi_B"].vary


def test_hsvd_threshold_is_a_linewidth():
    """lw_threshold was compared with the damping factor, i.e. pi * linewidth."""
    params = init(None).initialParams
    params["dk_Peak_A"].value = 60 * np.pi
    params["dk_Peak_B"].value = 130 * np.pi
    with captured_warnings() as messages:
        kept = quiet(
            pyAMARES.HSVDinitializer,
            init(make_fid(params)),
            num_of_component=2,
            lw_threshold=100,
        )
    widths = [kept[name].value / np.pi for name in kept if name.startswith("dk")]
    np.testing.assert_allclose(widths, [60], rtol=0.2)
    assert not any("lw_threshold" in message for message in messages)  # Only if verbose


def test_command_line_without_output(tmp_path, monkeypatch):
    """amaresFit without -o crashed after the fit; --truncate_initial_points was ignored."""
    import matplotlib.pyplot as plt

    from pyAMARES.script import amaresfit

    plt.switch_backend("Agg")
    monkeypatch.chdir(tmp_path)
    arguments = ["amaresFit", "-f", FID_31P, "-p", PK_31P, "--deadtime", "300e-6"]
    arguments += ["--method", "leastsq", "--truncate_initial_points", "2"]
    monkeypatch.setattr("sys.argv", arguments)
    lengths = []
    plot = pyAMARES.plotAMARES

    def spy(fid_parameters, **kwargs):
        lengths.append(len(fid_parameters.fid))
        return plot(fid_parameters=fid_parameters, **kwargs)

    monkeypatch.setattr(pyAMARES, "plotAMARES", spy)
    quiet(amaresfit.main)
    plt.close("all")
    for extension in ("csv", "html", "svg"):
        assert (tmp_path / f"fid_amares.{extension}").exists()
    assert lengths == [len(pyAMARES.readmrs(FID_31P)) - 2]


def test_phase_without_bounds(fid):
    """phase(deg) was NaN if no peak had finite phase bounds."""
    fid_parameters = init(fid)
    for peak in ("Peak_A", "Peak_B"):
        fid_parameters.initialParams[f"phi_{peak}"].set(min=-np.inf, max=np.inf)
    phase = fit(fid_parameters, method="leastsq").result_multiplets["phase(deg)"]
    assert phase.between(-180, 180).all()
