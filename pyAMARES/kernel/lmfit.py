import inspect
import re
from datetime import datetime
from functools import partial

import numpy as np
import pandas as pd
from lmfit import Minimizer, Parameters
from loguru import logger

from .fid import (
    Compare_to_OXSA,
    apply_fir_filters,
    check_fir_filters,
    fft_params,
    model_fid,
)
from .objective_func import default_objective, objective_range


def check_removed_expr(df):
    """
    Checks if the expression ('expr') for all parameters in a ftting parameter
    Dataframe is restricted to a parameter that has already been filtered out.

    This function iterates through each 'expr' in the provided DataFrame, checking
    if it is based on a parameter that is not present in the 'peaklist'.
    If an 'expr' is based on a removed parameter, it's set to None, and a warning is issued.

    Args:
        df (pandas.DataFrame): The fitting parameters

    Returns:
        pandas.DataFrame: A copy of the input DataFrame with updated 'expr' column
        where expressions based on removed parameters are set to None.

    Raises:
        UserWarning: If an 'expr' is found to be dependent on a removed parameter.
    """
    logger.debug(
        "Check if the expr for all parameters is restricted to a parameter that has already been filtered out."
    )
    result_df = df.copy()
    peaklist = set([x.split("_", 1)[1] for x in result_df["name"]])
    freed = {}  # removed anchor peak -> parameters that were tied to it

    def correct_expr(row):
        if row["expr"] is None:
            return row["expr"], row["vary"]
        parts = re.split(r"(\W+)", row["expr"])
        anchor = parts[0].split("_", 1)[1]
        if anchor not in peaklist:
            freed.setdefault(anchor, []).append(
                f"{row['name']} (bounds {row['min']}, {row['max']})"
            )
            logger.debug(
                f"The expr of {row['name']} is changed from {row['expr']} to None"
            )
            return None, True  # Set expr to None and vary to True
        return row["expr"], row["vary"]  # Return original values if condition not met

    result_series = result_df.apply(correct_expr, axis=1, result_type="expand")
    result_df["expr"], result_df["vary"] = result_series[0], result_series[1]
    for anchor, names in freed.items():
        logger.warning(
            f"{anchor} is already removed! {len(names)} parameters restrained to it are set to vary "
            f"freely with their own bounds, which breaks the prior knowledge constraint: "
            f"{', '.join(names)}"
        )

    return result_df


def filter_param_by_ppm(allpara, fit_ppm, MHz, delta=100):
    """
    Keep only the peaks whose frequency (``freq_<peak>``) lies inside ``fit_ppm`` (widened by ``delta``),
    together with all their parameters (``ak_``, ``freq_``, ``dk_``, ``phi_``, ``g_``).

    Args:
        allpara (lmfit.Parameters): Fitting parameters, e.g. ``FIDobj.initialParams`` or an
          ``HSVDinitializer`` result.
        fit_ppm (tuple): ppm range to keep, in absolute ppm, e.g. ``(0.2, 4.3)``. Order does not matter.
        MHz (float): Field strength in MHz, used to convert ``fit_ppm`` to Hz.
        delta (float, optional): Extra margin in Hz added on both sides of ``fit_ppm``. Defaults to 100 Hz,
          which is 0.78 ppm at 127.7 MHz; pass ``delta=0`` to filter strictly by ``fit_ppm``.

    Returns:
        lmfit.Parameters: The filtered parameters.

    Note:
        Peaks are filtered individually by the value of their own ``freq_`` parameter. If a multiplet anchor
        is removed but some of its tied lines are kept, the ``expr`` of those lines is removed and they
        become free parameters with their own (often unbounded) bounds; a warning lists them.
    """
    fit_Hz = np.array(fit_ppm) * MHz
    logger.debug(f"fit_Hz={fit_Hz}")
    tofilter_pd = parameters_to_dataframe(allpara)
    chemshift_pd = tofilter_pd[tofilter_pd["name"].str.startswith("freq")]

    filtered_df = chemshift_pd[
        (chemshift_pd["value"] > np.min(fit_Hz) - delta)
        & (chemshift_pd["value"] < np.max(fit_Hz) + delta)
    ]

    # Exact peak names; matching by suffix would keep e.g. peak '27' when '7' is kept, or 'PCr' for 'Cr'
    peaks = {x.split("_", 1)[1] for x in filtered_df["name"]}
    return_filtered_df = tofilter_pd[
        tofilter_pd["name"].apply(lambda x: x.split("_", 1)[1] in peaks)
    ]
    # Remove the expr if it is mathmatically restrained to another parameter that has already been removed.
    return_filtered_df = check_removed_expr(return_filtered_df)
    return dataframe_to_parameters(return_filtered_df)


