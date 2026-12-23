# tests/test_regressions.py
import contextlib
import csv
import io
import os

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
    pure = np.full(200000, 3 + 4j)
    np.random.seed(0)
    noisy = pyAMARES.add_noise_FID(pure, snr_target=20)
    noise = noisy - pure
    # |pure| = 5, so the SD of the complex noise is 5 / 20, split over two channels
    expected = 5 / 20 / np.sqrt(2)
    np.testing.assert_allclose(
        [noise.real.std(), noise.imag.std()], expected, rtol=0.01
    )
    assert abs(np.corrcoef(noise.real, noise.imag)[0, 1]) < 0.01
    snr = pyAMARES.fidSNR(noisy, indsignal=(0, len(pure)), pts_noise=len(pure))
    np.testing.assert_allclose(snr, 20, rtol=0.01)


def test_crlb_without_links_between_peaks(fid):
    """The CRLBs treated the fixed g as unknown if no parameters were linked."""
    result = fit(init(fid), method="leastsq").result_multiplets
    crlb = result["CRLB(%)"] / 100 * result["amplitude"]
    # The standard error of lmfit only includes the parameters that were fitted
    np.testing.assert_allclose(crlb, result["sd"], rtol=0.05)


def test_pmatrix_follows_links():
    """Links after one to a fixed or a linked parameter were assigned to the wrong one."""
    from lmfit import Parameters

    from pyAMARES.util.crlb import create_pmatrix

    params = Parameters()
    params.add("ak_fixed", value=2.0, vary=False)
    params.add("ak_free", value=3.0)
    params.add("ak_other", value=5.0)
    params.add("ak_a", expr="ak_fixed/2")
    params.add("ak_b", expr="ak_free/2")
    params.add("ak_c", expr="ak_b*3")
    params.add("ak_d", expr="ak_other")
    pmatrix = create_pmatrix(pyAMARES.parameters_to_dataframe(params))
    # Change of each parameter if one free parameter increases by 1
    before = np.array([p.value for p in params.values()])
    for column, name in enumerate(["ak_free", "ak_other"]):
        changed = params.copy()
        changed[name].value += 1
        after = np.array([p.value for p in changed.values()])
        np.testing.assert_allclose(pmatrix[:, column], after - before)
    assert pmatrix.shape == (7, 2)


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
