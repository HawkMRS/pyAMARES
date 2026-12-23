# tests/test_regressions.py
import contextlib
import csv
import io
import os
import re

import numpy as np
import pandas as pd
import pytest

import pyAMARES
from pyAMARES.kernel.fid import simulate_fid
from pyAMARES.kernel.PriorKnowledge import evaluate_expression_with_units

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
PK = os.path.join(CURRENT_DIR, "singlet.csv")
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
