"""
Streamlit web interface of pyAMARES.

Run it locally with ``streamlit run pyAMARES/script/amaresfit_gui.py``.
Streamlit Community Cloud installs ``requirements.txt`` from this folder.
"""

import contextlib
import hashlib
import io
import os
import tempfile
import threading
from copy import deepcopy

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import streamlit as st
from loguru import logger
from scipy.io import savemat

import pyAMARES

st.set_page_config(page_title="PyAMARES Web Interface", layout="wide")

DOCS_URL = "https://pyamares.readthedocs.io/en/dev"
EXAMPLES_DIR = os.path.join(os.path.dirname(pyAMARES.__file__), "examples")
DEMO_FID = "fid.txt"
DEMO_PK = "example_human_brain_31P_7T.csv"

# The basic FID parameters, and their values for the demo data (31P at 7T)
DEFAULT_FID_PARAMETERS = {
    "shared_mhz": 120.0,
    "shared_sw": 10000.0,
    "shared_deadtime": 0.0,
}
DEMO_FID_PARAMETERS = {
    "shared_mhz": 120.0,
    "shared_sw": 10000.0,
    "shared_deadtime": 300e-6,
}

# Largest 2D array to simulate. It is held in memory about three times (array, NPY
# and MAT), and Streamlit Community Cloud stops an app that uses more than 2.7 GB.
MAX_SIMULATION_MB = 200


@st.cache_resource
def get_plot_lock():
    """
    One lock for all sessions. pyplot has a single "current figure" per process, so
    two users plotting at the same time could otherwise get each other's figure.
    """
    return threading.Lock()


@contextlib.contextmanager
def captured_warnings():
    """
    Collect the warnings of pyAMARES, which otherwise only appear in the server log.

    Only from the current thread, because every session shares the same logger.
    """
    messages = []
    thread_id = threading.get_ident()
    handler_id = logger.add(
        lambda message: messages.append(message.record["message"]),
        level="WARNING",
        filter=lambda record: record["thread"].id == thread_id,
    )
    try:
        yield messages
    finally:
        logger.remove(handler_id)


def read_example(filename):
    """Read an example file that is installed with pyAMARES"""
    with open(os.path.join(EXAMPLES_DIR, filename), "rb") as f:
        return f.read()


def read_prior_knowledge(filename, data):
    """
    Read a prior knowledge file into a dataframe, without its comment rows

    Args:
        filename (str): Name of the file. Its extension selects the format (CSV or XLSX).
        data (bytes): Content of the file.

    Returns:
        pandas.DataFrame: The prior knowledge table, with the row names as first column.
    """
    if filename.lower().endswith(".xlsx"):
        df = pd.read_excel(io.BytesIO(data), sheet_name=0, comment="#")
        # Through CSV, so that both formats give the same column types
        text = df.dropna(how="all").to_csv(index=False)
    else:
        lines = data.decode("utf-8-sig").splitlines()
        text = "\n".join(line for line in lines if "#" not in line)
    return pd.read_csv(io.StringIO(text))


def edit_prior_knowledge(filename, data):
    """
    Show the prior knowledge file in an editable table

    Returns:
        str or None: The table as shown, including any edits, in CSV format.
          None if the file cannot be read.
    """
    try:
        df = read_prior_knowledge(filename, data)
    except Exception as e:
        st.error(f"Error reading file: {e}")
        return None

    st.write("Prior Knowledge File Content (Editable):")
    st.info(
        "Edits are used right away. Comment rows (containing #) are filtered out "
        "and won't be shown in the editor."
    )
    # The key depends on the content, so edits never carry over to another file
    edited = st.data_editor(
        df,
        num_rows="dynamic",
        height=400,
        key=f"pk_editor_{hashlib.sha256(data).hexdigest()[:12]}",
    )
    pk_csv = edited.to_csv(index=False)
    st.download_button(
        "Export Modified PK Data",
        pk_csv,
        file_name="modified_pk_data.csv",
        mime="text/csv",
        on_click="ignore",
    )
    return pk_csv


def make_signature(*inputs):
    """Fingerprint of the inputs, to tell whether a result still belongs to them"""
    return hashlib.sha256(repr(inputs).encode()).hexdigest()


def show_downloads(files):
    """Show one download button for each (label, filename, content, mime type)"""
    for column, (label, filename, content, mime) in zip(st.columns(len(files)), files):
        with column:
            st.download_button(
                label, content, file_name=filename, mime=mime, on_click="ignore"
            )


def figure_to_png(fig):
    """Render a figure and close it, which frees its memory"""
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=200, bbox_inches="tight")
    plt.close(fig)
    return buffer.getvalue()


def fid_to_files(fid, name, label, ascii_format=True):
    """Convert an FID to the files offered for download"""
    files = []
    if ascii_format:
        buffer = io.StringIO()
        # Separated by a space, because pyAMARES.readmrs does not read tabs
        np.savetxt(
            buffer,
            np.column_stack((fid.real, fid.imag)),
            delimiter=" ",
            header="Real Imaginary",
        )
        files.append(
            (f"Download {label} (TXT)", f"{name}.txt", buffer.getvalue(), "text/plain")
        )
    buffer = io.BytesIO()
    np.save(buffer, fid)
    mime = "application/octet-stream"
    files.append((f"Download {label} (NPY)", f"{name}.npy", buffer.getvalue(), mime))
    buffer = io.BytesIO()
    savemat(buffer, {"fid": fid, "Description": "Simulated FID data from pyAMARES"})
    files.append((f"Download {label} (MAT)", f"{name}.mat", buffer.getvalue(), mime))
    return files


