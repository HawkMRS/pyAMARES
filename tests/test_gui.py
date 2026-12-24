# tests/test_gui.py
"""Run the web interface without a browser, using Streamlit's own test tool (AppTest)"""

import io
import os
import re

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("streamlit", minversion="1.56.0")

from streamlit.testing.v1 import AppTest  # noqa: E402

import pyAMARES  # noqa: E402
from pyAMARES.script import amaresfit_gui as gui  # noqa: E402

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

with open(os.path.join(CURRENT_DIR, "singlet.csv"), "rb") as f:
    SINGLET = f.read()


def start(mode="AMARES Fitting", demo=False):
    at = AppTest.from_file(gui.__file__, default_timeout=120).run()
    if mode != "AMARES Fitting":
        at.radio[0].set_value(mode).run()
    if demo:
        click(at, "Try Demo Mode")
    check(at)
    return at


def start_simulation(pk=SINGLET, sim_mode="Single FID", snr_key="single_snr", snr=0.0):
    at = start("Simple FID Simulation")
    by_label(at.radio, "Simulation Mode").set_value(sim_mode)
    upload_pk(at, "pk.csv", pk)
    at.number_input(key=snr_key).set_value(snr).run()
    check(at)
    return at


def by_label(elements, label):
    return next(e for e in elements if e.label == label)


def click(at, label):
    return by_label(at.button, label).click().run()


def upload_pk(at, name, data, mime="text/csv"):
    return at.file_uploader(key="pk_file").set_value((name, data, mime)).run()


def upload_fid(at, fid):
    buffer = io.BytesIO()
    np.save(buffer, fid)
    fid_file = ("fid.npy", buffer.getvalue(), "application/octet-stream")
    return at.file_uploader(key="analysis_fid").set_value(fid_file).run()


def edit_peak_a_amplitude(at, value):
    """Edit the prior knowledge table as a user would, without any further click"""
    editor = at.data_editor[0]
    assert editor.value.iloc[1, 0] == "amplitude"
    at.session_state[editor.key] = {
        "edited_rows": {1: {"Peak_A": value}},
        "added_rows": [],
        "deleted_rows": [],
    }


def check(at):
    assert [e.message for e in at.exception] == []
    assert [e.value for e in at.error] == []


def result_file(at, result, extension):
    files = at.session_state[result]["files"]
    return next(data for _, name, data, _ in files if name.endswith(extension))


def result_table(at):
    return pd.read_csv(io.StringIO(result_file(at, "fit_result", ".csv")), index_col=0)


def simulated_fid(at):
    check(at)
    return np.load(io.BytesIO(result_file(at, "sim_result", ".npy")))


def library_params(pk, tmp_path):
    pk_path = tmp_path / "library.csv"
    pk_path.write_bytes(pk)
    return pyAMARES.initialize_FID(
        fid=None, priorknowledgefile=str(pk_path), MHz=120.0, sw=10000.0
    ).initialParams


def library_fid(pk, tmp_path):
    """The noise-free FID according to the library"""
    return pyAMARES.kernel.fid.simulate_fid(
        library_params(pk, tmp_path),
        MHz=120.0,
        sw=10000.0,
        deadtime=0.0,
        fid_len=1024,
        snr_target=None,
    )


def test_demo_mode_sets_and_resets_the_dead_time():
    at = start()
    assert at.number_input(key="shared_deadtime").value == 0.0
    click(at, "Try Demo Mode")
    assert at.number_input(key="shared_deadtime").value == 300e-6
    assert len(at.data_editor) == 1
    click(at, "Exit Demo Mode")
    assert at.number_input(key="shared_deadtime").value == 0.0
    assert len(at.data_editor) == 0


def test_demo_fit_matches_the_library():
    at = start(demo=True)
    click(at, "Start AMARES Fitting")
    check(at)

    examples = os.path.join(os.path.dirname(pyAMARES.__file__), "examples")
    fid_parameters = pyAMARES.initialize_FID(
        pyAMARES.readmrs(os.path.join(examples, "fid.txt")),
        priorknowledgefile=os.path.join(examples, "example_human_brain_31P_7T.csv"),
        MHz=120.0,
        sw=10000.0,
        deadtime=300e-6,
    )
    expected = pyAMARES.fitAMARES(
        fid_parameters,
        fid_parameters.initialParams,
        method="least_squares",
        initialize_with_lm=True,
        ifplot=False,
        inplace=False,
    ).result_sum
    table = result_table(at)
    assert list(table.index) == list(expected.index)
    numeric = expected.select_dtypes("number").columns
    assert len(numeric) >= 5
    np.testing.assert_allclose(table[numeric], expected[numeric], rtol=1e-6)

    # The results stay after another interaction, and are marked once inputs change
    at.run()
    check(at)
    assert len(at.dataframe) == 2  # prior knowledge and results
    assert len(at.warning) == 0
    at.number_input(key="shared_mhz").set_value(121.0).run()
    assert len(at.dataframe) == 2
    assert "inputs have changed" in at.warning[0].value


