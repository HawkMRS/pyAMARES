import ast
from functools import reduce

import matplotlib.pyplot as plt
import nmrglue as ng
import numpy as np
import scipy
import sympy
from loguru import logger
from sympy.parsing import sympy_parser

from ..kernel import Jac6, interleavefid, uninterleave
from ..kernel.fid import apply_fir_filters, model_fid
from .report import report_crlb


def calculateCRB(
    D,
    variance,
    P=None,
    verbose=False,
    condthreshold=1e11,
    cond=False,
    return_cov=False,
):
    """
    Calculates the Cramer-Rao Bound (CRB) for parameter estimation error.

    This function computes the CRB based on the provided Jacobian matrix (D),
    the noise variance, and optionally prior knowledge represented by matrix P.

    Args:
        D (numpy.ndarray): Jacobian matrix.
        variance (float): The variance of the noise in the measurements.
        P (numpy.ndarray, optional): Prior knowledge matrix. Assumes identity if None. Defaults to None.
        verbose (bool, optional): If True, prints detailed information about the computation. Defaults to False.
        condthreshold (float, optional): Condition number threshold to identify ill-conditioned matrices. Defaults to 1e11.
        cond (bool, optional): If True, also returns a boolean indicating if the Fisher information matrix is ill-conditioned.
        return_cov (bool, optional): If True, the covariance matrix is returned, too, e.g. for the CRLB of a sum of
          amplitudes. New in 0.3.41. Defaults to False.

    Returns:
        numpy.ndarray or boolean: The square root of the diagonal elements of the CRB covariance matrix, indicating the lower bound on the standard deviation of the parameter estimates.
          They are NaN for parameters that have no effect on the FID, e.g. the phase of a peak whose amplitude is 0.
          If ``cond`` is True, a boolean indicating if the Fisher information matrix is ill-conditioned.
          If ``return_cov`` is True, a tuple of the CRLBs and the covariance matrix.

    References:
        1. S Cavassila et al NMR Biomed. 2001 Jun;14(4):278-83.
        2. Purvis et al, OXSA: An open-source magnetic resonance spectroscopy analysis toolbox in MATLAB. PLoS ONE 12(9): e0185356.
    """
    if P is not None and P.shape[1] == 0:  # All parameters are fixed
        crlb = np.zeros(P.shape[0])
        return False if cond else (crlb, np.diag(crlb)) if return_cov else crlb
    D = uninterleave(D)
    Dmat = np.dot(D.conj().T, D)
    if verbose:
        logger.debug(f"D.shape={D.shape} Dmat.shape={Dmat.shape}")

    # Compute the Fisher information matrix
    if P is None:  # No prior knowledge
        Fisher = np.real(Dmat) / variance
        P = np.identity(Dmat.shape[0])
    else:
        Fisher = np.real(P.T @ Dmat @ P) / variance
    if verbose:
        logger.debug(f"Fisher.shape={Fisher.shape} P.shape={P.shape}")
    # The FID has no information about free parameters without any effect on it, e.g. the phase of a peak
    # whose amplitude is 0. Leave them out, because pinv would give them a CRLB of 0, i.e. a perfect precision.
    no_effect = np.diag(Fisher) == 0
    unknown = (P[:, no_effect] != 0).any(axis=1)
    if no_effect.all():
        crlb = np.where(unknown, np.nan, 0.0)
        return False if cond else (crlb, np.diag(crlb)) if return_cov else crlb
    Fisher = Fisher[np.ix_(~no_effect, ~no_effect)]
    P = P[:, ~no_effect]
    # Scale the free parameters to a unit diagonal. The Fisher matrix mixes units (amplitude, Hz, rad), so its
    # condition number, and what pinv and lstsq cut off, would otherwise depend on the units of the FID.
    scale = np.sqrt(np.diag(Fisher))
    Fisher = Fisher / np.outer(scale, scale)
    P = P / scale
    condition_number = np.linalg.cond(Fisher)
    if condition_number > condthreshold:
        logger.warning(
            f"The matrix may be ill-conditioned. Condition number is high: "
            f"{condition_number:3.3e}"
        )
        CRBcov = P @ scipy.linalg.pinv(Fisher) @ P.T
    else:
        # Solve the least squares problem if well-conditioned
        x, residuals, rank, s = np.linalg.lstsq(Fisher, P.T, rcond=None)
        CRBcov = P @ x

    covariance = CRBcov.copy()  # With the negative covariances between the parameters
    covariance[unknown, :] = covariance[:, unknown] = np.nan
    # Ensure non-negative covariance values
    if np.min(CRBcov) < 0:
        if verbose:
            # np.min(CRBcov))
            logger.warning(
                f"np.min(CRBcov)={np.min(CRBcov)}, make the negative values to 0!"
            )
        CRBcov[CRBcov < 0] = 0.0

    if cond:
        return bool(condition_number > condthreshold)
    if verbose:
        msg = ["\n    Debug Information:"]
        msg.append("----------------")
        msg.append(f"CRBcov.shape: {CRBcov.shape}")
        msg.append(f"Max CRBcov: {np.max(np.diag(CRBcov))}")
        msg.append(f"Max Fisher: {np.max(Fisher):.2e}")
        msg.append(f"Max mDTD: {np.max(Dmat):.2e}")
        msg_string = "\n    ".join(msg)
        logger.debug(msg_string)
    crlb = np.where(unknown, np.nan, np.sqrt(np.diag(CRBcov)))
    return (crlb, covariance) if return_cov else crlb