def perturb_value(value, percentage=5):
    """Apply random perturbation to a value"""
    percentage = float(percentage)
    factor = np.random.uniform(1 - percentage / 100, 1 + percentage / 100)
    return value * factor


def perturb_table(
    inputparams,
    percentage=5,
    freq_shift=5,
    phase_shift=0,
    extra_freq_drift=0,
    deadtime=300e-6,
    override_constraints=True,
):
    """Apply perturbation to parameter table"""
    params = deepcopy(inputparams)
    all_deltas = {}

    # Override constraints if requested
    if override_constraints:
        for param in params.values():
            param.min = -np.inf
            param.max = np.inf
            param.vary = True
            param.expr = None

    # Calculate deadtime-induced phase correction
    deadtime_phase_correction = (
        2 * np.pi * extra_freq_drift * deadtime if extra_freq_drift != 0 else 0
    )
    if deadtime_phase_correction != 0:
        logger.debug(
            f"deadtime_freq_phase_correction = {np.rad2deg(deadtime_phase_correction):.3f} degrees"
        )

    # Apply perturbations
    for param in params.values():
        original_value = param.value
        param_name = param.name

        if param_name.startswith(("ak", "dk")):
            param.value = perturb_value(param.value, percentage)
            all_deltas[param_name] = param.value - original_value

        elif param_name.startswith("freq"):
            freq_random_shift = np.random.uniform(-freq_shift, freq_shift)
            param.value += extra_freq_drift + freq_random_shift
            all_deltas[param_name] = extra_freq_drift + freq_random_shift

        elif param_name.startswith("phi"):
            phase_random_shift = np.random.uniform(
                -np.deg2rad(phase_shift), np.deg2rad(phase_shift)
            )
            # Chu-Yu wanted it this way: with frequency drift, no first point phase change happens
            corrected_phase = (
                param.value + phase_random_shift - deadtime_phase_correction
            )
            param.value = np.angle(np.exp(1j * corrected_phase))
            all_deltas[param_name] = param.value - original_value

    # Find the ak parameter with the biggest absolute perturbation
    ak_deltas = {k: v for k, v in all_deltas.items() if k.startswith("ak")}
    biggest_ak_name = max(ak_deltas.items(), key=lambda x: abs(x[1]))[0]
    suffix = biggest_ak_name.split("_", 1)[1]

    # Create simplified deltas for this parameter group
    deltas = {
        param_type: all_deltas.get(f"{param_type}_{suffix}")
        for param_type in ["ak", "dk", "freq", "phi"]
        if f"{param_type}_{suffix}" in all_deltas
    }

    return params, deltas


def plot_drift_arrays(ak_arr, dk_arr, freq_arr, phase_arr):
    """Plot 4 drift arrays in a 2x2 grid"""
    fig, axes = plt.subplots(2, 2, figsize=(12, 8))

    # Convert phase from radians to degrees
    phase_deg_arr = np.rad2deg(phase_arr)

    # Data and labels for each subplot
    data = [ak_arr, dk_arr, freq_arr, phase_deg_arr]
    ylabels = [
        "Amplitude Drift",
        "LW Drift(Hz)",
        "Freq Drift (Hz)",
        "Phase Drift (Deg)",
    ]

    # Create x-axis (scan numbers)
    x = np.arange(len(ak_arr))

    # Plot each array
    for i, (ax, y_data, ylabel) in enumerate(zip(axes.flat, data, ylabels)):
        ax.plot(x, y_data, "o-", linewidth=1, markersize=3)
        ax.set_xlabel("Scan Number")
        ax.set_ylabel(ylabel)
        ax.grid(True, alpha=0.3)

    fig.tight_layout()
    return fig


