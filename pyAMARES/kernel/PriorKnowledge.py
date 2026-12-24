import argparse
import ast
import operator
import re
from copy import deepcopy

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

# Disable automatic string dtype inference for pandas 3.0 and above
if hasattr(pd.options, "future") and hasattr(pd.options.future, "infer_string"):
    pd.options.future.infer_string = False

from lmfit import Parameters
from loguru import logger

from .fid import apply_fir_filters, fft_params, frequency_axis

# The only operators allowed in the cells of a prior knowledge file
_ARITHMETIC_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _safe_arithmetic(expr):
    """
    Evaluate a numeric expression from a prior knowledge file without ``eval()``.

    Prior knowledge files are shared between users, so their cells must never run as Python code (Issue #20).
    Only numbers, ``+ - * /`` and parentheses are accepted.

    Args:
        expr (str): The expression, e.g. ``-16.15-(15/120.0)``.

    Returns:
        int or float: The value of the expression.

    Raises:
        ValueError: If the expression contains anything else, such as a name or a function call.
        SyntaxError: If the expression cannot be parsed.
    """

    def evaluate(node):
        # type() instead of isinstance() because bool is a subclass of int
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC_OPERATORS:
            return _ARITHMETIC_OPERATORS[type(node.op)](
                evaluate(node.left), evaluate(node.right)
            )
        if isinstance(node, ast.UnaryOp) and type(node.op) in _ARITHMETIC_OPERATORS:
            return _ARITHMETIC_OPERATORS[type(node.op)](evaluate(node.operand))
        raise ValueError(f"Only numbers and + - * / ( ) are allowed, got {expr!r}")

    return evaluate(ast.parse(expr.strip(), mode="eval").body)


def safe_convert_to_numeric(x):
    try:
        res = pd.to_numeric(x, errors="raise")
        # Ensure float64 to prevent LossySetitemError in pandas 2.2+
        if isinstance(res, pd.Series):
            if np.issubdtype(res.dtype, np.number):
                return res.astype(float)
        elif isinstance(res, (int, float, np.number)) and not isinstance(res, bool):
            return float(res)
        return res
    except (ValueError, TypeError):
        return x


def evaluate_expression_with_units(expr, row, MHz):
    """
    Evaluate an expression containing numeric values with ``Hz`` or ``ppm`` units,
    with consideration for data in a given row and a specified MHz value for conversion.

    Args:
        expr (str): The expression to be evaluated, which may contain numeric values with ``Hz`` or ``ppm`` units.
        row (pandas.Series): A Series or similar structure containing data referenced in ``expr``.
        MHz (float, optional): Field strength in MHz. Defaults to 120.0.

    Returns:
        The result of evaluating the modified expression, or the original expression if evaluation fails.
    """
    # Find all parts of the expression that match a pattern like '15Hz' or '15ppm'
    expr = expr.replace(" ", "")  # 2024/06/23 Remove spaces in such as 15 ppm
    # matches = re.findall(r"(\d+)(Hz|ppm)", expr)  #2025-03-15: This one does not handle float numbers
    matches = re.findall(r"(\d+(?:\.\d+)?)(Hz|ppm)", expr)
    for match in matches:
        number, unit = match
        if unit == "ppm":
            # Remove 'ppm' from the expression. The chem shift is always ppm, so no change is needed
            expr = expr.replace(unit, "")
        elif unit == "Hz":
            # Replace 'Hz' and convert J-coupling to ppm. Note, the chem shift is always ppm!
            expr = expr.replace(number + unit, f"({number}/{MHz})")

    parts = re.split(r"(\W+)", expr)
    new_expr = expr
    for part in parts:
        if part in row.index:  # If part is a column name
            # Replace the column name with its actual value in the row
            part_value = str(row[part])
            new_expr = new_expr.replace(part, part_value)
    try:
        return _safe_arithmetic(new_expr)
    except Exception:
        # Return the original expression if evaluation fails
        return expr


