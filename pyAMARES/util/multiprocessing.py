from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from datetime import datetime

import numpy as np
import pandas as pd
from loguru import logger

from ..kernel.lmfit import fitAMARES
from ..kernel.PriorKnowledge import preprocess_fid
from ..libs import logger as log_settings

# With larger FID values, the tolerance of fit_kws="legacy" is too loose
LEGACY_MAX = 1e3


def fit_dataset(
    fid_current,
    FIDobj_shared,
    initial_params,
    method="leastsq",
    initialize_with_lm=False,
    objective_func=None,
    fit_kws="legacy",
):
    """
    Fits a dataset to a shared FID Parameter object using the AMARES algorithm
    with specified initial parameters and fitting method.

    This function deep copies a shared FID object so that it won't conflict in
    the multiprocessing. Then it updates its FID with the current dataset, and
    applies the AMARES fitting algorithm using the provided initial parameters.
    The fitting results are returned in the pandas dataframe ``FIDobj.result_multiplet``

    Args:
        fid_current (array-like): The current FID dataset to be fitted.
        FIDobj_shared (FID object): A shared FID object template to be used for fitting. This object should contain common settings and parameters applicable to all datasets.
        initial_params (lmfit.Parameters): Initial fitting parameters for the AMARES algorithm.
        method (str, optional): The fitting method to be used. Defaults to "leastsq" (Levenberg-Marquardt).
        initialize_with_lm (bool, optional, default False, new in 0.3.10): If True, a Levenberg-Marquardt initializer (``least_sq``) is executed internally. See ``pyAMARES.lmfit.fitAMARES`` for details.
        objective_func (callable, optional): Custom objective function for ``pyAMARES.lmfit.fitAMARES``. If None,
          the default objective function will be used. Defaults to None.
        fit_kws (dict, str or None, optional, default ``"legacy"``, new in 0.3.40): When to stop the fit. ``"legacy"`` uses the
          same rules as before 0.3.40. See ``run_parallel_fitting_with_progress`` for details.

    Returns:
        pandas.DataFrame or None: A DataFrame containing the fitting results for the current dataset. Returns None if an error occurs during fitting.

    Raises:
        Exception: If an error occurs during the fitting process, it is caught and a message is printed to the console, and None is returned.
    """
    try:
        FIDobj_current = deepcopy(FIDobj_shared)
        FIDobj_current.fid = fid_current
        if objective_func is None:
            out = fitAMARES(
                fid_parameters=FIDobj_current,
                fitting_parameters=initial_params,
                method=method,  # Use method passed as a parameter to the function
                initialize_with_lm=initialize_with_lm,  # New in 0.3.10
                ifplot=False,
                inplace=True,
                fit_kws=fit_kws,
            )
        else:
            out = fitAMARES(
                fid_parameters=FIDobj_current,
                fitting_parameters=initial_params,
                method=method,  # Use method passed as a parameter to the function
                initialize_with_lm=initialize_with_lm,  # New in 0.3.10
                ifplot=False,
                inplace=True,
                fit_kws=fit_kws,
                objective_func=objective_func,
            )

        result_table = FIDobj_current.result_multiplets
        result_table.attrs["aborted"] = bool(out.aborted)
        del FIDobj_current
        del out
        return result_table
    except Exception as e:
        logger.critical(f"Error in fit_dataset: {e}")
        return None