def generate_spectrum_preview(
    fid, sw, mhz, indsignal_start=0, indsignal_end=10, pts_noise=200, xlim=None
):
    """Generate a preview plot of the spectrum

    Parameters:
    -----------
    fid : array_like
        1D or 2D FID data. If 2D, first dimension is number of scans
    sw : float
        Spectral width in Hz
    mhz : float
        Spectrometer frequency in MHz
    indsignal_start : int
        Start index for SNR calculation
    indsignal_end : int
        End index for SNR calculation
    pts_noise : int
        Number of points from end for noise estimation
    xlim : tuple, optional
        Chemical shift limits for x-axis

    Returns:
    --------
    fig : matplotlib.figure.Figure
        Figure object containing the plots
    """
    # Check if fid is 1D or 2D
    if fid.ndim == 1:
        # 1D case - original behavior
        fids_to_plot = [fid]
        scan_indices = [0]
        is_multiscan = False
    else:
        # 2D case - first dimension is number of scans
        n_scans = fid.shape[0]
        is_multiscan = True

        if n_scans <= 10:
            # Plot all scans
            scan_indices = list(range(n_scans))
        else:
            # Select every Nth scan to get ~10 total
            step = max(1, n_scans // 10)
            scan_indices = list(range(0, n_scans, step))[:10]

        fids_to_plot = [fid[i] for i in scan_indices]

    # Create figure with appropriate number of subplots
    if is_multiscan:
        fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(10, 12))
    else:
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(10, 8))

    # Collect SNR values for title
    snr_values = []

    # For averaging (multiscan case)
    if is_multiscan:
        averaged_fid = np.mean([fid[i] for i in scan_indices], axis=0)

    # Process and plot each FID
    for idx, (current_fid, scan_idx) in enumerate(zip(fids_to_plot, scan_indices)):
        # Fourier transform
        spectrum = np.fft.fftshift(np.fft.fft(current_fid))

        # Create frequency axis
        n_points = len(current_fid)
        freq = np.linspace(-sw / 2, sw / 2, n_points)
        ppm = freq / mhz

        # Calculate SNR using the provided parameters
        snr = pyAMARES.fidSNR(
            current_fid, indsignal=(indsignal_start, indsignal_end), pts_noise=pts_noise
        )
        snr_values.append(snr)

        # Create labels for real and magnitude plots
        if is_multiscan:
            label_real = f"Scan {scan_idx + 1} (SNR: {snr:.1f})"
            label_mag = f"Scan {scan_idx + 1}"
            alpha = 0.7
        else:
            label_real = f"SNR: {snr:.1f}"
            label_mag = "Spectrum"
            alpha = 1.0

        # Plot real part of spectrum
        ax1.plot(ppm, spectrum.real, label=label_real, alpha=alpha)

        # Plot magnitude spectrum
        ax2.plot(ppm, np.abs(spectrum), label=label_mag, alpha=alpha)

    # Configure first two axes
    ax1.set_xlabel("Chemical Shift (ppm)")
    ax1.set_ylabel("Real Part")

    # Create informative title
    if is_multiscan:
        mean_snr = np.mean(snr_values)
        std_snr = np.std(snr_values)
        title_real = f"Individual Scans - Real Part ({len(fids_to_plot)} selected scans, SNR: {mean_snr:.1f}±{std_snr:.1f})"
        title_mag = f"Individual Scans - Magnitude ({len(fids_to_plot)} selected scans)"
    else:
        title_real = f"Simulated Spectrum - Real Part (SNR: {snr_values[0]:.1f})"
        title_mag = "Simulated Spectrum - Magnitude"

    ax1.set_title(title_real)
    ax1.invert_xaxis()
    if xlim:
        ax1.set_xlim(xlim)
    ax1.grid(True, alpha=0.3)

    # Only show legend if not too many scans (to avoid clutter)
    if len(fids_to_plot) <= 5:
        ax1.legend()

    ax2.set_xlabel("Chemical Shift (ppm)")
    ax2.set_ylabel("Magnitude")
    ax2.set_title(title_mag)
    ax2.invert_xaxis()
    if xlim:
        ax2.set_xlim(xlim)
    ax2.grid(True, alpha=0.3)

    # Only show legend if not too many scans
    if len(fids_to_plot) <= 5:
        ax2.legend()

    # Add averaged spectrum plot for multiscan data
    if is_multiscan:
        # Process averaged FID
        averaged_spectrum = np.fft.fftshift(np.fft.fft(averaged_fid))
        n_points = len(averaged_fid)
        freq = np.linspace(-sw / 2, sw / 2, n_points)
        ppm = freq / mhz

        # Calculate SNR for averaged spectrum
        averaged_snr = pyAMARES.fidSNR(
            averaged_fid,
            indsignal=(indsignal_start, indsignal_end),
            pts_noise=pts_noise,
        )

        # Plot both real and magnitude on the same axis
        ax3.plot(
            ppm,
            averaged_spectrum.real,
            "b-",
            label=f"Real (SNR: {averaged_snr:.1f})",
            linewidth=1.5,
        )
        ax3.plot(ppm, np.abs(averaged_spectrum), "r-", label="Magnitude", linewidth=1.5)

        ax3.set_xlabel("Chemical Shift (ppm)")
        ax3.set_ylabel("Signal Intensity")
        ax3.set_title(f"Averaged Spectrum (SNR: {averaged_snr:.1f})")
        ax3.invert_xaxis()
        if xlim:
            ax3.set_xlim(xlim)
        ax3.grid(True, alpha=0.3)
        ax3.legend()

    fig.tight_layout()
    return fig