def extractini(pk, MHz=120.0):
    """
    Process a subset of a DataFrame, evaluating expressions containing units ('Hz' or 'ppm'),
    and converting values to numeric types where possible.

    Args:
        pk (pandas.DataFrame): The input DataFrame of Prior Knowledge.
        MHz (float, optional): Field strength in MHz. Defaults to 120.0.

    Returns:
        pandas.DataFrame: A DataFrame with evaluated expressions and numeric values.
    """
    df = deepcopy(pk.iloc[1:6])
    for col in df.columns:
        for idx in df.index:
            if isinstance(df.at[idx, col], str) and any(
                c.isalpha() for c in df.at[idx, col]
            ):
                df.at[idx, col] = evaluate_expression_with_units(
                    df.at[idx, col], df.loc[idx], MHz
                )

    df = df.apply(safe_convert_to_numeric)

    return df


def extract_expr(pk, MHz=120.0):
    """
    Process expressions within a subset of a DataFrame, converting units in strings
    and modifying cell values to include parameter prefixes.

    Args:
        pk (pandas.DataFrame): The input DataFrame of Prior Knowledge.
        MHz (float, optional): Field Strength in MHz used for unit conversion. Defaults to 120.0.

    Returns:
        pandas.DataFrame: A DataFrame with processed expressions and potential parameter prefixes in cell values.
    """
    df = deepcopy(pk.iloc[1:6])

    def process_expression(expr, MHz):
        """
        Convert units in expression strings and remove unit identifiers.

        Returns:
        - The processed expression string or None for non-string inputs.
        """
        if isinstance(expr, str):
            expr = expr.replace(" ", "")  # 2024/06/23 Remove spaces in such as 15 ppm
            # 2024/06/23. This function is used to process in Parameters(), where ppm should be convert to Hz.
            # Note this is different from the evaluate_expression_with_units, where chemical shift is ppm and Hz should be converted
            # Only numbers with a unit are replaced: the sign of the offset is kept, and so are the digits
            # of a peak name, e.g. BATP2-15Hz
            return re.sub(
                r"(\d*\.?\d+)(Hz|ppm)",
                lambda m: (
                    str(float(m.group(1)) * MHz) if m.group(2) == "ppm" else m.group(1)
                ),
                expr,
            )
        else:
            return None  # Return None for non-string cells

    def process_df_corrected(df, paramter_prefix=["ak", "freq", "dk", "phi", "g"]):
        """
        Modify cell values in the DataFrame to include parameter prefixes.

        Parameters:
        - df: The DataFrame to be processed.
        - parameter_prefix (list of str): List of parameter prefixes to prepend to cell values.

        Returns:
        - The DataFrame with modified cell values.
        """
        for col in df.columns:
            for i, idx in enumerate(df.index):
                if isinstance(df.at[idx, col], str):
                    prefix, expr = paramter_prefix[i], df.at[idx, col]
                    if re.match(r"[^\W\d]", expr):  # A letter or _
                        df.at[idx, col] = f"{prefix}_{expr}"
                        continue
                    # The peak is not at the beginning, e.g. 0.3*Cr
                    peaks = [str(peak) for peak in df.columns]
                    new_expr = re.sub(
                        r"(?<![\w.])[^\W\d]\w*",
                        lambda m: f"{prefix}_{m[0]}" if m[0] in peaks else m[0],
                        expr,
                    )
                    if new_expr == expr:
                        raise ValueError(
                            f"Cannot read {pk.iloc[i + 1][col]!r}, the {idx} of {col} in the prior knowledge. "
                            "Write a link with the name of another peak, e.g. Cr*0.3 or Cr+0.158ppm, "
                            "and a value as a number without a unit."
                        )
                    df.at[idx, col] = new_expr
                elif df.at[idx, col] is None:
                    continue
        return df

    for col in df.columns:
        df[col] = df[col].apply(lambda x: process_expression(x, MHz))

    return process_df_corrected(df)