def parameters_to_dataframe(params):
    """
    Convert an lmfit.Parameters object into a Pandas DataFrame.

    Args:
        params (lmfit.Parameters): The lmfit.Parameters object to convert.

    Returns:
        pandas.DataFrame: A DataFrame with each parameter as a row and its attributes as columns.
    """
    data = {"name": [], "value": [], "min": [], "max": [], "vary": [], "expr": []}
    for name, param in params.items():
        data["name"].append(name)
        data["value"].append(param.value)
        data["min"].append(param.min)
        data["max"].append(param.max)
        (data["vary"].append(param.vary),)
        data["expr"].append(param.expr)
    df = pd.DataFrame(data)
    return df


def dataframe_to_parameters(df):
    """
    Convert a Pandas DataFrame into an lmfit.Parameters object.

    Args:
        df (pandas.DataFrame): The DataFrame to convert, where each row represents a parameter and columns correspond to parameter attributes.

    Returns:
        lmfit.Parameters: An object constructed from the DataFrame.
    """
    params = Parameters()
    for index, row in df.iterrows():
        if "expr" in row:
            if pd.isna(row["expr"]):
                params.add(
                    row["name"],
                    value=row["value"],
                    min=row["min"],
                    max=row["max"],
                    vary=row["vary"],
                )
            else:
                params.add(
                    row["name"],
                    value=row["value"],
                    min=row["min"],
                    max=row["max"],
                    vary=row["vary"],
                    expr=row["expr"],
                )
        else:
            params.add(
                row["name"],
                value=row["value"],
                min=row["min"],
                max=row["max"],
                vary=row["vary"],
            )
    return params


def parameters_to_dataframe_result(params):
    """
    Convert the fitting result as a lmfit.Parameters object into a Pandas DataFrame.

    Args:
        params (lmfit.Parameters): The lmfit.Parameters object to convert.

    Returns:
        pandas.DataFrame: A DataFrame with each parameter as a row and its attributes as columns.
    """
    data = {
        "name": [],
        "value": [],
        "min": [],
        "max": [],
        "std": [],
        "vary": [],
        "expr": [],
    }
    for name, param in params.items():
        data["name"].append(name)
        data["value"].append(param.value)
        data["min"].append(param.min)
        data["max"].append(param.max)
        data["std"].append(param.stderr)
        (data["vary"].append(param.vary),)
        data["expr"].append(param.expr)
        df = pd.DataFrame(data)
    return df


def result_pd_to_params(result_table, MHz=120.0):
    """
    Converts fitted results from a DataFrame format into a Parameters object for simulation.

    Args:
        result_table (pd.DataFrame): The fitting results table, which can be like ``result_sum`` or ``result_multiplet``.
        MHz (float): Field strength in MHz.

    Returns:
        Parameters: A lmfit Parameters() object, ready for use in simulations but not for fitting, because there is no constraint.

    Notes:
        This function serves as a utility for ``simulate_fid``.
    """
    df_name = ["amplitude", "chem shift(ppm)", "LW(Hz)", "phase(deg)", "g"]
    param_name = ["ak", "freq", "dk", "phi", "g"]
    name_dic = dict(zip(df_name, param_name))
    params = Parameters()

    for row in result_table.iterrows():
        for name in df_name:
            value = row[1][name]
            new_name = name_dic[name] + "_" + row[0]
            if new_name.startswith("dk"):
                value = value * np.pi
            if new_name.startswith("phi"):
                value = np.deg2rad(value)
            if new_name.startswith("freq"):
                value = value * MHz
            params.add(name=new_name, value=value)

    return params