def run_fit(fid_name, fid_data, pk_csv, output_prefix, settings):
    """
    Fit an FID with AMARES

    Args:
        fid_name (str): Name of the FID file. Its extension selects the format.
        fid_data (bytes): Content of the FID file.
        pk_csv (str or None): Prior knowledge in CSV format. Optional with HSVD.
        output_prefix (str): Prefix of the names of the result files.
        settings (dict): ``initialize``, the arguments of ``initialize_FID``;
          ``fit``, the arguments of ``fitAMARES``; ``plot``, the plotting parameters;
          and ``hsvd_components``, the number of HSVD components or None.

    Returns:
        dict: The result table, the files to download, the plot in SVG format and
          the warnings.
    """
    hsvd_components = settings["hsvd_components"]
    if pk_csv is None and hsvd_components is None:
        raise ValueError(
            "Please upload a Prior Knowledge file, or use HSVD for initial parameters."
        )

    with tempfile.TemporaryDirectory() as temp_dir, captured_warnings() as messages:
        fid_path = os.path.join(temp_dir, "fid" + os.path.splitext(fid_name)[1])
        with open(fid_path, "wb") as f:
            f.write(fid_data)
        pk_path = None
        if pk_csv is not None:
            pk_path = os.path.join(temp_dir, "pk.csv")
            with open(pk_path, "w", encoding="utf-8") as f:
                f.write(pk_csv)

        fid_parameters = pyAMARES.initialize_FID(
            pyAMARES.readmrs(fid_path),
            priorknowledgefile=pk_path,
            preview=False,
            **settings["initialize"],
        )
        if hsvd_components is None:
            fitting_parameters = fid_parameters.initialParams
        else:
            fitting_parameters = pyAMARES.HSVDinitializer(
                fid_parameters=fid_parameters,
                num_of_component=hsvd_components,
                preview=False,
            )

        fitted = pyAMARES.fitAMARES(
            fid_parameters=fid_parameters,
            fitting_parameters=fitting_parameters,
            ifplot=False,
            inplace=False,
            **settings["fit"],
        )

        for name, value in settings["plot"].items():
            setattr(fitted.plotParameters, name, value)
        svg_path = os.path.join(temp_dir, "fit.svg")
        with get_plot_lock():
            pyAMARES.plotAMARES(fid_parameters=fitted, filename=svg_path)
            plt.close(plt.gcf())
        with open(svg_path, encoding="utf-8") as f:
            svg = f.read()

    # max_nfev cannot be set here, and the warning also appears if only the
    # initializer stopped, which does not matter if the fit itself converged
    warnings = [m for m in dict.fromkeys(messages) if "max_nfev" not in m]
    if fitted.out_obj.aborted:
        warnings.insert(
            0,
            "The fit stopped before it converged. These are the best results found "
            "until then. Please check the initial values and bounds.",
        )

    # There is no sum over multiplets with HSVD, or if there is only one peak
    if hsvd_components is None and hasattr(fitted, "result_sum"):
        table = fitted.result_sum
    else:
        table = fitted.result_multiplets
    if hsvd_components is None and fitted.simple_df is not None:
        shown_table = fitted.simple_df
    else:
        shown_table = pyAMARES.highlight_dataframe(fitted.result_multiplets)

    return {
        "table": shown_table,
        "svg": svg,
        "warnings": warnings,
        "files": [
            (
                "Download CSV Results",
                f"{output_prefix}.csv",
                table.to_csv(),
                "text/csv",
            ),
            (
                "Download HTML Report",
                f"{output_prefix}.html",
                fitted.styled_df.to_html(),
                "text/html",
            ),
            ("Download SVG Plot", f"{output_prefix}.svg", svg, "image/svg+xml"),
        ],
    }


def simulate_fids(params, num_fids, freq_drift, perturbation, average, **kwargs):
    """
    Simulate one or more FIDs

    Args:
        params (lmfit.Parameters): The parameters to simulate.
        num_fids (int): Number of FIDs.
        freq_drift (float): Frequency drift in Hz from the first to the last FID.
          It is only applied with ``perturbation``.
        perturbation (dict or None): Arguments of ``perturb_table``. None simulates
          every FID with the same parameters.
        average (bool): If True, return the average of the FIDs.
        **kwargs: Arguments of ``simulate_fid``.

    Returns:
        tuple: The FIDs, 1D if there is one FID or if they are averaged and 2D
          otherwise, and a dict of the parameter changes of each FID.
    """
    size_mb = num_fids * kwargs["fid_len"] * 16 / 1e6
    if not average and size_mb > MAX_SIMULATION_MB:
        raise ValueError(
            f"{num_fids} FIDs of {kwargs['fid_len']} points need {size_mb:.0f} MB, more "
            f"than the limit of {MAX_SIMULATION_MB} MB. Please simulate fewer FIDs or "
            "points, or choose the averaged output."
        )

    drift_per_fid = np.linspace(0, freq_drift, num_fids)
    changes = {name: np.zeros(num_fids) for name in ("ak", "dk", "freq", "phi")}
    fids = []
    total = 0
    progress_bar = st.progress(0.0) if num_fids > 1 else None
    for i in range(num_fids):
        fid_params = params
        if perturbation is not None:
            fid_params, deltas = perturb_table(
                params, extra_freq_drift=drift_per_fid[i], **perturbation
            )
            for name in changes:
                changes[name][i] = deltas.get(name, 0.0)
        fid = pyAMARES.kernel.fid.simulate_fid(fid_params, preview=False, **kwargs)
        if average:
            total = total + fid
        else:
            fids.append(fid)
        if progress_bar is not None:
            progress_bar.progress((i + 1) / num_fids)

    if average:
        return total / num_fids, changes
    return (fids[0] if num_fids == 1 else np.array(fids)), changes