def unitconverter(df_ini, MHz=120.0):
    """
    Convert units of parameters in a DataFrame based on their physical context.

    This function adjusts 'chemicalshift' values by multiplying with the MHz value,
    'linewidth' values by multiplying with pi, and 'phase' values from degrees to radians.

    Args:
        df_ini (pandas.DataFrame): The input DataFrame containing initial conditions or parameters.
        MHz (float, optional): The field strength in MHz, used for converting 'chemicalshift' values. Defaults to 120.0.

    Returns:
        pandas.DataFrame: A DataFrame with converted unit values in specified rows.
    """
    df = deepcopy(df_ini)
    # By this point the values should only be numeric. Convert every column to
    # float64 so the in-place updates below keep their dtype (no LossySetitemError
    # on pandas 3) and initial values are not rounded to float32, which can steer
    # ill-conditioned fits to a different minimum.
    df = df.apply(pd.to_numeric, errors="raise").astype(float)
    if "chemicalshift" in df.index:
        df.loc["chemicalshift", df.notna().loc["chemicalshift"]] *= MHz

    if "linewidth" in df.index:
        df.loc["linewidth", df.notna().loc["linewidth"]] *= np.pi

    if "phase" in df.index:
        df.loc["phase", df.notna().loc["phase"]] = np.deg2rad(
            df.loc["phase"][df.notna().loc["phase"]]
        )

    # Alternative proposed in PR #19 (Issue #17), kept for reference but not used:
    # it casts only columns that are already numeric to float64, so object columns
    # skip validation (e.g. a non-numeric amplitude passes through silently) and
    # stay object dtype.
    #
    # for col in df.columns:
    #     if np.issubdtype(df[col].dtype, np.number):
    #         df[col] = df[col].astype(float)
    # if "chemicalshift" in df.index:
    #     mask = df.notna().loc["chemicalshift"]
    #     if mask.any():
    #         df.loc["chemicalshift", mask] = df.loc["chemicalshift", mask].astype(
    #             float
    #         ) * float(MHz)
    # if "linewidth" in df.index:
    #     mask = df.notna().loc["linewidth"]
    #     if mask.any():
    #         df.loc["linewidth", mask] = df.loc["linewidth", mask].astype(
    #             float
    #         ) * float(np.pi)
    # if "phase" in df.index:
    #     mask = df.notna().loc["phase"]
    #     if mask.any():
    #         df.loc["phase", mask] = np.deg2rad(df.loc["phase"][mask].astype(float))

    return df


def _parse_bound_cell(cell):
    """
    Parse one bounds cell: ``(lower, upper)``, ``(lower,`` or ``, upper)``.

    Args:
        cell (str): The cell text, starting with ``(`` and/or ending with ``)``.

    Returns:
        tuple: The lower and upper bounds. A missing side is NaN.

    Raises:
        ValueError: If the cell is not in one of these forms, or a bound is not numeric.
    """
    try:
        if cell.startswith("(") and cell.endswith(")"):
            lower, upper = cell[1:-1].split(",")
            return _safe_arithmetic(lower), _safe_arithmetic(upper)
        if cell.startswith("("):
            return _safe_arithmetic(cell[1:].strip().rstrip(",")), np.nan
        return np.nan, _safe_arithmetic(cell[:-1].strip().lstrip(","))
    except Exception as e:
        raise ValueError(
            f"Invalid bounds {cell!r} in the prior knowledge file. Use numbers as in '(lower, upper)', "
            "and leave out a side that has no limit, as in '(0,' or ',100)'."
        ) from e


