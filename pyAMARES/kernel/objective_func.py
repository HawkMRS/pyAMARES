import nmrglue as ng
import numpy as np

from .fid import apply_fir_filters, interleavefid, multieq6, uninterleave


def default_objective(params, x, fid, fir_filters=None):
    fittedspec = multieq6(params, x)
    if fir_filters:  # The same filters as in the fid, from filter_fid_by_ppm
        fittedspec = interleavefid(
            apply_fir_filters(uninterleave(fittedspec), fir_filters)
        )
    residual = interleavefid(fid) - fittedspec
    return residual


def objective_range(params, x, fid, fit_range=None, fir_filters=None):
    residual = default_objective(params, x, fid, fir_filters=fir_filters)
    if fit_range is None:
        return residual
    else:
        residual = ng.proc_base.fft(uninterleave(residual))
    return interleavefid(residual[fit_range[0] : fit_range[1]])


def objective(params, x, fid):
    fittedspec = uninterleave(multieq6(params, x))
    residual = np.real((fid.astype("complex64") - fittedspec.astype("complex64")) ** 2)
    return residual


def objective3(params, x, fid):
    fittedspec = multieq6(params, x)
    residual = interleavefid(fid) - fittedspec
    return residual**2
