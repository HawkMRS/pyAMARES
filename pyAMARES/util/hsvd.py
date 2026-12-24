from copy import deepcopy

import matplotlib.pyplot as plt
import nmrglue as ng
import numpy as np
import pandas as pd
import scipy
from lmfit import Parameters
from loguru import logger

from ..kernel.fid import (
    Compare_to_OXSA,
    check_fir_filters,
    equation6,
    interleavefid,
    uninterleave,
)
from ..kernel.lmfit import parameters_to_dataframe
from ..libs import hlsvd
from ..libs.hlsvd import create_hlsvd_fids
from ..util.visualization import preview_HSVD


def HSVDp0(hsvdfid, timeaxis, ppm, MHz=120, ifplot=True):
    """
    Fit a Lorentzian model to an HSVD-processed NMR FID to estimate initial parameters.

    Args:
        hsvdfid (numpy.ndarray): The HSVD-processed FID.
        timeaxis (numpy.ndarray): The time axis for the FID data.
        ppm (numpy.ndarray): The chemical shift axis in ppm.
        MHz (float, optional): The field strength in MHz. Defaults to 120 MHz.
        ifplot (bool, optional): Flag to plot the original and fitted spectra. Defaults to True.

    Returns:
        numpy.ndarray: An array containing the fitted parameters [amplitude, frequency, linewidth, phase].
    """

    def lorentzian(x, ak=1.0, fk=0, dk=50, phi=0):
        """
        Lorentzian model function for fitting.

        Args:
            x (numpy.ndarray): Time axis for the FID data.
            ak (float): Amplitude of the Lorentzian peak.
            fk (float): Frequency offset from the center.
            dk (float): Damping factor (related to linewidth).
            phi (float): Phase.

        Returns:
            numpy.ndarray: Interleaved real and imaginary parts of the modeled FID.
        """
        fid = (
            ak * np.exp(1j * phi) * np.exp(-dk * x) * np.exp((1j * 2 * np.pi * fk * x))
        )
        return interleavefid(fid)

    spec = np.real(ng.proc_base.fft(hsvdfid))
    a0 = np.max(np.abs(hsvdfid))
    freq0 = ppm[np.abs(spec).argmax()] * MHz
    lw0 = 10.0
    phi0 = 0.0
    spopt = [a0, freq0, lw0, phi0]

    p0, perr0 = scipy.optimize.curve_fit(
        lorentzian, xdata=timeaxis, ydata=interleavefid(hsvdfid), p0=spopt
    )
    fittedspec = ng.proc_base.fft(uninterleave(lorentzian(timeaxis, *p0)))

    hsvdp0 = np.zeros(5)
    hsvdp0[:4] = p0
    if ifplot:
        plt.plot(ppm, spec.real, label="origin")
        plt.plot(ppm, fittedspec.real, label="fitted HSVD")
        plt.legend()
        plt.show()
    return hsvdp0


def assign_hsvd_peaks(measured_peaks_df, peak_info=None):
    """
    Assign peak names to measured peaks based on provided information and keep other columns in the measured_peaks_df.

    Args:
        measured_peaks_df (pandas.DataFrame): DataFrame with a column ['fk'] containing measured peak positions and possibly other columns.
        peak_info (pandas.DataFrame): DataFrame with columns ['name', 'value', 'min', 'max'].

    Returns:
        pandas.DataFrame: DataFrame with original columns from measured_peaks_df plus ['name', 'value', 'min', 'max'].
    """
    results = measured_peaks_df.copy()

    if peak_info is None:
        results["name"] = [str(x + 1) for x in measured_peaks_df.index]
        return results
    else:
        results["name"] = pd.Series(dtype="object")  # or 'str' for string type

        # Assigning peak names
        for index, row in measured_peaks_df.iterrows():
            peak = row["freq"]
            # Find matching peak info
            mask = (peak_info["min"] <= peak) & (peak_info["max"] >= peak)
            match = peak_info[mask]

            if not match.empty:
                results.at[index, "name"] = match["name"].values[0].replace("freq_", "")

        return results
        # return results.dropna(subset=['name'])