def test_stopped_fit_shows_a_warning(tmp_path, monkeypatch):
    original = pyAMARES.fitAMARES

    def stopped(**kwargs):
        return original(**kwargs, fit_kws={"max_nfev": 10})

    at = start()
    upload_pk(at, "pk.csv", SINGLET)
    upload_fid(at, library_fid(SINGLET, tmp_path))
    monkeypatch.setattr(pyAMARES, "fitAMARES", stopped)
    click(at, "Start AMARES Fitting")
    check(at)
    assert len(at.warning) == 1
    assert "stopped before it converged" in at.warning[0].value

    # A new fit replaces the warning
    monkeypatch.setattr(pyAMARES, "fitAMARES", original)
    click(at, "Start AMARES Fitting")
    check(at)
    assert len(at.warning) == 0


def test_warning_about_a_clipped_link(tmp_path):
    # Peak_B is linked to Peak_A + 3 ppm, but its upper bound is lower
    lines = SINGLET.decode().splitlines()
    row = next(i for i, line in enumerate(lines) if line.startswith("chemicalshift"))
    lines[row] = "chemicalshift,5,Peak_A+3ppm"
    pk = "\n".join(lines).encode()
    fid = library_fid(SINGLET, tmp_path)
    bounds = next(
        i for i in range(row + 1, len(lines)) if lines[i].startswith("chemicalshift")
    )
    lines[bounds] = 'chemicalshift,"(4, 6)","(-10, 7)"'
    clipped = "\n".join(lines).encode()
    at = start()
    for table, count in ((pk, 0), (clipped, 1)):
        upload_pk(at, "pk.csv", table)
        upload_fid(at, fid)
        click(at, "Start AMARES Fitting")
        check(at)
        assert len(at.warning) == count
    assert "clipped to its bound" in at.warning[0].value


def test_warnings_of_other_sessions_are_not_shown():
    import threading

    with gui.captured_warnings() as messages:
        other = threading.Thread(target=gui.logger.warning, args=("other",))
        other.start()
        other.join()
        gui.logger.warning("mine")
    gui.logger.warning("later")
    assert messages == ["mine"]


def test_fit_with_one_peak(tmp_path):
    # There is no result_sum if there is only one peak
    pk = pd.read_csv(io.BytesIO(SINGLET), skiprows=1)[["Index", "Peak_A"]]
    pk = pk.to_csv(index=False).encode()
    at = start()
    upload_pk(at, "one_peak.csv", pk)
    upload_fid(at, library_fid(pk, tmp_path))
    click(at, "Start AMARES Fitting")
    check(at)
    np.testing.assert_allclose(result_table(at)["amplitude"], [10.0], rtol=1e-3)


def test_fit_with_hsvd_and_no_prior_knowledge(tmp_path):
    at = start()
    upload_fid(at, library_fid(SINGLET, tmp_path))
    click(at, "Start AMARES Fitting")
    assert "Please upload a Prior Knowledge file" in at.error[0].value
    by_label(at.checkbox, "Use HSVD for initial parameters").check().run()
    by_label(at.number_input, "Number of components for HSVD").set_value(2).run()
    click(at, "Start AMARES Fitting")
    check(at)
    amplitudes = sorted(result_table(at)["amplitude"])
    np.testing.assert_allclose(amplitudes, [8.0, 10.0], rtol=1e-2)


