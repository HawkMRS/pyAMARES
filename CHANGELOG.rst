Latest Changes
--------------

v0.3.39dev
~~~~~~~~~~

**Fixed**
  - ``add_noise_FID``, and so ``simulate_fid`` with an ``snr_target``, adds noise to both the real and the imaginary part of the FID. It only added noise to the real part. The total noise is unchanged, so the SNR measured by ``fidSNR`` still matches ``snr_target``, but simulated FIDs and the results of fitting them differ from earlier versions.
  - The CRLBs no longer treat fixed parameters, such as ``g`` with the default ``g_global=0.0``, as unknown if no parameters are linked in the prior knowledge or after ``HSVDinitializer`` without prior knowledge. These CRLBs were too large, by about 25% for the two peaks in the HSVD tutorial.
  - ``create_pmatrix`` assigns every link to the right parameter if some parameters are linked to a fixed parameter, or to a parameter that is linked itself. The CRLBs were wrong in this case.
  - The CRLBs treat a linked parameter as constant if it is clipped to its own bound, and a warning shows which one. In the 31P brain examples, this happens to an outer line of an ATP multiplet if the spectrum is shifted by a few Hz. The CRLBs of the BATP and GATP frequencies were then too small.
  - Links can contain spaces, parentheses, powers and more than one parameter, e.g. ``(ak_A + ak_B) / 2``. The fit failed when its CRLBs were calculated. Links with functions or conditions still fail, but now the error shows the link.

Web interface
^^^^^^^^^^^^^

**Added**
  - Added an ``override_constraints`` option to the simulation mode of the web interface. This allows users to override the constraints defined in the prior knowledge dataset.
  - Added clear indications in the web interface that simulating with target SNR=0 produces a noise-free ideal FID.
  - Added a "Use g from the prior knowledge" option. The help text described it, but it could not be selected.
  - Added ``pyAMARES/script/requirements.txt`` for Streamlit Community Cloud, so the web interface no longer needs its own version of the ``requirements.txt`` of the library.

**Fixed**
  - Fixed a bug where frequency drift in the web interface affected the first point phase of the simulated FID.
  - Edits of the prior knowledge table are used right away. They were ignored without "Apply Changes", and after that they were also used for the next uploaded file.
  - The demo mode sets the dead time to 300 us. With recent Streamlit versions it stayed at 0.
  - Results stay on the page after another interaction, and are marked if the inputs have changed since.
  - Fitting prior knowledge with a single peak no longer fails.
  - Simulated FIDs in TXT format can be read by ``readmrs``. They were separated by tabs instead of spaces.
  - Excel prior knowledge files can be read: ``openpyxl`` is now installed with the ``streamlit`` extra.
  - Figures are closed after use, and two users plotting at the same time cannot get each other's figure.

**Changed**
  - The web interface needs Streamlit 1.56 and Python 3.10 or higher. The deprecated ``st.components.v1.html`` is no longer used.
  - The demo files are read from the installed package instead of GitHub.
  - Simulations of more than 200 MB are refused, because they could exceed the memory of Streamlit Community Cloud.
  - The frequency drift is disabled without "Enable perturbation". It was silently ignored before.
  - ``tests/test_gui.py`` runs the real app with Streamlit's ``AppTest`` instead of mocking Streamlit.

v0.3.38dev
~~~~~~~~~~

**Security**
  - Prior knowledge files can no longer run Python code (`Issue #20`_). Cells in the bounds and initial value rows were passed to ``eval()``, so a crafted CSV or Excel file could run any command when it was loaded by ``initialize_FID`` or ``amaresFit``. These cells now accept only numbers, ``+ - * /`` and parentheses, plus peak names and ``Hz``/``ppm`` units in the initial values. Versions up to and including v0.3.37dev are affected; do not load prior knowledge files from untrusted sources with them.