def hsvd_initialize_parameters(temp_to_unfold, allpara_hsvd=None, g_global=0.0):
    """
    Update parameters in allpara_hsvd based on the values in temp_to_unfold.

    Args:
        temp_to_unfold (pandas.DataFrame): DataFrame containing parameter values and names.
        allpara_hsvd (dict): Dictionary (or similar structure) to be updated.

    Returns:
        dict: Modified allpara_hsvd with updated values.
    """
    if allpara_hsvd is None:
        allpara_hsvd = Parameters()
        for i in temp_to_unfold.index:
            for j in temp_to_unfold.columns[:5]:
                uval = np.inf
                lval = -np.inf
                vary = True
                peak_name = temp_to_unfold.loc[i, "name"]
                var_name = j + "_" + peak_name
                var = temp_to_unfold.loc[i, j]
                if var_name.startswith("dk"):
                    lval = 0
                if var_name.startswith("g"):
                    lval = -1.0
                    uval = 1.0
                    vary = False
                    var = g_global  # seems a typo captured by ruff
                if var_name.startswith("phi"):
                    lval = -np.pi
                    uval = np.pi
                allpara_hsvd.add(
                    name=var_name, value=var, min=lval, max=uval, vary=vary
                )
    else:
        for i in temp_to_unfold.index:
            for j in temp_to_unfold.columns[:5]:
                peak_name = temp_to_unfold.loc[i, "name"]
                var_name = j + "_" + peak_name
                var = temp_to_unfold.loc[i, j]

                if allpara_hsvd[
                    var_name
                ].vary:  # v0.23c, HSVDinitializer only changes varying parameters
                    if var_name.startswith("ak") and var < 0:
                        logger.warning(
                            f"ak for {peak_name} {var} is negative! Making it positive and flipping the phase!"
                        )
                        allpara_hsvd[var_name].set(value=np.abs(var))
                        # Flip the phase
                        temp_to_unfold.loc[
                            temp_to_unfold["name"] == peak_name, "phi"
                        ] += np.pi
                    else:
                        allpara_hsvd[var_name].set(value=var)

    return allpara_hsvd


def uniquify_dataframe(df):
    """
    Processes a DataFrame to ensure that for each unique name, only the entry with the maximum
    absolute ``ak`` value is retained with its name. The ``name`` for other entries in the same group
    is set to NaN. Rows where ``name`` is initially NaN are left unchanged.

    Args:
        df (pandas.DataFrame): The input DataFrame with ``name`` and ``ak`` columns.

    Returns:
        pandas.DataFrame: A DataFrame where for each unique ``name``, only the entry with the maximum absolute
                          ``ak`` value retains its name, and others have their ``name`` set to NaN.
    """
    pd_version = tuple(int(x) for x in pd.__version__.split(".")[:2])

    if pd_version >= (3, 0):
        # pandas 3.0+: grouping column excluded from apply, use index-based approach
        df = df.copy()
        non_nan_mask = df["name"].notna()
        idx_to_keep = (
            df.loc[non_nan_mask]
            .groupby("name")["ak"]
            .apply(lambda x: x.abs().idxmax())
            .values
        )
        df.loc[non_nan_mask & ~df.index.isin(idx_to_keep), "name"] = np.nan
        return df
    else:
        # pandas 2.x: original approach with copy fix
        def process_group(group):
            if len(group) > 1:
                group = group.copy()
                max_ak_idx = group["ak"].abs().idxmax()
                group.loc[group.index != max_ak_idx, "name"] = np.nan
            return group

        df_non_nan = (
            df[df["name"].notna()]
            .groupby("name", group_keys=False)
            .apply(process_group)
        )
        df_nan = df[df["name"].isna()]
        return pd.concat([df_non_nan, df_nan]).sort_index()