def params_to_result_pd(params, MHz=300.0):
    """
    Converts a Parameters object back into a DataFrame format. The inverse function of ``result_pd_to_params``.

    Args:
        params (Parameters): The lmfit Parameters() object.
        MHz (float): Field strength in MHz.

    Returns:
        pd.DataFrame: The fitting results table.
    """
    df_name = ["amplitude", "chem shift(ppm)", "LW(Hz)", "phase(deg)", "g"]
    param_name = ["ak", "freq", "dk", "phi", "g"]
    name_dic = dict(zip(param_name, df_name))

    data = {name: [] for name in df_name}
    index = []

    for param in params.values():
        base_name, index_suffix = param.name.rsplit("_", 1)
        if index_suffix not in index:
            index.append(index_suffix)

        if base_name.startswith("dk"):
            value = param.value / np.pi
        elif base_name.startswith("phi"):
            value = np.rad2deg(param.value)
        elif base_name.startswith("freq"):
            value = param.value / MHz
        else:
            value = param.value

        if base_name in name_dic:
            data[name_dic[base_name]].append(value)

    result_table = pd.DataFrame(data, index=index)
    return result_table


def save_parameter_to_csv(params, filename="params.csv"):
    """
    Saves the fitting parameters into a CSV file for easy editing

    Args:
        params (lmfit.Parameters): The lmfit.Parameters object containing the fitting parameters to be saved.
        filename (str, optional): The name of the CSV file where the parameters will be saved. Defaults to 'params.csv'.

    Note:
        This function converts the ``params`` object to a DataFrame before saving it as a CSV file.
    """
    df = parameters_to_dataframe(params)
    logger.debug(f"Saving parameter file to {filename}")
    df.to_csv(filename)


def load_parameter_from_csv(filename="params.csv"):
    """
    Loads fitting parameters from a CSV file into an lmfit.Parameters object for fitAMARES.

    Args:
        filename (str, optional): The name of the CSV file from which to load the parameters. Defaults to 'params.csv'.

    Returns:
        lmfit.Parameters: An object containing the fitting parameters loaded from the CSV file.

    Note:
        The function reads the CSV file into a DataFrame, processes it to convert
        NaN to pd.Nonetype so that lmfit can handle, and then converts it to an
        lmfit.Parameters object.
    """

    df = pd.read_csv(filename)
    df = df.dropna(how="all")  # Drop rows where all elements are NaN
    df = df.where(pd.notnull(df), None)  # Conver NaN to pd None
    params = dataframe_to_parameters(df)
    return params


def set_vary_parameters(params, vary_parameter_list=[]):
    """
    Fix all parameters except for those specified in vary_parameter_list and set them to be varied.

    Args:
        params (lmfit.Parameters object): Initial parameters for AMARES fitting
        vary_parameter_list (list of str): A list of the names of parameters to be varied

    Returns:
        lmfit.Parameters object: The modified Parameters object with the specified
    parameters set to vary and all others fixed.
    """
    from copy import deepcopy

    params = deepcopy(params)
    for row in params:
        if row in vary_parameter_list:
            params[row].vary = True
        else:
            params[row].vary = False
    return params


def _start_above_zero(params, fid):
    """
    Move free amplitudes that start practically at their lower bound, usually 0, slightly above it.

    ``leastsq`` cannot move an amplitude that starts at e.g. 1e-12, because the small step for the numerical derivative
    is lost in rounding. A peak that was fitted as 0 would then stay at 0 in all later fits that start from this
    result, e.g. in a batch.

    Args:
        params (lmfit.Parameters): The initial parameters. They are not modified.
        fid (numpy.ndarray): The FID to be fitted. Its largest magnitude is only used if all amplitudes are 0.

    Returns:
        lmfit.Parameters: A copy, in which these amplitudes are at least 1e-3 of the largest one above their bound.
    """
    params = params.copy()
    amplitudes = [par for name, par in params.items() if name.startswith("ak_")]
    largest = max((abs(par.value) for par in amplitudes), default=0)
    margin = 1e-3 * (largest or np.max(np.abs(fid)))
    for par in amplitudes:
        if par.vary and par.value < par.min + margin < par.max:
            par.value = par.min + margin
    params.update_constraints()
    return params


def _is_objective_range(objective_func):
    """True for ``objective_range``, also inside ``functools.partial``, as it can be used in a batch"""
    return getattr(objective_func, "func", objective_func) is objective_range