def evaluateCRB(outparams, opts, P=None, Jacfunc=Jac6, verbose=False):
    """
    Evaluates the Cramer-Rao Bound (CRB) for lmfit fitting results,
    fitting parameters, and an optional prior knowledge matrix.

    This function uses a specified Jacobian function to compute the Jacobian
    matrix, calculates the residuals between model predictions and actual data,
    computes the variance of these residuals, and then calculates the CRB
    based on this information.

    If only a part of the spectrum was fitted, with ``fit_range`` or after ``filter_fid_by_ppm``, only this part is used
    (**changed in 0.3.41**). With ``noise_var="OXSA"``, the noise variance is then the sum of squares of the residual in
    this part, divided by the number of (real and imaginary) data points minus the number of free parameters.

    Args:
        outparams: Output parameters from the lmfit fitting results.
        opts (argspace.Namespace): An object containing options and data for the CRB calculation, including:
            timeaxis (numpy.ndarray): The time axis for the data.
            fid (numpy.ndarray): The FID signal.
        P (numpy.ndarray, optional): Prior knowledge matrix. Assumes identity if None. Defaults to None.
        Jacfunc (function, optional): The function used to compute the Jacobian matrix. Defaults to ``Jac6``.
        verbose (bool, optional): If True, displays additional information about the process, including a plot of the residuals.

    Returns:
        numpy.ndarray: The Cramer-Rao Bound (CRB) values calculated for the given parameters.
        Note: ``opts`` will be modified in place.
    """
    opts.D = Jacfunc(outparams, opts.timeaxis)
    fir_filters = getattr(opts, "fir_filters", None) or []
    if fir_filters:
        opts.D = interleavefid(apply_fir_filters(uninterleave(opts.D), fir_filters))
    opts.residual = model_fid(outparams, opts) - opts.fid
    D = opts.D
    points = getattr(opts, "fitted_points", None)  # From fitAMARES
    if points is not None:

        def fitted_part(fids):
            # With 1 / sqrt(n), the noise variance of a point is the same as in the FID
            spectra = ng.proc_base.fft(fids.T).T / np.sqrt(len(opts.fid))
            return spectra[slice(*points)]

        D = interleavefid(fitted_part(uninterleave(opts.D)))
    # noise_var may be a method name (str) or an externally measured variance (number)
    noise_var = opts.noise_var
    is_str = isinstance(noise_var, str)
    if is_str and noise_var.startswith("OXSA"):
        logger.debug(
            "Estimated CRLBs are calculated using the default noise variance "
            "estimation used by OXSA."
        )
        if points is None:
            opts.variance = np.var(opts.residual.real)
        else:
            residual = fitted_part(opts.residual)
            free = D.shape[1] if P is None else P.shape[1]
            opts.variance = np.sum(np.abs(residual) ** 2) / max(
                1, 2 * len(residual) - free
            )
        # OXSA style, the "noise as SD in TD from TD residue" option selected in the
        # Result Window of jMRUI V7.
    elif is_str and noise_var.lower().startswith("jmrui"):
        logger.debug(
            "Estimated CRLBs are calculated using the default noise variance "
            "estimation used by jMRUI."
        )
        end = len(opts.fid) - sum(len(fir_h) - 1 for fir_h, _ in fir_filters)
        opts.variance = np.var(opts.fid[:end][-len(opts.fid) // 10 :].real)
        if (
            fir_filters
        ):  # They also reduce the noise. This is the variance before the filters
            fir_h = reduce(np.convolve, [fir_h for fir_h, _ in fir_filters])
            opts.variance /= np.sum(np.abs(fir_h) ** 2)
        # jMRUI style, "noise as SD in TD from TD FID tall option selected in the
        # Result Window of jMRUI V7" (I hard-coded last 10% points)
    else:
        try:
            opts.variance = float(noise_var)
        except (TypeError, ValueError):
            raise ValueError(
                f"noise_var={noise_var!r} is not 'OXSA', 'jMRUI' or a valid number."
            ) from None
        logger.debug(
            f"The CRLB estimation will be divided by the input variance {opts.variance}"
        )

    if verbose:
        logger.debug(f"opts.D.shape={str(opts.D.shape)}")
        plt.plot(opts.residual.real)
        plt.title("residual")
        plt.show()
    opts.crlb, opts.crlb_cov = calculateCRB(
        D, opts.variance, P=P, verbose=verbose, return_cov=True
    )
    opts.resultpd = report_crlb(outparams=outparams, crlb=opts.crlb, Jacfunc=Jacfunc)
    return opts.crlb


class _LinkError(ValueError):
    """An expression in the prior knowledge that the CRLBs cannot use"""


def _parse_link(expr, names):
    """
    Parse the arithmetic expression of a linked parameter with sympy

    Functions and conditions are not allowed, because sympy and lmfit can interpret
    them differently, e.g. ``sinc(x)``.
    """
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Name, ast.Load, ast.Constant)
    allowed += (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.UAdd, ast.USub)
    nodes = list(ast.walk(ast.parse(expr.strip(), mode="eval")))
    used = {node.id for node in nodes if isinstance(node, ast.Name)}
    if not all(isinstance(node, allowed) for node in nodes) or not used <= names:
        raise ValueError(f"{expr!r} is not arithmetic with numbers and parameters")
    # Without these symbols, sympy reads names such as E or I as constants
    symbols = {name: sympy.Symbol(name, real=True) for name in used}
    return sympy_parser.parse_expr(expr, local_dict=symbols)


def create_pmatrix(pkpd, verbose=False, ifplot=False):
    """
    Creates a prior knowledge matrix (P-matrix) from a prior knowledge dataframe.

    The P-matrix represents the relationships and constraints between parameters
    based on prior knowledge, calculated according to Reference: S Cavassila et al., NMR Biomed. 2001 Jun;14(4):278-83.

    Args:
        pkpd (pandas.DataFrame): All parameters and their values, from ``parameters_to_dataframe``.
        verbose (bool): Flag to enable verbose output for debugging.
        ifplot (bool): Flag to enable plotting of the P-matrix.

    Returns:
        numpy.ndarray: Transposed P-matrix representing the relationships between parameters, with
          one row per parameter and one column per free parameter. The rows of fixed parameters, and of
          linked parameters that are clipped to one of their bounds, are zero.

    Raises:
        ValueError: If an expression is not arithmetic with numbers and parameters, e.g. ``(ak_A + ak_B) / 2``.
    """
    values = dict(zip(pkpd["name"], pkpd["value"]))
    linked = pkpd["expr"].notna()
    free_names = pkpd.loc[pkpd["vary"].astype(bool) & ~linked, "name"].to_numpy()
    links = pkpd[linked].set_index("name")[["expr", "min", "max"]].to_dict("index")

    def derivatives(name):
        """Derivatives of one parameter with respect to each free parameter"""
        if name not in links:
            return (free_names == name).astype(float)  # All zeros for fixed parameters
        expr, lower, upper = links[name].values()
        row = np.zeros(len(free_names))
        try:
            expression = _parse_link(expr, set(values))
            point = {s: values[s.name] for s in expression.free_symbols}
            value = float(expression.subs(point))
            bound = min(max(value, lower), upper)
            if not np.isclose(value, bound, rtol=1e-9, atol=1e-9):
                logger.warning(
                    f"{name}={expr} is {value:.6g}, but it is clipped to its bound "
                    f"{bound:.6g}. The CRLBs treat it as fixed."
                )
                return row
            for symbol in point:  # The other parameters may be linked too
                other = derivatives(symbol.name)
                if other.any():
                    row += float(expression.diff(symbol).subs(point)) * other
        except _LinkError:  # From one of the other parameters
            raise
        except Exception as e:
            raise _LinkError(
                f"Cannot calculate the CRLBs with the link {name}={expr}. Links can only "
                "contain numbers, parameter names, + - * / ** and parentheses."
            ) from e
        if verbose:
            logger.debug(f"{name}={expr} derivatives={row}")
        return row

    Pmatrix = np.array([derivatives(name) for name in pkpd["name"]]).T
    if ifplot:
        plt.title("Prior Knowledge Matrix")
        plt.imshow(Pmatrix, aspect="auto")
        plt.ylabel("Free parameters")
        plt.xlabel("All parameters")

    return Pmatrix.T