def HSVDinitializer(
    fid_parameters,
    fitting_parameters=None,
    num_of_component=12,
    lw_threshold=160,
    verbose=False,
    preview=False,
):
    """
    Initializes HSVD parameters for a given FID signal.

    Args:
        fid_parameters (argspace.Namespace): An object containing FID, dwell time, time axis, ppm, MHz, g_global, Hz, and xlim_Hz attributes.
        fitting_parameters (lmfit.Parameters): Parameters for fitting, if any.
        num_of_component (int): Number of components to decompose the FID into.
        lw_threshold (float): Linewidth threshold in Hz for filtering out broad components. Defaults to 160 Hz.
          Changed in 0.3.40: it was compared with the damping factor (pi * linewidth) before, so the old default
          of 500 was a linewidth of 159 Hz. Divide the values used with older versions by pi.
        verbose (bool): If True, prints additional information during processing, including a warning that lists
          the components dropped by ``lw_threshold`` (new in 0.3.40).
        preview (bool): If True, displays a preview of the fitted components.

    Returns:
        pandas.DataFrame: A DataFrame containing the initialized parameters for HSVD.
    """
    result = hlsvd.hlsvd(fid_parameters.fid, num_of_component, fid_parameters.dwelltime)
    fid2 = create_hlsvd_fids(
        result,
        len(fid_parameters.fid),
        fid_parameters.dwelltime,
        sum_results=False,
        convert=False,
    )
    fid2 = fid2.T
    plist = []
    for i in range(num_of_component):
        currentfid = fid2[:, i]
        hsvdp0 = HSVDp0(
            currentfid,
            fid_parameters.timeaxis,
            fid_parameters.ppm,
            MHz=fid_parameters.MHz,
            ifplot=True if verbose else False,
        )
        p2, perr2 = scipy.optimize.curve_fit(
            equation6,
            xdata=fid_parameters.timeaxis,
            ydata=interleavefid(currentfid),
            p0=hsvdp0,
        )
        plist.append(p2)
        if verbose:
            logger.debug(f"fitted p0 {p2}")

    p_pd = pd.DataFrame(np.array(plist))
    p_pd.columns = ["ak", "freq", "dk", "phi", "g"]
    if verbose:
        logger.debug(f"Filtering peaks with linewidth broader than {lw_threshold} Hz")
    linewidth = p_pd["dk"] / np.pi
    too_broad = linewidth[~(linewidth < lw_threshold)]
    if verbose and len(too_broad) > 0:
        dropped = ", ".join(f"{i + 1} ({lw:.1f} Hz)" for i, lw in too_broad.items())
        logger.warning(
            f"HSVD components dropped by lw_threshold={lw_threshold} Hz: {dropped}"
        )
    p_pd = p_pd[linewidth < lw_threshold].copy()  # filter out too broadened peaks
    for fir_h, ppm_range in check_fir_filters(fid_parameters) or ():
        # The components are those of the filtered FID. Calculate the amplitude and phase before the filter,
        # because fitAMARES applies the filter to the model. Outside the range, there is only what the filter left.
        shift = p_pd["freq"] / fid_parameters.MHz
        inside = shift.between(min(ppm_range), max(ppm_range))
        delays = np.arange(len(fir_h)) * fid_parameters.dwelltime
        for i in p_pd.index[inside]:
            exponent = 2j * np.pi * p_pd.at[i, "freq"] - p_pd.at[i, "dk"]
            gain = np.sum(fir_h * np.exp(exponent * delays))
            p_pd.at[i, "ak"] /= np.abs(gain)
            phase = p_pd.at[i, "phi"] - np.angle(gain)
            p_pd.at[i, "phi"] = np.angle(np.exp(1j * phase))
    p_pd["g"] = (
        fid_parameters.g_global
    )  # pass g_global to the new constructed HSVD multieq6 parameters
    hsvdarr = fid2[:, p_pd.index]

    if fitting_parameters is None:
        # Initialize parameters when there is no prior knowledge
        temp_to_unfold = assign_hsvd_peaks(p_pd, None)
        temp_to_unfold = uniquify_dataframe(temp_to_unfold)
        allpara_hsvd = hsvd_initialize_parameters(
            temp_to_unfold.dropna(subset=["name"]),
            None,
            g_global=fid_parameters.g_global,
        )
    else:
        fitting_parameters = deepcopy(fitting_parameters)
        allpara = parameters_to_dataframe(fitting_parameters)
        chemshift_pd = allpara[
            allpara["name"].str.startswith("freq")
        ]  # obtain all freq (Hz) from allpara
        temp_to_unfold = assign_hsvd_peaks(p_pd, chemshift_pd)
        temp_to_unfold = uniquify_dataframe(temp_to_unfold)
        allpara_hsvd = hsvd_initialize_parameters(
            temp_to_unfold.dropna(subset=["name"]),
            fitting_parameters,
            g_global=fid_parameters.g_global,
        )

    if preview:
        fig, ax = plt.subplots(figsize=(8, 4))
        preview_HSVD(
            ax,
            hsvdarr,
            fid_parameters.Hz,
            # hsvdarr columns are positional, while temp_to_unfold keeps the HSVD
            # component labels (with gaps where broad components were dropped)
            temp_to_unfold.reset_index(drop=True),
            xlim=fid_parameters.xlim_Hz,
            title="HSVD optimized parameters",
            xlabel="Hz",
        )

    fid_parameters.resNormSq, fid_parameters.relativeNorm = Compare_to_OXSA(
        inputfid=fid_parameters.fid, resultfid=np.sum(hsvdarr, 1)
    )
    return allpara_hsvd  # will change back to this one