def parse_bounds(df):
    """
    Parse bounds from a DataFrame and separate them into two DataFrames for lower and upper bounds.

    This function assumes that bounds are represented as strings in the format '(lower, upper)',
    '(lower,' for lower bounds only, or ',upper)' for upper bounds only. It supports bounds specified
    either as tuples or as individual values.

    Args:
        df (pandas.DataFrame): The input DataFrame containing bounds as string representations.

    Returns:
        df_lb (pandas.DataFrame): A DataFrame containing the parsed lower bounds.
        df_ub (pandas.DataFrame): A DataFrame containing the parsed upper bounds.

    Raises:
        ValueError: If a bound is not numeric.
    """
    df_bounds = deepcopy(df.iloc[7:])
    df_lb = pd.DataFrame(index=df_bounds.index, columns=df_bounds.columns)
    df_ub = pd.DataFrame(index=df_bounds.index, columns=df_bounds.columns)

    for col in df_bounds.columns:
        for idx in df_bounds.index:
            cell = df_bounds.at[idx, col]
            if isinstance(cell, str) and (cell.startswith("(") or cell.endswith(")")):
                lb, ub = _parse_bound_cell(cell)
                df_lb.at[idx, col] = lb
                df_ub.at[idx, col] = ub
            else:
                # If the cell is NaN or None, keep it as is
                df_lb.at[idx, col] = cell
                df_ub.at[idx, col] = cell

    return df_lb, df_ub


def assert_peak_format(input_str):
    """
    Ensures that numbers are used only as multiplet suffixes in the peak names.
    Args:
        input_str (str): The peak name to be validated.
    Raises:
        ValueError: If the peak name ends with a floating-point number.
        ValueError: If the peak name contains numbers at the beginning or in the middle.
    """
    msg = "Error! The peak name can only use numbers as a suffix for multiplet peaks separated by J-coupling."
    if re.search(r"\.\d+$", input_str):
        logger.error(msg)
        raise ValueError(
            f"The peak name {input_str} cannot end with a floating-point number!"
        )
    if re.search(r"\d+[\D]", input_str) or re.search(r"^\d+", input_str):
        logger.error(msg)
        raise ValueError(
            f"The peak name {input_str} cannot contain numbers at the beginning or in the middle!"
        )


def find_header_row(filename, comment_char="#"):
    """Determine the index of the first non-commented line."""
    with open(filename, "r") as file:
        logger.debug("Checking comment lines in the prior knowledge file")
        for i, line in enumerate(file):
            if "#" in line:
                logger.debug(f"Comment: in line {i}: {line}")
    with open(filename, "r") as file:
        for i, line in enumerate(file):
            processedline = line.replace('"', "").replace("'", "").strip()
            if not processedline.startswith(comment_char):
                return i
    return None  # Return None if all lines are comments or file is empty