**Changed**
  - Bounds that are not numeric raise a ``ValueError`` that shows the cell. This includes ``(0, np.inf)``, which used to work by accident; write ``(0,`` for a bound without an upper limit.

Thanks to `@r3vpwnx`_ (Dilanka Kaushal Hewage) for reporting `Issue #20`_ and suggesting a patch.

.. _Issue #20: https://github.com/HawkMRS/pyAMARES/issues/20
.. _@r3vpwnx: https://github.com/r3vpwnx

v0.3.37dev
~~~~~~~~~~

**Fixed**
  - ``initialize_FID`` no longer raises ``ValueError: operands could not be broadcast together`` for some FID lengths, e.g. ``truncate_initial_points=8`` on a 250-point FID at ``sw=1250`` Hz. The time axis was built with ``np.arange(0, dwelltime * n, dwelltime)``, which returns ``n + 1`` points for some ``n`` due to floating-point rounding (287 of the lengths 1-4096 at 1250 Hz). It is now ``np.arange(n) * dwelltime``, with exactly ``n`` points and the same values. ``simulate_fid`` had the same bug and returned ``fid_len + 1`` points. The truncation debug message no longer swaps the old and new dead time.
  - A numeric ``noise_var`` in ``initialize_FID`` (e.g. ``noise_var=1.156e5``), as documented, no longer raises ``AttributeError: 'float' object has no attribute 'startswith'`` in ``evaluateCRB``. An invalid ``noise_var`` now raises a ``ValueError`` naming the accepted values.
  - ``fitAMARES(..., fit_range=...)`` no longer raises ``TypeError: default_objective() got an unexpected keyword argument 'fit_range'``. With the default ``objective_func``, ``objective_range`` is now used automatically, so this gives the same result as passing ``objective_func=pyAMARES.objective_range``. A custom ``objective_func`` without a ``fit_range`` argument raises a clear ``TypeError`` before fitting.
  - ``filter_param_by_ppm`` selects peaks by exact name. It matched names by suffix, so keeping peak ``7`` also kept ``27`` and ``37`` (e.g. out-of-window HSVD components), and keeping ``Cr`` would also keep ``PCr``.
  - ``report_amares`` wraps each reported phase into that peak's own phase bounds. It used the min/max over all peaks, so a ``(-360, 360)`` bound on one peak (e.g. water) turned a -69 deg phase on the others into 290 deg.

**Changed**
  - With a numeric ``noise_var``, the ``SNR`` column uses the noise SD ``sqrt(2 * noise_var)`` (complex SD from the per-channel variance) instead of the SD of the last 10% of the FID. The default ``noise_var='OXSA'`` and ``'jMRUI'`` are unchanged. The tail estimate assumes the FID has decayed to noise, so for short FIDs such as MRSI it underestimates the SNR; this is now documented in ``report_amares``. A numeric string such as ``noise_var='115600'``, which already worked for the CRLBs, also changes the SNR now.
  - ``filter_param_by_ppm`` warns once per removed multiplet anchor and lists the freed parameters with their bounds. Its docstring documents the 100 Hz default ``delta`` (0.78 ppm at 127.7 MHz; use ``delta=0`` for a strict ppm range) and that lines tied to a removed anchor become free.
  - The ``fit_range`` docstrings in ``fitAMARES`` and ``fitAMARES_kernel`` say that it is in ppm and that the CRLBs and SNR noise still use the whole FID.

v0.3.36dev
~~~~~~~~~~

**Added**
  - ``simulate_fid`` takes a ``carrier`` argument (ppm, default 0). If it is not 0, the simulated FID is shifted into the scanner frame, centered at ``carrier`` ppm, so it can be fitted with ``initialize_FID`` using the same ``carrier``. Before this, a simulated FID was always in the absolute frame and had to be fitted with ``carrier=0``, so passing the real-data value (e.g. 4.65 ppm for water-centered 1H) to ``initialize_FID`` shifted it twice and the fit failed.

**Fixed**
  - ``filter_fid_by_ppm`` applied the carrier shift twice when ``carrier`` is not 0. ``initialize_FID`` has already shifted ``opts.fid`` to absolute ppm, but the carrier was also subtracted from ``fit_ppm``, so the filter kept the wrong frequency band while the preview still shaded the requested range. Workflows with ``carrier=0``, including 31P, are unaffected. The ``MPFIR`` preview axis now includes ``carrier``.

**Changed**
  - Clarified the meaning of ``carrier`` in the ``initialize_FID``, ``simulate_fid`` and ``MPFIR`` docstrings and in the ``amaresFit --carrier`` help. ``carrier`` is the ppm value at the center of the acquired (scanner-frame) spectrum. ``initialize_FID`` shifts the FID to absolute ppm, and everything downstream (fitting, ``fit_range``, ``filter_fid_by_ppm``, ``filter_param_by_ppm``, HSVD) works in absolute ppm.

v0.3.35dev
~~~~~~~~~~

**Added**
  - New ``plotParameters.ifphase_components`` option (default ``False``) to show the fitted components in the bottom panel of ``plotAMARES`` in absorptive lineshape. The fitted phases are set to zero and the dead-time phase is removed for display only, and the fitted parameters are not changed. It is also available as ``--ifphase_components`` in ``amaresFit``. See the Fitting Result section of the "Getting Started - A Simple Example" page.

**Fixed**
  - ``generateparameter`` treats a NaN ``expr`` as ``None``, which pandas 3 can produce for empty expression cells (`Issue #17`_). The pandas 2.2+/3.0 ``LossySetitemError`` reported there was already fixed in v0.3.34dev.
  - ``preview_HSVD`` no longer raises ``IndexError: list index out of range`` when prior knowledge has more than 20 peaks. It now cycles through ``color_list``, so peaks after the 20th reuse earlier colors. This affects ``fitAMARES(..., ifplot=True)``, ``plotAMARES`` and ``HSVDinitializer(..., preview=True)``.
  - ``HSVDinitializer(..., preview=True)`` no longer raises ``IndexError: index N is out of bounds for axis 1`` when HSVD components broader than ``lw_threshold`` are dropped. The preview plot looked up components by their original HSVD numbers, which no longer matched the remaining components. Only the preview was affected; the returned parameters and their names are unchanged.

**Changed**
  - Prior-knowledge values are converted to float64 instead of float32 (``safe_convert_to_numeric``, ``unitconverter``). Fits no longer start from float32-rounded initial values, which changed results noticeably for ill-conditioned fits such as the 129Xe example in ``step4_X_nuclei.ipynb``.

**Removed**
  - Dropped the optional ``hlsvdpro`` dependency (`Issue #15`_). HSVD now always uses the bundled pure-Python ``pyAMARES.libs.hlsvd``, which NumPy 2.0+ users were already getting. ``hlsvdpro`` 2.0.0 has x86_64-only wheels and fails to import with NumPy 2.0+, and choosing it at build time broke installation on ARM machines such as Apple Silicon.

Thanks to `@andrewendlinger`_ for reporting `Issue #15`_ and `Issue #17`_, and for contributing this version in `PR #16`_ and `PR #19`_.

.. _Issue #15: https://github.com/HawkMRS/pyAMARES/issues/15
.. _Issue #17: https://github.com/HawkMRS/pyAMARES/issues/17
.. _PR #16: https://github.com/HawkMRS/pyAMARES/pull/16
.. _PR #19: https://github.com/HawkMRS/pyAMARES/pull/19
.. _@andrewendlinger: https://github.com/andrewendlinger

v0.3.34dev
~~~~~~~~~~

**Added**
  - ``run_parallel_fitting_with_progress`` writes batch-fitting progress to a rotating log file (rotated every 10 minutes) using a new ``BATCH_INFO`` log level, logs the initial fitting parameters before each batch run, and takes a new ``loglevel`` parameter setting that file's threshold.

**Changed**
  - Replaced the stdlib-based logging with `loguru <https://github.com/Delgan/loguru>`_, which is now a required dependency. ``get_logger`` and the ``LOG_STYLE`` setting are removed, and ``pyAMARES.libs.logger`` now only configures loguru's console handler.
  - ``pyAMARES.libs.logger.set_log_level()`` no longer accepts ``verbose``, and additionally accepts loguru's ``TRACE`` and ``SUCCESS`` levels. Console output keeps the v0.3.33 look: ``INFO`` and above, on stdout, as ``[AMARES | LEVEL] message``. ``BATCH_INFO`` records go only to the log file.
  - The default ``logfilename`` of ``run_parallel_fitting_with_progress`` changed from ``multiprocess_log.txt`` to ``logs/parallelfitting.log``. The new ``loglevel`` parameter comes before ``objective_func``, so calls passing ``objective_func`` positionally must switch to a keyword argument.
  - Downgraded many ``logger.info`` calls to ``logger.debug`` to reduce console verbosity, and converted old ``%``-style log format strings to f-strings.
  - Removed the ``redirect_stdout_to_file`` context manager from ``multiprocessing.py`` in favor of ``loguru``'s file sink.
  - Added pandas 2.0/3.0 compatibility fixes in ``PriorKnowledge.py`` (``unitconverter``, ``generateparameter``) and ``hsvd.py`` (``uniquify_dataframe``).
  - Renamed the ``--current-env`` nbval flag to ``--nbval-current-env`` in CI and ``pytest.ini``.
  - Raised the minimum required ``matplotlib`` version from ``3.1.3`` to ``3.6.0`` to match the ``layout="constrained"`` usage in ``visualization.py`` (introduced in v0.3.33).

Thanks to `@bastigw`_ for contributing this version in `PR #14`_.

.. _PR #14: https://github.com/HawkMRS/pyAMARES/pull/14
.. _@bastigw: https://github.com/bastigw

v0.3.33
~~~~~~~

**Fixed**
  - Fixed ``FutureWarning`` messages from pandas.
  - Set default numeric type for prior knowledge to float.

**Changed**
  - Updated logging statements to more applicable levels (e.g. INFO to DEBUG).
  - Changed tight layout to constrained layout for figures with subplots in ``visualization.py``.
  - Simplified OS test matrix by skipping Python 3.9, 3.11, 3.13.
  - Disabled preview for ``HSVDinitializer`` in ``tests/step2_simple.ipynb`` to reduce CI/CD failures.

Thanks to `@bastigw`_ for contributing this version in `PR #10`_.

.. _PR #10: https://github.com/HawkMRS/pyAMARES/pull/10
.. _@bastigw: https://github.com/bastigw

v0.3.32
~~~~~~~

**Added**
  - Added support for Python 3.13 and 3.14.
  - Modernized CI/CD workflows with reusable workflows and new triggers.
  - Created a legacy branch ``legacy2025`` and labeled it as ``v0.3.29-legacy2025`` for users who need to maintain compatibility with Python 3.6 and 3.7.

**Fixed**
  - Fixed a bug that ``.vscode`` is not ignored in the ``.gitignore`` file.

**Changed**
  - Updated minimum Python version requirement from 3.6 to 3.8 across all configuration files
  - Updated recommended Python version from 3.8 to 3.12. 
  - Expanded test matrix to cover Python 3.8-3.14 on Ubuntu, Windows, and macOS.
  - Removed older Intel-based macOS (``macos-13``) from test matrix. 
  - Changed the default python version for readthedocs from 3.8 to 3.12.
  - Updated documentation to reflect the new minimum and recommended Python versions, and added notes for legacy users to download the ``legacy2025`` branch when needed.

Thanks to `@bastigw`_ for contributing this version in `PR #9`_.

.. _PR #9: https://github.com/HawkMRS/pyAMARES/pull/9
.. _@bastigw: https://github.com/bastigw

v0.3.31
~~~~~~~
**Fixed**
  - Fixed a bug in the web interface where non-``.txt`` format FIDs were incorrectly identified as ``.txt`` files, causing program crashes.
  - Fixed a bug in both the web interface and command-line script where the code attempted to access non-existent ``result_sum`` and ``simple_pd`` from the fitted result object.

v0.3.30
~~~~~~~
**Added** 
  - Added a new "Simple FID Simulation" mode to the Streamlit app ``script/amaresfit_gui.py``. This mode allows users to simulate FIDs using prior knowledge dataset and perturbed the parameters.
s needed
  - Added ``extra_line_broadening`` to ``fid.simulate_fid`` to allow users to add extra line broadening to the simulated FID before adding noise. This avoid SNR bias introduced by extra global linebroadening factors.

**Fixed**
  - Fixed a bug in the Streamlit app where editing prior knowledge (PK) would remove ``#`` symbols from comment rows, causing file parsing to fail when the comment line appears as the first line

v0.3.29
~~~~~~~


**Added** 
  - Added a streamlit app ``script/amaresfit_gui.py`` to provide a graphical user interface for pyAMARES. 

v0.3.28
~~~~~~~


**Fixed**
  - Fixed a bug in CRLB calculation that caused failures when multiple fitting parameters were fixed.
  - Fixed logger print format typos across multiple files.

v0.3.27
~~~~~~~

**Added**
  - Added ``logger.py`` module to API documentation.
  - Added more comprehensive ``ruff`` checking configurations in ``pyproject.toml``.

**Changed**
  - Replaced remaining ``print`` and ``warning`` statements with the new logging system.
  - Reorganized import statements across multiple files to follow best practices (alphabetical ordering, standard library imports first).
  - Excluded Jupyter notebooks and third-party code from ``ruff`` linting. 
  - Updated long description in ``setup.py`` with proper line breaks for PEP-8 standards.

v0.3.26
~~~~~~~

**Added**
  - Added comprehensive code formatting with ``ruff`` as mentioned in `Issue #5`_.
  - Added ``ruff`` requirements to setup.py with dedicated install option: ``pip install -e ".[ruff]"``
  - Added ``dev`` dependencies in setup.py to include jupyter, documentation, and code quality tools.
  - Added GitHub CI/CD configuration with ``ruff.yml`` for automated code quality checks.
  - Added CONTRIBUTING.rst to documentation with guidelines for contributors.

**Changed**
  - Significantly reformatted codebase using ``ruff`` for consistent code style.
  - Updated documentation structure with inclusion of CONTRIBUTING.rst.
  - Revised README.rst with improved contributor guidelines.
  - Updated docs/source/index.rst to include links to contribution information.

.. _Issue #5: https://github.com/HawkMRS/pyAMARES/issues/5

v0.3.25
~~~~~~~

**Added**
  - Added centralized logging system with ``pyAMARES/libs/logger.py`` module for better debugging and output management.
  - Implemented configurable log levels (DEBUG, INFO, WARNING) via ``get_logger()`` and ``set_log_level()`` functions.
  - Replaced print statements with proper logging in several modules (``PriorKnowledge.py``, ``fid.py``, ``lmfit.py``, ``crlb.py``).
  - Added ability to control output verbosity, especially useful when processing multiple spectra in loops.

**Changed**
  - Improved code consistency by standardizing status and warning messages across the package.
  - Enhanced user experience with cleaner console output and better filtering options.

**Fixed**
  - Addressed console flooding issues when processing large batches of spectra.

Thanks to `@andrewendlinger`_ for contributing this version in `PR #4`_.

.. _PR #4: https://github.com/HawkMRS/pyAMARES/pull/4
.. _@andrewendlinger: https://github.com/andrewendlinger

v0.3.24
~~~~~~~

**Added**
  - Added ``tests`` directory to the package with Jupyter notebook test examples. 
  - Implemented CI/CD pipeline testing against multiple Python versions (3.7, 3.8, 3.10, and 3.12) on Ubuntu-22.04.

**Fixed**
  - Fixed an image link in README.rst

v0.3.23
~~~~~~~

**Fixed**
  - Fixed compatibility issues with Numpy 2.0 and Scipy 1.14.0+ and above.
  - Fixed a critical bug introduced in v0.3.18 where the incorrectly included ``simple_df`` broke ``fitAMARES`` when using HSVD generated parameters.

v0.3.22
~~~~~~~

**Fixed**
  - Fixed a bug in ``initialize_FID`` where J-coupling constants in the priori knowledge spreadsheet could not be float numbers.

v0.3.21
~~~~~~~

**Added**
  - Added ``delta_phase`` parameter to ``initialize_FID`` for applying additional phase offset (in degrees) to the prior knowledge phase values.
  - Added ``delta_phase`` to script ``amaresfit.py``

v0.3.20
~~~~~~~

**Added**
  - Added ``scale_amplitude`` to ``initialize_FID`` to scale the amplitude of input prior knowledge dataset.
  - Added ``scale_amplitude`` to script ``amaresfit.py``
  - Added a bool ``notebook`` to ``run_parallel_fitting_with_progress`` to toggle the Progress Bar for jupyter notebook.

**Fixed**
  - Fixed an important but not critical bug where lowerbound (``lval``) parameter of linewidth ``dk`` read from prior knowledge dataset by ``initialize_FID`` was always ignored and set to 0 in all versions prior to v0.3.20.
  - Fixed a critical bug introduced in v0.3.19 (commit e319a5c) that broke the function ``run_parallel_fitting_with_progress``.
  - Install ``hlsvdpro`` only when ``platform.machine()`` returns ``x86_64`` or ``amd64``.

v0.3.19
~~~~~~~

**Added**
  - Added ``remove_zero_padding`` function to eliminate zero-filled data points that could cause incorrect SNR calculations.

v0.3.18
~~~~~~~

**Added**
  - Added ``simple_df`` Dataframe to the ``fid_parameters``. 

**Fixed**
  - Fixed a typo in the equation in ``what.rst``.
  

v0.3.17
~~~~~~~

**Added**
  - Added ``objective_func`` parameter to ``multiprocessing.run_parallel_fitting_with_progress`` and ``multiprocessing.fit_dataset`` functions
  - Fixed minor typos

v0.3.16
~~~~~~~

**Added**
  - Added ``params_to_result_pd``, which is the inverse function of ``params_to_result_pd``. 

v0.3.15
~~~~~~~

**Fixed**
  - Fixed a critical bug where J-coupling expressions ending with ``Hz`` were incorrectly interpreted as ``ppm``.
  - Fixed a critical bug that prevented correct parsing of prior knowledge when there was a space in J-coupling strings, such as "0.125 ppm" and "15 Hz".
  - Loosen the bounds of chemical shift of ATP peaks in the attached example prior knowledge datasets of human brain at 7T.
  - Updated the ``simple_tutorial.ipynb`` to use the new prior knowledge dataset and the new API.


v0.3.14
~~~~~~~

**Added**
  - Added ``print_lmfit_fitting_results``, a function to print key ``lmfit`` fitting results from the ``fitting_results.out_obj``.

**Fixed**
  - Changed the version number from ``0.4.0`` to ``0.3.10`` to better manage version increments.

v0.3.13
~~~~~~~

**Added**
  - Added ``result_pd_to_params``, a function that converts fitted results from a DataFrame format into a Parameters object for use with ``simulate_fid``.

**Fixed**
  - Set ``normalize_fid=False`` to be turn it off for ``initialize_FID`` by default.

v0.3.12
~~~~~~~

**Fixed**
  - Fixed a bug in the ``sum_multiplets`` function that prevented the SNR multiplets from being added.
  - Revised the printouts for when ``initialize_with_lm`` is enabled.

v0.3.11
~~~~~~~

**Fixed**
  - Updated the ``result["phase"]`` and ``result["phase_sd"]`` to be wrapped according to the minimum and maximum degree constraints defined in the prior knowledge dataset.

v0.3.10
~~~~~~~

**Added**
  - Added the ``initialize_with_lm`` option to both ``fitAMARES`` and ``run_parallel_fitting_with_progress`` functions.
  - Added a ``highlight_dataframe`` function that highlights rows in a DataFrame based on the values of a specified column.

**Fixed**
  - Updated docstrings in numerous functions to ensure they render properly.
  - Add ``result["phase"] = (result["phase"] + 180) % 360 - 180`` to ``report.py`` to wrap ~360 degrees to ~0
  - Fixed a bug in ``readmat.py``
  - Fix a bug that the internal initializer ``initialize_with_lm`` always uses the input method to initialize. Now it uses ``leastqs`` as the internal initializer.

v0.3.9
~~~~~~

**Added**
  - The peak-wise Signal-to-Noise Ratio (SNR) is now added to each ``result_pd``. The Standard Deviation (SD) of the noise is obtained from the last 10% of points in the FID.

**Fixed**
  - Mute ``__version__`` and ``__author__`` printouts. 

v0.3.8 
~~~~~~

**Added** 
  - Add a ``read_fidall`` function to read GE MNS Research Pack **fidall** generated MAT-files. 

v0.3.7
~~~~~~

**Fixed** 
  - Instead of `try .. catch`, use ``def is_mat_file_v7_3(filename)`` to identify if a file is V-7.3 

v0.3.6
~~~~~~

**Added**
  - The ``readmrs`` function now supports any MAT-files containing either an ``fid`` or ``data`` variable. This enhancement makes it compatible with GE fidall reconstructed MAT-files as well as Matlab formats written by jMRUI.

v0.3.5
~~~~~~

**Fixed**
  - Fixed a bug where, if the ppm needs to be flipped while the carrier frequency is not 0 ppm, the resulting spectrum looks wrong with a ``fftshift()``.

v0.3.4
~~~~~~

**Added**
  - An argument ``noise_var`` to ``initialize_FID`` that allows users to select CRLB estimation methods based on user-defined noise variance. By default, it employs the noise variance estimation method used by OXSA, which estimates noise from the residual. Alternatively, users can opt for jMRUI's default method, which estimates noise from the end of the FID.

v0.3.3
~~~~~~

**Added**
  - Fixed the ``carrier`` placeholder. If ``carrier`` is not 0 ppm, shift the center frequency accordingly. 

v0.3.2
~~~~~~

**Added**
  - Updated the ``generateparameter`` to allow a single number in the bounds region to fix a parameter. This update resolves issues with parameter bounds specification.

v0.3.1
~~~~~~

**Added**
  - Introduced a ``read_nifti`` placeholder to facilitate future support for the NIFTI file format.


**This document describes all notable changes to pyAMARES.**