def _fitted_points(fid_parameters, fit_range, objective_func):
    """
    First point, and last point + 1, of the part of the spectrum that is fitted, or None for the whole FID

    It is limited by ``fit_range``, by the range of ``filter_fid_by_ppm``, and by the points in
    ``functools.partial(objective_range, fit_range=(first, last + 1))``.
    """
    from ..util import get_ppm_limit

    ranges = [ppm_range for _, ppm_range in fid_parameters.fir_filters or ()]
    if fit_range is not None:
        ranges.append(fit_range)
    limits = [get_ppm_limit(fid_parameters.ppm, ppm_range) for ppm_range in ranges]
    limits = [(first, last + 1) for first, last in limits]
    if isinstance(objective_func, partial) and _is_objective_range(objective_func):
        points = objective_func.keywords.get("fit_range")
        if points is not None:
            limits.append(slice(*points).indices(len(fid_parameters.fid))[:2])
    if not limits:
        return None
    first, end = max(limit[0] for limit in limits), min(limit[1] for limit in limits)
    if first >= end:
        raise ValueError(
            f"There is nothing to fit: the ranges {ranges} (ppm) do not overlap."
        )
    return int(first), int(end)


def fitAMARES_kernel(
    fid_parameters,
    fitting_parameters,
    objective_func,
    method="least_squares",
    fit_range=None,
    fit_kws=None,
):
    """
    Core fitting routine for the AMARES algorithm using a specified objective function and fitting parameters.

    Args:
        fid_parameters (argspace namespace): Contains FID data and associated parameters like time axis and ppm scale.
        fitting_parameters (lmfit.Parameters): Parameters for the fitting process. Free amplitudes that start
          at 0, or practically at 0, start slightly above it, so that ``leastsq`` can change them (new in 0.3.40).
        objective_func (function): The objective function to be minimized, should take at least the fitting parameters and additional data as arguments.
        method (str, optional): Minimization method used by lmfit.Minimizer. Defaults to 'least_squares'.
        fit_range (tuple or None, optional): The fitting range in ppm, e.g. ``(4.3, 0.2)``, converted to spectral
          indices with ``get_ppm_limit``. Uses full range if None. Requires an ``objective_func`` that accepts
          ``fit_range``; ``default_objective`` is replaced by ``objective_range`` automatically.
          The points at both ends of the range are used (the last one was left out before 0.3.41).
        fit_kws (dict or str, optional): Options to pass to the lmfit.Minimizer, or ``"legacy"`` for the stopping rules
          used before 0.3.40. See ``fitAMARES`` for details.

    Returns:
        lmfit.MinimizerResult: Object containing the fitting results. If the fit stops at ``max_nfev``, these are
        the best parameters found until then, and a warning is shown unless ``fit_kws="legacy"`` (new in 0.3.40).
    """
    timebefore = datetime.now()
    fitting_parameters = _start_above_zero(fitting_parameters, fid_parameters.fid)
    fid_parameters.fir_filters = check_fir_filters(fid_parameters)
    points = _fitted_points(fid_parameters, fit_range, objective_func)
    fid_parameters.fitted_points = points  # For the CRLBs
    fcn_kws = {"x": fid_parameters.timeaxis, "fid": fid_parameters.fid}
    if points is not None and objective_func is default_objective:
        if fit_range is not None:
            logger.info(
                "fit_range is set; using objective_range instead of default_objective"
            )
        objective_func = objective_range
    sig_params = inspect.signature(objective_func).parameters.values()
    any_keyword = any(p.kind is p.VAR_KEYWORD for p in sig_params)
    accepted = {p.name for p in sig_params}
    func_name = getattr(objective_func, "__name__", repr(objective_func))
    if fit_range is not None and not (any_keyword or "fit_range" in accepted):
        raise TypeError(
            f"fit_range is set but objective_func {func_name!r} has no "
            "'fit_range' argument. Use pyAMARES.objective_range or an objective "
            "function that accepts fit_range."
        )
    if fit_range is not None or _is_objective_range(objective_func):
        fcn_kws["fit_range"] = points
    if fid_parameters.fir_filters:
        if not (any_keyword or "fir_filters" in accepted):
            raise TypeError(
                f"The FID was filtered with filter_fid_by_ppm but objective_func {func_name!r} has no "
                "'fir_filters' argument, so it would not apply the filter to the model. Use pyAMARES.objective_range "
                "or an objective function that accepts fir_filters. Set fir_filters of the FID object to None to fit "
                "without this correction, as before 0.3.41. The amplitudes and phases are then those after the filter."
            )
        fcn_kws["fir_filters"] = fid_parameters.fir_filters
    if points is not None:
        logger.debug(
            f"Fitting range {fid_parameters.ppm[points[0]]} ppm to {fid_parameters.ppm[points[1] - 1]} ppm!"
        )
    min_obj = Minimizer(objective_func, fitting_parameters, fcn_kws=fcn_kws)

    legacy = isinstance(fit_kws, str)
    if legacy:
        if fit_kws != "legacy":
            raise ValueError(
                f"fit_kws must be a dict, None or 'legacy', not {fit_kws!r}"
            )
        tol = np.sqrt(np.abs(np.max(fid_parameters.fid))) * 1e-6
        fit_kws = {"max_nfev": 1000, "xtol": tol, "ftol": tol}
    fit_kws = dict(fit_kws or {})
    if method == "least_squares" and not legacy:
        # The default gtol=1e-8 of scipy is an absolute gradient, so it stops the fit too early if the FID
        # is small (max|fid| below about 1e-4). xtol and ftol do not depend on the units.
        fit_kws.setdefault("gtol", None)
    best = {"chisqr": np.inf}

    def keep_best(params, nfev, residual, *args, **kws):
        chisqr = np.sum(np.abs(residual) ** 2)
        if chisqr < best["chisqr"]:
            best.update(chisqr=chisqr, values=params.valuesdict())

    min_obj.iter_cb = keep_best
    out_obj = min_obj.minimize(method=method, **fit_kws)
    if out_obj.aborted and "values" in best:
        # At max_nfev, lmfit returns the last trial step instead of the best parameters. For leastsq, lmfit 1.3.4 reads
        # it from memory that is already freed, and the first amplitude can become 0.
        logger.log(
            "DEBUG" if legacy else "WARNING",  # Not shown before 0.3.40
            f"The fit stopped after {out_obj.nfev} function evaluations, before it converged. Increase max_nfev in fit_kws.",
        )
        for name, par in out_obj.params.items():
            if par.vary:
                par.value = best["values"][name]
        out_obj.params.update_constraints()
        out_obj.residual = objective_func(out_obj.params, **min_obj.userkws)
        out_obj.chisqr = best["chisqr"]
        out_obj.redchi = best["chisqr"] / max(1, out_obj.nfree)
    timeafter = datetime.now()
    logger.debug(
        f"Fitting with method={method} took {(timeafter - timebefore).total_seconds()} seconds"
    )
    return out_obj