def generateparameter(
    fname,
    MHz=120.0,
    g_global=0.0,
    scale_amplitude=1.0,
    paramter_prefix=["ak", "freq", "dk", "phi", "g"],
    preview=False,
    delta_phase_rad=0,
):
    """
    Generate a lmfit Parameters object for modeling, based on data read from an Excel or CSV file.

    This function reads initial values, expressions, and bounds for each parameter from an Excel file,
    applies necessary unit conversions, and initializes a Parameters object with this information.

    Args:
        fname (str): Path to the Excel or CSV file containing prior knowledge
        MHz (float, optional): Field strength in MHz, used for unit conversions. Defaults to 120.0.
        g_global (float, optional): Global value for the ``g`` parameter. Defaults to 0.0. If set to False,
          the g values specified in the prior knowledge will be used.
        parameter_prefix (list of str, optional): List of parameter prefixes (e.g., ak, freq, dk, phi, g). Defaults to ['ak', 'freq', 'dk', 'phi', 'g'].
        delta_phase_rad (float, optional): Additional phase shift (in radians), added to the starting phases in the prior knowledge. Defaults to 0.0. See ``delta_phase`` of ``initialize_FID``.

    Returns:
        lmfit.Parameters: Parameters object with initialized parameters for modeling.
    """
    if fname.endswith("xlsx") or fname.endswith("xls"):
        pk = pd.read_excel(
            fname, index_col=0, sheet_name=0, comment="#"
        )  # , skiprows=find_header_row(fname), comment='#')
    elif fname.endswith(".csv"):
        pk = pd.read_csv(
            fname, index_col=0, skiprows=find_header_row(fname), comment="#"
        )
    else:
        raise NotImplementedError("file format must be Excel (xlsx) or CSV!")

    def backward_compatible_map(df, func):
        # Check if the newer 'map' method exists (pandas >= 2.1.0)
        if hasattr(df, "map"):
            return df.map(func)
        # Fallback to the older 'applymap' (pandas < 2.1.0)
        elif hasattr(df, "applymap"):
            return df.applymap(func)  # type: ignore
        else:
            raise AttributeError(
                "Pandas DataFrame has neither 'map' nor 'applymap' method."
            )

    pk = backward_compatible_map(pk, safe_convert_to_numeric)
    peaklist = pk.columns.to_list()  # generate a peak list directly from the
    [assert_peak_format(x) for x in peaklist]
    dfini = extractini(pk, MHz=MHz)  # Parse initial values
    dfini2 = unitconverter(
        dfini, MHz=MHz
    )  # Convert ppm to Hz, convert FWHM to dk, convert degree to radians.
    df_lb, df_ub = parse_bounds(pk)  # Parse bounds
    df_expr = extract_expr(pk, MHz=MHz)  # Parse expression
    df_lb2 = unitconverter(df_lb, MHz=MHz)
    df_ub2 = unitconverter(df_ub, MHz=MHz)
    # Make sure the bounds are numeric
    df_lb2 = backward_compatible_map(df_lb2, safe_convert_to_numeric)
    df_ub2 = backward_compatible_map(df_ub2, safe_convert_to_numeric)
    if g_global is False:
        logger.debug(
            f"Parameter g will be fit with the initial value set in the file {fname}"
        )
    allpara = Parameters()
    for peak in dfini2.columns:
        for i, para in enumerate(paramter_prefix):
            vary = True
            val = dfini2[peak].iloc[i]
            lval = df_lb2[peak].iloc[i]
            uval = df_ub2[peak].iloc[i]
            expr = df_expr[peak].iloc[i]

            # --- FIX: Ensure expr is None if it evaluates to NaN ---
            if pd.isna(expr):
                expr = None

            # Handle NaN values for bounds
            if np.isnan(lval):
                lval = -np.inf
            if np.isnan(uval):
                uval = np.inf
            name = para + "_" + peak
            if (para == "ak") and scale_amplitude != 1.0:
                logger.debug(f"scale {name} from {val} to {val * scale_amplitude}")
                val = val * scale_amplitude
                lval = lval * scale_amplitude
                uval = uval * scale_amplitude
            if para == "freq":
                pass
            if (
                para == "dk" and (lval != uval)
            ):  # Important bug fix. Prior to 0.3.20, the lval of dk was always ignored and set to 0.
                if lval < 0:
                    logger.warning(
                        f"Linewidth {name} cannot be a negative value! Set the lower bound to 0!"
                    )
                    lval = 0
            if para == "g":
                if g_global is False:
                    vary = True
                else:
                    val = g_global
                    vary = False
            if para == "phi":
                val = val + delta_phase_rad
            # Add parameter to lmfit Parameters object
            try:
                if lval == uval:
                    # When lval == uval, set the val to lval and fix it
                    allpara.add(
                        name=name,
                        value=lval,
                        vary=False,
                    )
                else:
                    allpara.add(
                        name=name, value=val, min=lval, max=uval, vary=vary, expr=expr
                    )

            except NameError:
                e2 = (
                    "This error may be caused by the expr {} being constrained "
                    "to a peak that is not defined yet. Define it in a column "
                    "to the left of the {} column."
                ).format(expr, peak)
                raise UnboundLocalError(e2)

    if preview:
        return allpara, peaklist, pk

    else:
        # compatible with old API
        return allpara, peaklist