@pytest.mark.parametrize("use_pk_g", [False, True])
def test_g_from_prior_knowledge(tmp_path, monkeypatch, use_pk_g):
    at = start()
    upload_pk(at, "pk.csv", SINGLET)
    upload_fid(at, library_fid(SINGLET, tmp_path))
    at.checkbox(key="use_pk_g").set_value(use_pk_g).run()
    calls = {}
    original = pyAMARES.initialize_FID

    def spy(*args, **kwargs):
        calls.update(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(pyAMARES, "initialize_FID", spy)
    click(at, "Start AMARES Fitting")
    check(at)
    assert (calls["g_global"] is False) == use_pk_g


def test_edits_are_used_without_another_click(tmp_path):
    at = start_simulation()
    edit_peak_a_amplitude(at, "20")
    click(at, "Generate Simulated FID")
    edited = SINGLET.replace(b"amplitude,10,8", b"amplitude,20,8")
    np.testing.assert_allclose(simulated_fid(at), library_fid(edited, tmp_path))


def test_new_file_replaces_the_previous_table(tmp_path):
    at = start_simulation()
    edit_peak_a_amplitude(at, "20")
    click(at, "Generate Simulated FID")
    second = SINGLET.replace(b"amplitude,10,8", b"amplitude,3,4")
    upload_pk(at, "second.csv", second)
    click(at, "Generate Simulated FID")
    np.testing.assert_allclose(simulated_fid(at), library_fid(second, tmp_path))


def test_excel_gives_the_same_result_as_csv(tmp_path):
    pytest.importorskip("openpyxl")

    # Excel files have numbers in the cells, here below a comment row
    def to_number(cell):
        return float(cell) if re.fullmatch(r"-?\d+", str(cell)) else cell

    table = pd.read_csv(io.BytesIO(SINGLET), skiprows=1)
    table = table.apply(lambda column: column.astype(object).map(to_number))
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        table.to_excel(writer, index=False, startrow=1)
        writer.sheets["Sheet1"]["A1"] = "# a comment"
    at = start_simulation()
    upload_pk(at, "pk.xlsx", buffer.getvalue(), XLSX)
    click(at, "Generate Simulated FID")
    np.testing.assert_allclose(simulated_fid(at), library_fid(SINGLET, tmp_path))


def test_prior_knowledge_cannot_run_code(tmp_path):
    target = tmp_path / "created_by_prior_knowledge"
    attack = f"\"(open('{target}','w').write('x'),1)\"".encode()
    pk = SINGLET.replace(b'amplitude,"(0, "', b"amplitude," + attack)
    assert attack in pk
    at = start("Simple FID Simulation")
    upload_pk(at, "pk.csv", pk)
    click(at, "Generate Simulated FID")
    assert len(at.error) == 1
    assert not target.exists()


def test_simulated_files_can_be_read_back(tmp_path):
    at = start_simulation(snr=20.0)
    click(at, "Generate Simulated FID")
    fid = simulated_fid(at)
    for extension in (".txt", ".mat"):
        path = tmp_path / f"simulated{extension}"
        data = result_file(at, "sim_result", extension)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        np.testing.assert_allclose(pyAMARES.readmrs(str(path)), fid)


def test_batch_simulation_with_perturbation():
    import matplotlib.pyplot as plt

    figures = plt.get_fignums()
    at = start_simulation(sim_mode="Batch Simulation", snr_key="batch_snr", snr=20.0)
    by_label(at.checkbox, "Enable perturbation").check().run()
    click(at, "Generate Simulated FID")
    assert simulated_fid(at).shape == (10, 1024)
    assert len(at.session_state["sim_result"]["plots"]) == 2
    assert plt.get_fignums() == figures  # all closed


@pytest.mark.parametrize(
    "output, shape",
    [("Averaged FID (1D)", (1024,)), ("All Transients (2D)", (32, 1024))],
)
def test_transients(tmp_path, output, shape):
    at = start_simulation(sim_mode="Multiple Transients", snr_key="transient_snr")
    by_label(at.radio, "Choose output format:").set_value(output).run()
    click(at, "Generate Simulated FID")
    fid = simulated_fid(at)
    assert fid.shape == shape
    # Without noise, every transient and their average equal the single FID
    expected = np.broadcast_to(library_fid(SINGLET, tmp_path), shape)
    np.testing.assert_allclose(fid, expected, atol=1e-10)


def test_simulation_too_large_for_memory_is_refused():
    at = start_simulation(sim_mode="Multiple Transients", snr_key="transient_snr")
    by_label(at.radio, "Choose output format:").set_value("All Transients (2D)")
    by_label(at.number_input, "Number of transients").set_value(10000)
    at.number_input(key="sim_fid_len").set_value(8192).run()
    click(at, "Generate Simulated FID")
    assert "limit of 200 MB" in at.error[0].value


@pytest.mark.parametrize("override", [True, False])
def test_drift_does_not_change_the_first_point(tmp_path, override):
    params = library_params(SINGLET, tmp_path)
    drift, deadtime = 100.0, 300e-6
    perturbed, _ = gui.perturb_table(
        params,
        percentage=0,
        freq_shift=0,
        phase_shift=0,
        extra_freq_drift=drift,
        deadtime=deadtime,
        override_constraints=override,
    )
    for name in ("Peak_A", "Peak_B"):
        freq, phi = f"freq_{name}", f"phi_{name}"
        np.testing.assert_allclose(perturbed[freq].value, params[freq].value + drift)
        # The phase cancels the drift during the dead time
        np.testing.assert_allclose(
            perturbed[phi].value, params[phi].value - 2 * np.pi * drift * deadtime
        )
        assert np.isinf(perturbed[phi].max) == override