def fitAMARES(
    fid_parameters,
    fitting_parameters,
    objective_func=default_objective,
    method="least_squares",
    ifplot=True,
    fit_range=None,
    inplace=False,
    plotParameters=None,
    initialize_with_lm=False,
    fit_kws=None,
):
    """
    Fit the AMARES algorithm to the given FID parameters and fitting parameters.

    This function applies the AMARES fitting algorithm to the provided FID and fitting parameters,
    optionally plotting the results and modifying the parameters in place.

    If the FID was filtered with ``filter_fid_by_ppm``, the same filter is applied to the model, and only the ppm range
    of the filter is fitted (**new in 0.3.41**). The amplitudes and phases are those of the peaks before the filter.

    Args:
        fid_parameters (argspace namespace): The FID parameters to be used in the fitting process.
        fitting_parameters (lmfit.Parameters): The initial parameters for lmfitting
        objective_func (function): The objective function to be minimized during the fitting.
        method (str, optional): The method to be used for fitting. Defaults to 'least_squares'.
        initialize_with_lm (bool, optional, default False, new in 0.3.10): If True, a Levenberg-Marquardt initializer (``least_sq``) is executed internally.
        fit_range (tuple or None, optional): The ppm range, e.g. ``(4.3, 0.2)``, in which the residual is minimized
          in the frequency domain. Order does not matter. Defaults to None (whole FID, time domain).
          With the default ``objective_func``, ``objective_range`` is used automatically; a custom
          ``objective_func`` must accept a ``fit_range`` keyword argument. The CRLBs and their noise variance are
          calculated from this range only (**changed in 0.3.41**). They were calculated from the whole FID before, and
          were far too large if there was other signal outside the range. The ``SNR`` still uses the end of the FID.
        inplace (bool, optional): If True, the original fid_parameters will be modified.
                                    Otherwise, a copy will be modified and returned.
        plotParameters (argparse.Namespace or None, optional): A namespace containing parameters for plotting and data processing. The namespace includes:

            - deadtime (float): The dead time before the FID acquisition starts.
            - lb (float): Line broadening factor in Hz.
            - sw (float): Spectral width in Hz.
            - xlim (tuple of float): Limits for the x-axis in ppm, for example, (10, -20).
            - ifphase (bool): turn on 0th and 1st order phasing.
            - ifphase_components (bool, optional): show each fitted component in the bottom panel in absorptive lineshape (fitted phase and deadtime phase removed). Defaults to False.

            If None, default parameters defined in fid_parameters.plotParameters are used.
        fit_kws (dict or str, optional): When to stop the fit. The default changed in 0.3.40.

            - None (default): **New in 0.3.40.** The tolerances ``xtol`` and ``ftol`` are 1e-8, and ``max_nfev``, the largest
              number of function evaluations, is 200 * (number of free parameters + 1), but at least 1000. The absolute
              tolerance ``gtol`` of ``least_squares`` is not used. The result does not depend on the units of the FID.
            - ``"legacy"``: **New in 0.3.40.** The default rules before 0.3.40, to reproduce earlier results: ``xtol`` and
              ``ftol`` are 1e-6 * sqrt(largest value of the FID), as in OXSA, and ``max_nfev`` is 1000. A fit can stop too
              early if it is noisy, or if the values of the FID are very large or very small.
            - dict: Your own options for the lmfit.Minimizer, as in earlier versions, e.g.
              ``{"max_nfev": 5000, "xtol": 1e-8, "ftol": 1e-8}``. They replace all of the defaults above, so set all three.
              ``least_squares`` only uses ``gtol`` if you set it, which is new in 0.3.40.

            ``"legacy"`` only changes when the fit stops. The bug fixes of 0.3.40, e.g. of the CRLBs, are always used.

    Returns:
        If ``inplace=True``, the function returns the lmfit.MinimizerResult object while the input ``fid_parameters`` is modified in place.
        Otherwise, the function returns the modified ``fid_parameters`` instead of modifying ``fid_parameters`` inplace.

    """
    from ..util.report import report_amares

    if inplace:
        logger.debug("The fid_parameters will be modified inplace!")
    else:
        from copy import deepcopy

        logger.debug(
            f"A copy of the input fid_parameters will be returned because inplace={inplace}"
        )
        fid_parameters = deepcopy(fid_parameters)
        fitting_parameters = deepcopy(fitting_parameters)
    # Generate toleration if fit_kws is None
    if fit_kws is None:
        # xtol and ftol are relative, so they must not depend on the units of the FID.
        # The evaluations for the numerical derivatives count too, about one per free parameter and iteration.
        nvar = sum(p.vary for p in fitting_parameters.values())
        fit_kws = {"max_nfev": max(1000, 200 * (nvar + 1)), "xtol": 1e-8, "ftol": 1e-8}
    if not initialize_with_lm:
        # The old API, without an initializer
        out_obj = fitAMARES_kernel(
            fid_parameters,
            fitting_parameters,
            objective_func,
            method,
            fit_range,
            fit_kws=fit_kws,
        )  # fitting kernel
    else:
        logger.debug(
            f"Run internal leastsq initializer to optimize fitting parameters for the next {method} fitting"
        )
        params_LM = fitAMARES_kernel(
            fid_parameters,
            fitting_parameters,
            objective_func,
            "leastsq",
            fit_range,
            fit_kws=fit_kws,
        )  # initializer
        out_obj = fitAMARES_kernel(
            fid_parameters,
            params_LM.params,
            objective_func,
            method,
            fit_range,
            fit_kws=fit_kws,
        )  # fitting kernel

    # report_fit(out_obj)
    report_amares(out_obj.params, fid_parameters, verbose=False)  # CRLB estimation
    resultfid = model_fid(out_obj.params, fid_parameters)
    print_lmfit_fitting_results(
        out_obj
    )  # New in 0.3.14. Print out key fitting such as iterations and chi-square.
    fid_parameters.resNormSq, fid_parameters.relativeNorm = Compare_to_OXSA(
        inputfid=fid_parameters.fid, resultfid=resultfid
    )
    amares_to_plot_pd = fid_parameters.result_multiplets[
        ["chem shift(ppm)"]
    ].copy()  # Make a copy here
    amares_to_plot_pd.loc[:, "id"] = range(len(amares_to_plot_pd))
    amares_to_plot_pd.loc[:, "name"] = amares_to_plot_pd.index
    amares_to_plot_pd = amares_to_plot_pd.copy()  # avoid SettingWithCopyWarning
    amares_to_plot_pd.set_index("id", inplace=True)
    amares_to_plot_pd.columns = ["freq", "name"]

    fid_parameters.amares_to_plot_pd = amares_to_plot_pd
    fid_parameters.fitted_fid = resultfid

    if ifplot:
        if plotParameters is None:
            plotParameters = fid_parameters.plotParameters
        plotAMARES(fid_parameters, out_obj.params, plotParameters)
    if inplace:
        return out_obj
    else:
        fid_parameters.out_obj = out_obj
        fid_parameters.fittedParams = out_obj.params
        return fid_parameters