def preprocess_fid(fid, opts):
    """
    Repeat the steps of ``initialize_FID`` that change the FID for another raw FID of the same dataset.

    New in 0.3.40. It is used by ``run_parallel_fitting_with_progress`` with ``preprocess=True``.

    Args:
        fid (numpy.ndarray): The raw FID, with as many points as the one passed to ``initialize_FID``.
        opts (argparse.Namespace): The object returned by ``initialize_FID``.

    Returns:
        numpy.ndarray: The FID after truncation, axis flip, carrier shift and normalization. With
        ``normalize_fid``, it is divided by the same number as ``opts.fid``, not by its own maximum,
        so that the amplitudes of different FIDs can be compared. If ``opts`` is from ``filter_fid_by_ppm``,
        the same filter is applied, too (new in 0.3.41).

    Raises:
        ValueError: If the raw FID does not have as many points as the one passed to ``initialize_FID``.
    """
    steps = opts.preprocessing
    raw_length = len(opts.timeaxis) + steps["truncate_initial_points"]
    if len(fid) != raw_length:
        raise ValueError(
            f"The raw FID has {len(fid)} points, but the one passed to initialize_FID had {raw_length}."
        )
    fid = np.asarray(fid)[steps["truncate_initial_points"] :]
    if steps["flip_axis"]:
        fid = np.conj(fid)
    if steps["carrier"] != 0:
        fid = fid * np.exp(1j * 2 * np.pi * steps["carrier"] * opts.MHz * opts.timeaxis)
    return apply_fir_filters(fid / opts.norm_factor, getattr(opts, "fir_filters", None))