def run_parallel_fitting_with_progress(
    fid_arrs,
    FIDobj_shared,
    initial_params,
    method="leastsq",
    initialize_with_lm=False,
    num_workers=8,
    logfilename="logs/parallelfitting.log",
    loglevel=31,
    objective_func=None,
    notebook=True,
    preprocess=False,
    fit_kws="legacy",
):
    """
    Runs parallel AMARES fitting of multiple FID datasets using a shared FID object template and initial parameters.

    This function deep copies a shared FID object and performs parallel fitting on an array of FID datasets.
    It utilizes a process pool to handle the fitting tasks concurrently, logging progress and results to a
    specified file ``logfilename``. The execution time is printed upon completion.

    The worker processes only print warnings and errors, unless you choose another level with
    ``pyAMARES.libs.logger.set_log_level``, e.g. ``set_log_level("INFO")`` (**new in 0.3.40**).

    Args:
        fid_arrs (numpy.ndarray): An array of FID datasets to be fitted, where
          each row corresponds to a different dataset.
        FIDobj_shared (FID object): A shared FID object template to be used
          for all fitting tasks. This object should contain common settings and
          parameters applicable to all datasets.
        initial_params (lmfit.Parameters): Initial fitting parameters for the AMARES algorithm.
        method (str, optional): The fitting method to be used. Defaults to 'leastsq' (Levenberg-Marquardt).
        initialize_with_lm (bool, optional, default False, new in 0.3.10):
          If True, a Levenberg-Marquardt initializer (``least_sq``) is executed internally. See ``pyAMARES.lmfit.fitAMARES`` for details.
        num_workers (int, optional): The number of worker processes to use in parallel processing. Defaults to 8.
        logfilename (str, optional): The name of the file where the progress log is saved. Defaults to 'logs/parallelfitting.log'.
        loglevel (int, optional): The logging level for the logger. Defaults to 31 - just above warning.
        objective_func (callable, optional): Custom objective function for ``pyAMARES.lmfit.fitAMARES``. If None,
          the default objective function will be used. Defaults to None.
        notebook (bool, optional): If True, uses tqdm.notebook for progress display in Jupyter notebooks.
          If False, uses standard tqdm. Defaults to True.
        preprocess (bool, optional, default False): **New in 0.3.40.** ``initialize_FID`` applies ``truncate_initial_points``,
          ``flip_axis``, ``carrier`` and ``normalize_fid`` only to the FID of ``FIDobj_shared``, not to ``fid_arrs``.
          If True, the same steps are applied to each FID in ``fid_arrs`` before fitting, so ``fid_arrs`` must be raw FIDs.
          With ``normalize_fid``, all FIDs are divided by the same number as the FID of ``FIDobj_shared``, so that
          their amplitudes can be compared.
          If False, ``fid_arrs`` are fitted as they are, as in earlier versions. A warning is shown if ``FIDobj_shared``
          was initialized with any of these steps, because the results are wrong if ``fid_arrs`` are raw FIDs. Ignore
          it if you have already applied the steps to ``fid_arrs`` yourself.
          If ``FIDobj_shared`` is from ``filter_fid_by_ppm``, True also applies its filter to each FID, and False ignores
          the filter, with a warning (**new in 0.3.41**).
        fit_kws (dict, str or None, optional, default ``"legacy"``): **New in 0.3.40.** When to stop each fit. The default is
          not the same as in ``pyAMARES.lmfit.fitAMARES``, which describes the rules in detail.

            - ``"legacy"`` (default): The same rules as before 0.3.40, so existing scripts give nearly the same results in
              about the same time. Fits of noisy FIDs often stop after 1000 function evaluations, before they converge.
              A warning shows how many.
            - None: The new defaults of ``fitAMARES``. The fits converge better, but a batch of noisy FIDs, e.g. from MRSI
              or dynamic MRS, can take about 3 times as long.
            - dict: Your own options, e.g. ``{"max_nfev": 5000, "xtol": 1e-8, "ftol": 1e-8}``.

            With ``"legacy"``, the tolerance depends on the units of the FIDs. A warning is shown if their values are so
            large, or so small with ``least_squares``, that the fits can stop too early. Normalize the FIDs in this case.

    Returns:
        list: A list of fitting result objects (e.g., pandas DataFrames) for each FID dataset.

    Raises:
        ValueError: If the FIDs in ``fid_arrs`` do not have as many points as the FID of ``FIDobj_shared`` (**new in 0.3.40**).
    """
    if notebook:
        from tqdm.notebook import tqdm
    else:
        from tqdm import tqdm

    FIDobj_shared = deepcopy(FIDobj_shared)
    used = {k: v for k, v in getattr(FIDobj_shared, "preprocessing", {}).items() if v}
    if preprocess:
        fid_arrs = np.array([preprocess_fid(fid, FIDobj_shared) for fid in fid_arrs])
    elif used:
        logger.warning(
            f"FIDobj_shared was initialized with {used}, but preprocess=False, so fid_arrs are fitted "
            "as they are. If they are raw FIDs, the results will be wrong: use preprocess=True."
        )
    if not preprocess and getattr(FIDobj_shared, "fir_filters", None):
        # The FIDs may be unfiltered, or have other filters, so the one of the shared object cannot be used
        FIDobj_shared.fir_filters = None
        logger.warning(
            "FIDobj_shared is from filter_fid_by_ppm, but preprocess=False, so fid_arrs are fitted as they are, without "
            "a filter in the model. If they are filtered, the amplitudes and phases will be wrong: use the FIDs "
            "before the filter and preprocess=True."
        )
    if fid_arrs.shape[1] != len(FIDobj_shared.timeaxis):
        raise ValueError(
            f"The FIDs in fid_arrs have {fid_arrs.shape[1]} points, but FIDobj_shared has "
            f"{len(FIDobj_shared.timeaxis)}."
        )
    largest = np.max(np.abs(fid_arrs))
    if isinstance(fit_kws, str) and (
        largest > LEGACY_MAX or (method == "least_squares" and largest < 1e-4)
    ):
        logger.warning(
            f"The largest value of the FIDs is {largest:.1e}. With fit_kws='legacy', the default, the fits can stop too "
            "early because of these units. Normalize the FIDs or use fit_kws=None."
        )
    for name in ("styled_df", "simple_df"):  # Not needed by the workers
        if hasattr(FIDobj_shared, name):
            delattr(FIDobj_shared, name)
    timebefore = datetime.now()
    results = []

    loggerID = logger.add(logfilename, level=loglevel, rotation="10 min")
    try:
        logger.level("BATCH_INFO", no=loglevel)
    except ValueError:
        # This means the logger level "BATCH_INFO" was already added
        pass

    data = [
        {
            "name": name,
            "value": float(par.value),
            "min": par.min,
            "max": par.max,
            "vary": par.vary,
            "expr": par.expr,
            "brute_step": par.brute_step,
            "stderr": par.stderr,
        }
        for name, par in initial_params.items()
    ]

    df = pd.DataFrame(data)
    df.set_index("name", inplace=True)
    df.sort_values(by="name", inplace=True)
    logger.log(
        "BATCH_INFO", f"Initial Paramerters used for batch fitting:\n{df.to_string()}"
    )

    logger.log(
        "BATCH_INFO",
        f"Starting fitting of {len(fid_arrs)} datasets with parallel processing. Number of workers: {num_workers}",
    )
    with ProcessPoolExecutor(
        max_workers=num_workers,
        initializer=log_settings.set_worker_log_level,
        initargs=(log_settings._user_level,),
    ) as executor:
        futures = [
            executor.submit(
                fit_dataset,
                fid_current=fid_arrs[i, :],
                FIDobj_shared=FIDobj_shared,
                initial_params=initial_params,
                method=method,
                initialize_with_lm=initialize_with_lm,
                objective_func=objective_func,
                fit_kws=fit_kws,
            )
            for i in range(fid_arrs.shape[0])
        ]

        for future in tqdm(futures, total=len(futures), desc="Processing Datasets"):
            results.append(future.result())

    aborted = sum(table is not None and table.attrs["aborted"] for table in results)
    if aborted:
        legacy = isinstance(fit_kws, str)
        logger.warning(
            f"{aborted} of {len(results)} fits stopped at the largest number of function evaluations, before they converged. "
            f"To let them continue, use {'fit_kws=None or ' if legacy else ''}a larger max_nfev in fit_kws. This takes longer."
        )

    logger.log(
        "BATCH_INFO",
        "Fitting completed. If no errors were logged, all fits were successful.",
    )

    timeafter = datetime.now()
    logger.log(
        "BATCH_INFO",
        f"Fitting {len(fid_arrs)} spectra with {num_workers} processors took {(timeafter - timebefore).total_seconds()} seconds",
    )

    logger.remove(loggerID)
    return results