def plotAMARES(fid_parameters, fitted_params=None, plotParameters=None, filename=None):
    """
    Plots the results of AMARES fitting.

    This function visualizes the fitted results obtained from the AMARES algorithm by plotting the original FID data,
    the fitted FID data, and the corresponding frequency components identified during the fitting process.

    Args:
        fid_parameters (argspace namespace): The FID parameters, including time axis and original FID data, used during the fitting process.
        fitted_params (lmfit.Parameters, optional): The fitting results obtained from the lmfit fitting
        plotParameters (argparse.Namespace, optional): A namespace containing parameters for plotting and data processing. The namespace includes:

            - deadtime (float): The dead time before the FID acquisition starts.
            - lb (float): Line broadening factor in Hz.
            - sw (float): Spectral width in Hz.
            - xlim (tuple of float): Limits for the x-axis in ppm, for example, (10, -20).
            - ifphase (bool): turn on 0th and 1st order phasing.
            - ifphase_components (bool, optional): show each fitted component in the bottom panel in absorptive lineshape (fitted phase and deadtime phase removed). Defaults to False.

          filename (str or None, optional): If provided, the figure will be saved to this file. Defaults to None.
    """
    from ..util.visualization import combined_plot

    if fitted_params is None:
        logger.debug(
            "fitting_parameters is None, just use the fid_parameters.out_obj.params"
            " for plotAMARES"
        )
        fitted_params = fid_parameters.out_obj.params
    if plotParameters is None:
        plotParameters = fid_parameters.plotParameters
    if getattr(plotParameters, "ifphase_components", False):
        # Absorptive components: drop the fitted phases and start the time axis
        # at 0 so the deadtime does not add a 1st order phase.
        from copy import deepcopy

        params_abs = deepcopy(fitted_params)
        for name in params_abs:
            if name.startswith("phi"):
                params_abs[name].expr = None
                params_abs[name].value = 0.0
        timeaxis = fid_parameters.timeaxis - fid_parameters.timeaxis[0]
        amares_arr = fft_params(timeaxis, params_abs, fid=True, return_mat=True).T
    else:
        amares_arr = fft_params(
            fid_parameters.timeaxis, fitted_params, fid=True, return_mat=True
        ).T
        amares_arr = apply_fir_filters(
            amares_arr, getattr(fid_parameters, "fir_filters", None)
        )
    combined_plot(
        amares_arr,
        ppm=fid_parameters.ppm,
        p_pd=fid_parameters.amares_to_plot_pd,
        fid=fid_parameters.fid,
        fid_fit=model_fid(fitted_params, fid_parameters),
        xlim=plotParameters.xlim,
        title="AMARES Fitting Result",
        xlabel="ppm",
        plotParameters=plotParameters,
        filename=filename,
    )


def print_lmfit_fitting_results(result):
    """
    Print important fitting results from an lmfit MinimizerResult object.

    Args:
        result (lmfit.MinimizerResult): The result object from lmfit fitting.

    """
    msg = ["\n    Lmfit Fitting Results:"]
    msg.append("----------------")
    msg.append(f"Number of function evaluations (nfev): {result.nfev}")
    msg.append(f"Reduced chi-squared (redchi): {result.redchi}")
    msg.append(f"Fit success status: {'Success' if result.success else 'Failure'}")
    msg.append(f"Fit message: {result.message}")

    msg_string = "\n    ".join(msg)

    logger.debug(msg_string)