def run_simulation(pk_csv, filename, sim_mode, average, show_preview, settings):
    """
    Simulate FIDs from prior knowledge

    Args:
        pk_csv (str): Prior knowledge in CSV format.
        filename (str): Prefix of the names of the output files.
        sim_mode (str): "Single FID", "Batch Simulation" or "Multiple Transients".
        average (bool): If True, average the transients.
        show_preview (bool): If True, plot the simulated spectra.
        settings (dict): The arguments of ``simulate_fids`` except ``params`` and
          ``average``.

    Returns:
        dict: A message, the files to download and the plots in PNG format.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        pk_path = os.path.join(temp_dir, "pk.csv")
        with open(pk_path, "w", encoding="utf-8") as f:
            f.write(pk_csv)
        params = pyAMARES.initialize_FID(
            fid=None,
            priorknowledgefile=pk_path,
            MHz=settings["MHz"],
            sw=settings["sw"],
            preview=False,
        ).initialParams

    fids, changes = simulate_fids(params, average=average, **settings)

    noise = {"indsignal": settings["indsignal"], "pts_noise": settings["pts_noise"]}
    num_fids = settings["num_fids"]
    if sim_mode == "Single FID":
        message = "Single FID simulation complete!"
        title = "Preview"
        files = fid_to_files(fids, filename, "FID")
    elif sim_mode == "Batch Simulation":
        message = f"Batch simulation complete! Generated {num_fids} FIDs."
        title = "Preview of the batch"
        files = fid_to_files(fids, f"{filename}_batch", "Batch", ascii_format=False)
    elif average:
        snr = pyAMARES.fidSNR(fids, **noise)
        message = f"Averaged {num_fids} transients! Final SNR ≈ {snr:.1f}"
        title = "Preview of Averaged Spectrum"
        files = fid_to_files(fids, f"{filename}_averaged", "Averaged FID")
    else:
        message = f"Generated {num_fids} transients! Output as 2D array."
        title = "Preview of All Transients"
        files = fid_to_files(
            fids, f"{filename}_transients", "All Transients", ascii_format=False
        )

    plots = []
    if show_preview:
        with get_plot_lock():
            fig = generate_spectrum_preview(
                fids,
                settings["sw"],
                settings["MHz"],
                indsignal_start=noise["indsignal"][0],
                indsignal_end=noise["indsignal"][1],
                pts_noise=noise["pts_noise"],
            )
            plots.append((title, figure_to_png(fig)))
            if settings["perturbation"] is not None and num_fids > 1:
                fig = plot_drift_arrays(
                    changes["ak"], changes["dk"], changes["freq"], changes["phi"]
                )
                plots.append(("Perturbed Parameters", figure_to_png(fig)))
    return {"message": message, "files": files, "plots": plots}


def show_outdated_warning(result, signature):
    if result["signature"] != signature:
        st.warning(
            "The inputs have changed. These results belong to the previous inputs, "
            "run again to update them."
        )


def enter_demo_mode():
    st.session_state.demo_mode = True
    st.session_state.update(DEMO_FID_PARAMETERS)


def exit_demo_mode():
    st.session_state.demo_mode = False
    st.session_state.update(DEFAULT_FID_PARAMETERS)
    st.session_state.pop("fit_result", None)
    st.session_state.pop("sim_result", None)


def input_file(label, demo_filename, demo_mode, **kwargs):
    """
    File uploader that falls back to an example file in demo mode

    Returns:
        tuple: Name and content of the file, or (None, None).
    """
    uploaded = st.file_uploader(label, **kwargs)
    if uploaded is not None:
        return uploaded.name, uploaded.getvalue()
    if demo_mode:
        st.info(f"Using demo file: {demo_filename}")
        return demo_filename, read_example(demo_filename)
    return None, None


def fitting_page(pk_csv, mhz, sw, deadtime, demo_mode):
    """Parameters, processing and results of the AMARES Fitting mode"""
    st.subheader("FID Data")
    fid_name, fid_data = input_file(
        "Upload FID file (e.g., CSV, TXT, NPY, or Matlab), "
        f"[File I/O Instruction]({DOCS_URL}/fileio.html)",
        DEMO_FID,
        demo_mode,
        key="analysis_fid",
    )

    st.markdown("---")
    st.header("Basic Fitting Parameters")
    with st.container(border=True):
        col1, col2, col3, col4 = st.columns(4)
        with col1:
            truncate_initial_points = st.number_input(
                "Truncate initial points",
                value=0,
                min_value=0,
                help="Truncate initial points from FID to remove fast decaying "
                "components (e.g. macromolecule). This usually makes baseline more flat.",
            )
        with col2:
            use_pk_g = st.session_state.get("use_pk_g", False)
            g_global = st.number_input(
                "Global g parameter",
                value=0.0,
                format="%.2f",
                disabled=use_pk_g,
                help="Global value for the `g` lineshape parameter. "
                "Defaults to 0.0 (Lorentzian).",
            )
            st.checkbox(
                "Use g from the prior knowledge",
                key="use_pk_g",
                help="Use the `g` values and bounds specified in the prior knowledge "
                "instead of the global g parameter.",
            )
        with col3:
            options = {
                "least_squares": "Trust Region Reflective (least_squares) ",
                "leastsq": "Levenberg–Marquardt (leastsq)",
            }
            method = st.selectbox(
                "Fitting method",
                options=list(options.keys()),
                index=0,
                format_func=lambda x: options[x],
                help="leastsq is faster, least_squares is better",
            )
        with col4:
            output_prefix = st.text_input(
                "Output file prefix",
                value="simple_example" if demo_mode else "amares_results",
            )

        col5, col6, col7 = st.columns([4, 2, 2])
        with col5:
            initialize_with_lm = st.checkbox(
                "Initialize Fitting Parameters with Levenberg-Marquardt method",
                value=True,
                help="If True, a Levenberg-Marquardt initializer (least_sq) is executed internally.",
            )
        with col6:
            flip_axis = st.checkbox(
                "Flip Spectrum Axis",
                help="If True, flip the FID axis by taking the complex conjugate.",
            )
        with col7:
            normalize_fid = st.checkbox(
                "Normalize FID data", help="If True, normalize the FID data."
            )

    with st.expander("Advanced Options", expanded=False):
        adv_col1, adv_col2 = st.columns([3, 1])
        with adv_col1:
            st.write("Advanced Fitting Options")
            sub_col1, sub_col2 = st.columns(2)
            with sub_col1:
                scale_amplitude = st.number_input(
                    "Scale amplitude",
                    value=1.0,
                    format="%.2f",
                    help="Scaling factor applied to the amplitude parameters loaded "
                    "from priorknowledgefile. Useful when prior knowledge amplitudes "
                    "significantly differ from the FID amplitude. Defaults to 1.0 "
                    "(no scaling).",
                )
                delta_phase = st.number_input(
                    "Additional phase shift (degrees)",
                    value=0.0,
                    format="%.1f",
                    help="Additional phase shift (in degrees) to be applied to the "
                    "prior knowledge phase values. Defaults to 0.0",
                )
                st.markdown(
                    "[Initialize the fitting parameters]"
                    f"({DOCS_URL}/notebooks/HSVDinitializer_unknowncompounds.html) "
                    "with HSVD",
                    help="If checked, the prior knowledge file will be ignored "
                    "and peaks will be numbered automatically using HSVD ",
                )
                use_hsvd = st.checkbox("Use HSVD for initial parameters")
            with sub_col2:
                carrier = st.number_input(
                    "Carrier frequency (ppm)",
                    value=0.0,
                    format="%.2f",
                    help="carrier frequency in ppm, often used for water (4.7 ppm) "
                    "or other reference metabolite such as Phosphocreatine "
                    "(0 ppm).",
                )
                ppm_offset = st.number_input(
                    "PPM offset",
                    value=0.0,
                    format="%.2f",
                    help=" Adjust the ppm in `priorknowledgefile`. Default 0 ppm",
                )
                hsvd_components = None
                if use_hsvd:
                    hsvd_components = st.number_input(
                        "Number of components for HSVD",
                        value=12,
                        min_value=1,
                        help="Number of components to decompose the FID into.",
                    )
        with adv_col2:
            st.write("Visualization Options")
            ifphase = st.checkbox(
                "Phase the spectrum",
                help="Turn on 0th and 1st "
                "order phasing for **visualization**. This does not "
                "affect the fitting.",
            )
            ifphase_components = st.checkbox(
                "Absorptive lineshape for fitted components",
                help="Show each fitted component in the bottom panel "
                "in absorptive lineshape for **visualization**. This "
                "does not affect the fitting.",
            )
            lb = st.number_input(
                "Line Broadening factor (Hz)",
                value=2.0,
                format="%.1f",
                help="Line broadening parameter in Hz, used for spectrum "
                "**visualization** only. Defaults to 2.0.",
            )
            xlim = None
            if st.checkbox("Use custom X-axis limits", value=demo_mode):
                x_min, x_max = st.slider(
                    "Display X-axis range (ppm)",
                    help="The x-axis limits for the **visualization** of spectrum in ppm. "
                    "This does not affect the fitting.",
                    min_value=-50.0,
                    max_value=50.0,
                    value=(-20.0, 10.0),
                    step=0.5,
                    format="%.1f",
                )
                xlim = (x_max, x_min)  # Inverted for MRS convention

    settings = {
        "initialize": {
            "MHz": mhz,
            "sw": sw,
            "deadtime": deadtime,
            "normalize_fid": normalize_fid,
            "scale_amplitude": scale_amplitude,
            "flip_axis": flip_axis,
            "carrier": carrier,
            "xlim": xlim,
            "ppm_offset": ppm_offset,
            "g_global": False if use_pk_g else g_global,
            "delta_phase": delta_phase,
            "truncate_initial_points": truncate_initial_points,
        },
        "fit": {"method": method, "initialize_with_lm": initialize_with_lm},
        "plot": {
            "ifphase": ifphase,
            "ifphase_components": ifphase_components,
            "lb": lb,
        },
        "hsvd_components": hsvd_components,
    }
    signature = make_signature(fid_name, fid_data, pk_csv, output_prefix, settings)

    if fid_data is None:
        st.info("Please upload a FID file to begin.")
    elif st.button("Start AMARES Fitting", type="primary", key="process_analysis"):
        st.session_state.pop("fit_result", None)
        with st.spinner("Processing data..."):
            try:
                result = run_fit(fid_name, fid_data, pk_csv, output_prefix, settings)
                st.session_state.fit_result = {**result, "signature": signature}
            except Exception as e:
                logger.exception("AMARES fitting failed")
                st.error(f"An error occurred during processing: {e}")

    result = st.session_state.get("fit_result")
    if result is not None:
        st.markdown("---")
        st.header("Analysis Results")
        show_outdated_warning(result, signature)
        for warning in result["warnings"]:
            st.warning(warning)
        st.subheader("Fitting Results")
        st.dataframe(result["table"])
        st.subheader("Download Results")
        show_downloads(result["files"])
        with st.expander("View Fitted Spectrum", expanded=True):
            st.image(result["svg"], width="stretch")


def simulation_page(pk_csv, mhz, sw, deadtime):
    """Parameters, processing and results of the Simple FID Simulation mode"""
    st.header("FID Simulation Parameters")
    st.info("Generate synthetic FID data from prior knowledge parameters")

    sim_mode = st.radio(
        "Simulation Mode",
        ["Batch Simulation", "Multiple Transients", "Single FID"],
        horizontal=True,
    )

    col1, col2, col3 = st.columns(3)
    with col1:
        sim_fid_len = st.number_input(
            "Number of points",
            value=1024,
            min_value=128,
            max_value=8192,
            step=128,
            key="sim_fid_len",
            help="Length of the simulated FID",
        )
    with col2:
        sim_filename = st.text_input(
            "Output filename prefix",
            value="simulated_fid",
            key="sim_filename",
            help="Base name for generated files",
        )
    with col3:
        extra_line_broadening = st.number_input(
            "Extra line broadening (Hz)",
            value=0.0,
            min_value=0.0,
            max_value=100.0,
            format="%.1f",
            key="extra_line_broadening",
            help="Additional line broadening to apply to all peaks in Hz",
        )

    # Mode-specific parameters
    num_fids = 1
    average = False
    col1, col2, col3 = st.columns(3)
    if sim_mode == "Single FID":
        with col1:
            snr = st.number_input(
                "Target SNR. Set to 0 for no noise",
                value=20.0,
                min_value=0.0,
                max_value=1000.0,
                format="%.1f",
                key="single_snr",
                help="Target signal-to-noise ratio. Set to 0 for no noise.",
            )
    elif sim_mode == "Batch Simulation":
        with col1:
            num_fids = st.number_input(
                "Number of simulations",
                value=10,
                min_value=2,
                max_value=1000,
                help="Number of FIDs to generate",
            )
        with col2:
            snr = st.number_input(
                "Target SNR for each spectrum in the batch. Set to 0 for no noise",
                value=20.0,
                min_value=0.0,
                max_value=1000.0,
                format="%.1f",
                key="batch_snr",
                help="SNR for each simulation",
            )
    else:  # Multiple Transients
        with col1:
            num_fids = st.number_input(
                "Number of transients",
                value=32,
                min_value=2,
                max_value=10000,
                help="Number of transients to average",
            )
        with col2:
            snr = st.number_input(
                "SNR per transient. Set to 0 for no noise",
                value=2.0,
                min_value=0.0,
                max_value=1000.0,
                format="%.1f",
                key="transient_snr",
                help="SNR for each individual transient",
            )
        with col3:
            st.metric(
                "Expected final SNR",
                f"{snr * np.sqrt(num_fids):.1f}" if snr > 0 else "Ideal (noise-free)",
                help="SNR improves with √N for N transients"
                if snr > 0
                else "Perfect signal conditions",
            )
        output_format = st.radio(
            "Choose output format:",
            ["Averaged FID (1D)", "All Transients (2D)"],
            index=0,
            help="Choose whether to output averaged FID or all individual transients",
        )
        average = output_format == "Averaged FID (1D)"

    st.subheader("Advanced Simulation Options")
    adv_col1, adv_col2 = st.columns(2)
    with adv_col1:
        indsignal_start = st.number_input(
            "Signal region start",
            value=0,
            min_value=0,
            help="Start index for SNR calculation",
        )
        indsignal_end = st.number_input(
            "Signal region end",
            value=10,
            min_value=1,
            help="End index for SNR calculation",
        )
    with adv_col2:
        pts_noise = st.number_input(
            "Noise points from the end of the FID",
            value=200,
            min_value=50,
            help="Number of points for noise estimation",
        )
        show_preview = st.checkbox(
            "Show spectrum preview",
            value=True,
            help="Display the simulated spectrum",
        )

    with st.expander("Parameter Perturbation", expanded=False):
        col1, col2, col3 = st.columns(3)
        with col1:
            use_perturbation = st.checkbox(
                "Enable perturbation",
                value=False,
                help="Add random variations to parameters",
            )
            override_constraints = st.checkbox(
                "Override Prior Knowledge Constraints",
                value=True,
                disabled=not use_perturbation,
                help="Allow perturbations to exceed prior knowledge bounds and constraints",
            )
        with col2:
            amp_perturb = st.number_input(
                "Amplitude variation (%)",
                value=1.0,
                min_value=0.0,
                max_value=50.0,
                format="%.1f",
                disabled=not use_perturbation,
                help="Random variation in peak amplitudes and linewidths",
            )
            freq_perturb = st.number_input(
                "Frequency variation (Hz)",
                value=10.0,
                min_value=0.0,
                max_value=100.0,
                format="%.1f",
                disabled=not use_perturbation,
                help="Random frequency variations",
            )
        with col3:
            phase_perturb = st.number_input(
                "Phase variation (degrees)",
                value=0.0,
                min_value=0.0,
                max_value=180.0,
                format="%.1f",
                disabled=not use_perturbation,
                help="Random phase variations",
            )
            freq_drift = 0.0
            if sim_mode != "Single FID":
                unit = "scans" if sim_mode == "Batch Simulation" else "transients"
                freq_drift = st.number_input(
                    f"Frequency drift along the number of {unit} (Hz)",
                    value=0.0,
                    min_value=-500.0,
                    max_value=500.0,
                    format="%.1f",
                    disabled=not use_perturbation,
                    help="Frequency drift (Hz) applied linearly across scans/transients",
                )

    perturbation = None
    if use_perturbation:
        perturbation = {
            "percentage": amp_perturb,
            "freq_shift": freq_perturb,
            "phase_shift": phase_perturb,
            "deadtime": deadtime,
            "override_constraints": override_constraints,
        }
    settings = {
        "num_fids": num_fids,
        "freq_drift": freq_drift,
        "perturbation": perturbation,
        "MHz": mhz,
        "sw": sw,
        "deadtime": deadtime,
        "fid_len": sim_fid_len,
        "snr_target": snr if snr > 0 else None,
        "indsignal": (indsignal_start, indsignal_end),
        "pts_noise": pts_noise,
        "extra_line_broadening": extra_line_broadening,
    }
    inputs = (pk_csv, sim_filename, sim_mode, average, show_preview, settings)
    signature = make_signature(*inputs)

    if st.button("Generate Simulated FID", type="primary"):
        st.session_state.pop("sim_result", None)
        if pk_csv is None:
            st.error(
                "Please upload a Prior Knowledge file first to generate simulated FID."
            )
        else:
            with st.spinner("Generating simulated FID..."):
                try:
                    result = run_simulation(*inputs)
                    st.session_state.sim_result = {**result, "signature": signature}
                except Exception as e:
                    logger.exception("FID simulation failed")
                    st.error(f"Error during FID simulation: {e}")

    result = st.session_state.get("sim_result")
    if result is not None:
        st.markdown("---")
        show_outdated_warning(result, signature)
        st.success(result["message"])
        show_downloads(result["files"])
        for title, png in result["plots"]:
            st.subheader(title)
            st.image(png, width="stretch")


def main():
    st.title(f"PyAMARES: MRS Data Analysis Web Interface\n v{pyAMARES.__version__}")
    st.info(f"""
    ### About pyAMARES

    This is a web interface for [pyAMARES](https://github.com/HawkMRS/pyAMARES), an open-source Python library for fitting magnetic resonance spectroscopy (MRS) data.

    We recommend using pyAMARES in Jupyter notebooks or Python scripts for more advanced features and flexibility.

    For more information, please visit the [pyAMARES documentation]({DOCS_URL}/).
    """)

    st.header("Mode")
    analysis_mode = st.radio(
        "Select Mode:",
        ["AMARES Fitting", "Simple FID Simulation"],
        index=0,
        help="Choose between AMARES Fitting or simulating FID data",
    )
    simulation_mode = analysis_mode == "Simple FID Simulation"

    for name, value in DEFAULT_FID_PARAMETERS.items():
        st.session_state.setdefault(name, value)
    demo_mode = st.session_state.get("demo_mode", False)

    if demo_mode:
        st.button("Exit Demo Mode", type="primary", on_click=exit_demo_mode)
        if not simulation_mode:
            with st.expander("Demo Mode Guide", expanded=True):
                st.markdown("""
                You're now using PyAMARES with sample 31P MRS data at 7T:

                1. A sample **FID (Free Induction Decay)** file and a **Prior Knowledge** file have been loaded
                2. The parameters have been set for this data:
                    - Field strength: 120.0 MHz (appropriate for 31P at 7T)
                    - Spectral width: 10,000 Hz
                    - Dead time: 300 microseconds
                3. **Next Steps:**
                    - Examine the Prior Knowledge file data (it's editable!)
                    - Click "Start AMARES Fitting" to run the analysis
                    - View and download the results below after processing
                """)
    else:
        demo_col1, demo_col2 = st.columns([3, 1])
        with demo_col1:
            if simulation_mode:
                st.write(
                    "Try the demo mode to see how FID simulation works with sample Prior Knowledge data."
                )
            else:
                st.write(
                    "New to PyAMARES? Try the demo mode to see how AMARES fitting works with sample FID and Prior Knowledge data."
                )
        with demo_col2:
            st.button("Try Demo Mode", type="primary", on_click=enter_demo_mode)

    st.header("📁 Input Files")
    st.subheader("Prior Knowledge File")
    pk_name, pk_data = input_file(
        f"Upload [Prior Knowledge file]({DOCS_URL}/notebooks/priorknowledge.html) (CSV, XLSX)",
        DEMO_PK,
        demo_mode,
        type=["csv", "xlsx"],
        key="pk_file",
    )
    st.markdown(
        "Please read the "
        f"[prior knowledge tutorial]({DOCS_URL}/notebooks/priorknowledge.html) "
        "for how to create and edit a prior knowledge file."
    )
    pk_csv = None
    if pk_data is not None:
        pk_csv = edit_prior_knowledge(pk_name, pk_data)

    st.markdown("---")
    st.header("Basic FID Parameters")
    st.markdown("*These parameters are used by both AMARES fitting and FID simulation*")
    col1, col2, col3 = st.columns(3)
    with col1:
        mhz = st.number_input(
            "Field strength (MHz)", format="%.6f", step=0.00001, key="shared_mhz"
        )
    with col2:
        sw = st.number_input("Spectral width (Hz)", format="%.1f", key="shared_sw")
    with col3:
        deadtime = st.number_input(
            "Dead time (seconds)",
            format="%.2e",
            step=1e-6,
            help="The dead time or begin time in seconds before the FID signal starts",
            key="shared_deadtime",
        )

    st.markdown("---")
    if simulation_mode:
        simulation_page(pk_csv, mhz, sw, deadtime)
    else:
        fitting_page(pk_csv, mhz, sw, deadtime, demo_mode)


if __name__ == "__main__":
    main()