def initialize_FID(
    fid,
    priorknowledgefile=None,
    MHz=120,
    sw=10000,
    deadtime=200e-6,
    normalize_fid=False,
    flip_axis=False,
    preview=False,
    xlim=None,
    truncate_initial_points=0,
    g_global=0.0,
    scale_amplitude=1.0,
    carrier=0.0,
    lb=2.0,
    ppm_offset=0,
    noise_var="OXSA",
    delta_phase=0.0,
):
    """
    Initialize fitting parameters from prior knowledge (`priorknowledgefile`) or HSVD initialized result if there is
    not a prior knowledge file.

    Args:
        fid (numpy.ndarray): The input FID data.
        priorknowledgefile (str, optional): Path to an Excel file containing prior knowledge parameters.
        MHz (float): The field strength in MHz.
        sw (float): The spectral width in Hz.
        deadtime (float): The dead time or begin time in seconds before the FID signal starts.
        normalize_fid (bool): If True, divide the FID by its largest magnitude. Its phase does not change.
        scale_amplitude (float, optional): Scaling factor applied to the amplitude parameters loaded from priorknowledgefile.
          Useful when prior knowledge amplitudes significantly differ from the FID amplitude. Defaults to 1.0 (no scaling).
        flip_axis (bool): If True, flip the FID axis by taking the complex conjugate. Useful in some GE scanners where the MNS axis needs to be flipped.
        preview (bool): If True, display a preview plot of the original and initialized FID spectra.
        xlim (tuple): The x-axis limits for the preview plot in ppm.
        truncate_initial_points (int): Truncate initial points from FID to remove fast decaying components (e.g. macromolecule).
                                       This usually makes baseline more flat.
        g_global (float, optional): Global value for the ``g`` parameter. Defaults to 0.0. If set to False,
        the g values specified in the prior knowledge will be used.
        lb (float, optional): Line broadening parameter in Hz, used for spectrum visualization. Defaults to 2.0.
        carrier (float, optional): The carrier frequency in ppm, i.e. the ppm value at the center of the acquired
          spectrum, often water (4.7 ppm) for 1H or another reference metabolite such as Phosphocreatine (0 ppm) for 31P.
          The FID is shifted by ``carrier * MHz`` Hz so that its frequencies match the absolute ppm values in the prior
          knowledge, which is not changed. With ``fid=None``, it has no effect on ``initialParams``. To fit an FID made by
          ``simulate_fid``, pass the same ``carrier`` to both functions.
        ppm_offset (float, optional): Adjust the ppm in priorknowledgefile. Default 0 ppm
        noise_var (str or float): Method or value used to estimate the noise variance in the data. Options include:

            - ``OXSA``: Uses the default noise variance estimation method employed by OXSA. See ``pyAMARES.util.crlb.evaluateCRB`` for details.
            - ``jMRUI``: Employs the default noise variance estimation method used by jMRUI.
            - A float value: Directly specifies the noise variance calculated externally, as the time-domain
              variance of one (real or imaginary) channel of the FID. It is also used for the ``SNR`` column
              of the results instead of the FID-tail noise estimate.

        delta_phase (float, optional): Additional phase shift (in degrees), added to the starting phases in the prior
          knowledge. Defaults to 0.0. **Some GE 7T scanners may need it**, because the phase of their FIDs is arbitrary and
          can change from scan to scan. A fit that starts far from the true phase can fail: if it is off by about 180
          degrees, ``leastsq`` can fit almost all amplitudes as 0. Use ``preview=True`` to compare the phases of the FID and the
          prior knowledge. Set ``delta_phase`` for each scan, and correct the phases of such scans before averaging them.

          The FID itself and the limits in the prior knowledge do not change. The new phases must therefore be inside
          their limits, e.g. ``(-180, 180)``, or they are set to the nearest limit. Fixed phases are not shifted.

    Returns:
        argparse.Namespace: An object containing FID fitting parameters.
    """
    if fid is None:
        logger.warning("Fid is None! Creating unity array instead.")
        fid = np.ones(1024, dtype=complex)

    sw = float(
        sw
    )  # Sometimes values from Matlab are uint16 and cause bugs. Make sure they are float.
    MHz = float(MHz)
    deadtime = float(deadtime)
    dwelltime = 1.0 / sw
    if truncate_initial_points > 0:
        logger.debug(
            f"Truncating {truncate_initial_points} points from the beginning of the FID signal"
        )
        deadtime_old = deadtime * 1.0
        deadtime = deadtime + truncate_initial_points * dwelltime
        fid = fid[truncate_initial_points:]
        logger.debug(
            f"The deadtime is changing from {deadtime_old} seconds to {deadtime} seconds"
        )
    fidpt = len(fid)
    # TD = fidpt * 2
    # at = TD / (2 * sw)

    Hz = frequency_axis(fidpt, sw)
    ppm = Hz / np.abs(MHz)

    opts = argparse.Namespace()
    opts.deadtime = deadtime
    # np.arange(fidpt) * dwelltime always has fidpt points; np.arange(0, dwelltime * fidpt, dwelltime)
    # can return fidpt + 1 points due to floating-point rounding
    opts.timeaxis = np.arange(fidpt) * dwelltime + deadtime
    # opts.timeaxis = np.linspace(deadtime, at, fidpt)
    opts.carrier = carrier  # 4.7 for water, 0 for PCr
    if flip_axis:
        # This must be done before the shifting FID for carrier.
        fid = np.conj(fid)
    if carrier != 0:
        logger.debug(f"Shift FID so that center frequency is at {carrier} ppm!")
        fid = fid * np.exp(1j * 2 * np.pi * carrier * MHz * opts.timeaxis)
        # ppm = ppm + carrier
        # Hz = Hz + carrier / np.abs(MHz)
    # xlim is always ppm
    if xlim is None:
        opts.xlim = np.array((sw / 2, -sw / 2)) / np.abs(MHz)  # xlim should be Hz
    else:
        opts.xlim = np.array(xlim)
    opts.xlim_Hz = opts.xlim * MHz

    # Kept for preprocess_fid, which repeats these steps for other FIDs of the same dataset
    opts.preprocessing = {
        "truncate_initial_points": truncate_initial_points,
        "flip_axis": flip_axis,
        "carrier": carrier,
        "normalize_fid": normalize_fid,
    }

    opts.norm_factor = np.max(np.abs(fid)) if normalize_fid else 1.0
    if normalize_fid:
        opts.fid = fid / opts.norm_factor
    else:
        opts.fid = fid.copy()
    opts.spec = np.fft.fftshift(np.fft.fft(opts.fid))

    opts.MHz = MHz
    opts.ppm = ppm
    opts.Hz = Hz
    opts.dwelltime = dwelltime
    opts.deadpts = int(deadtime // dwelltime)
    opts.g_global = g_global  # for HSVD initialization
    opts.scale_amplitude = scale_amplitude
    opts.ppm_offset = ppm_offset
    opts.noise_var = noise_var

    plotParameters = argparse.Namespace()
    plotParameters.deadtime = deadtime
    plotParameters.lb = lb  # linebroadening, Hz
    plotParameters.sw = sw  # spectrum widt, Hz
    plotParameters.xlim = xlim  # xlim, in ppm, such as (10, -20)
    plotParameters.ifphase = (
        False  # 0 and 1st order phasing. Do not phase unless otherwise turned on
    )
    # Absorptive lineshape for the fitted components in the bottom panel of plotAMARES
    plotParameters.ifphase_components = False

    opts.plotParameters = plotParameters  # Make obj plotParameters part of opts

    if priorknowledgefile is not None:
        if preview:
            opts.initialParams, opts.peaklist, opts.PK_table = generateparameter(
                priorknowledgefile,
                MHz=MHz,
                g_global=g_global,
                preview=True,
                scale_amplitude=scale_amplitude,
                delta_phase_rad=np.deg2rad(delta_phase),
            )  # Load prior knowledge
        else:
            opts.initialParams, opts.peaklist = generateparameter(
                priorknowledgefile,
                MHz=MHz,
                g_global=g_global,
                preview=False,
                scale_amplitude=scale_amplitude,
                delta_phase_rad=np.deg2rad(delta_phase),
            )  # Load prior knowledge
        opts.fidini = fft_params(
            timeaxis=opts.timeaxis, params=opts.initialParams, fid=True
        )
        if ppm_offset != 0:
            logger.debug(f"Shifting the ppm by ppm_offset={ppm_offset:.2f} ppm")
            for p in opts.initialParams:
                if p.startswith("freq"):
                    hz_offset = opts.ppm_offset * opts.MHz
                    if (
                        opts.initialParams[p].min is not None
                    ):  # Check if there's a lower bound set
                        opts.initialParams[p].min += hz_offset
                    if (
                        opts.initialParams[p].max is not None
                    ):  # Check if there's an upper bound set
                        opts.initialParams[p].max += hz_offset
                    logger.debug(
                        f"before opts.initialParams[{p}].value={opts.initialParams[p].value}"
                    )
                    logger.debug(
                        f"new value should be opts.initialParams[{p}].value + opts.ppm_offset * opts.MHz="
                        f"{opts.initialParams[p].value + opts.ppm_offset * opts.MHz}"
                    )
                    opts.initialParams[p].value = (
                        opts.initialParams[p].value + hz_offset
                    )
                    logger.debug(
                        f"after opts.initialParams[{p}].value={opts.initialParams[p].value}"
                    )

        opts.allpara = opts.initialParams  # obsolete API, will be removed

    if preview:
        plt.title("Preview of Input FID and Initial Parameters")
        plt.plot(opts.ppm, opts.spec.real, "r-", label="Original Spec")
        if priorknowledgefile is not None:
            plt.plot(
                opts.ppm + opts.ppm_offset,
                np.real(np.fft.fftshift(np.fft.fft(opts.fidini))),
                "b--",
                label="Initial Parameters",
            )
        plt.xlim(opts.xlim)
        plt.legend()
        plt.xlabel("ppm")
        plt.show()
        if priorknowledgefile is not None:
            logger.debug(f"Printing the Prior Knowledge File {priorknowledgefile}")
            try:
                from IPython.display import display

                display(opts.PK_table)  # display table
            except ImportError:
                logger.debug(opts.PK_table)

    return opts
