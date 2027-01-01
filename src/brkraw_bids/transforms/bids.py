"""Pure transform functions for the brkraw-bids metadata specs.

The brkraw remapper executes this file as source text (``exec``), so it must
stay self-contained: standard library only, no relative imports. A transform
returns ``None`` when a value cannot be derived with certainty; the spec field
is then to be omitted by the consumer (never guessed).
"""

from __future__ import annotations

import logging
import math
import re

# MHz per Tesla for the proton Larmor frequency.
_GAMMA_MHZ_PER_T = 42.577478
_NOMINAL_FIELDS = (4.7, 7.0, 9.4, 11.7, 14.1, 15.2, 17.2, 18.8, 21.1)


def _as_list(value):
    """Return value as a flat python list (None -> [])."""
    if value is None:
        return []
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(_as_list(item))
        return out
    return [value]


def _to_float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _floats(value):
    out = []
    for item in _as_list(value):
        number = _to_float(item)
        if number is None:
            return []
        out.append(number)
    return out


def _first_float(value):
    values = _floats(value)
    return values[0] if values else None


def _clean_string(value):
    text = str(value).strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1]
    text = re.sub(r"\^+", " ", text)
    return " ".join(text.split())


def strip_bruker_string(value):
    """JCAMP string without angle brackets; None when empty or missing."""
    items = [s for s in (_clean_string(v) for v in _as_list(value)) if s]
    return items[0] if items else None


def coil_name(value):
    """Coil name(s) joined with ', '; None when empty."""
    items = [s for s in (_clean_string(v) for v in _as_list(value)) if s]
    return ", ".join(items) if items else None


def pulprog_name(value):
    """PULPROG without angle brackets and the '.ppg' suffix."""
    text = strip_bruker_string(value)
    if not text:
        return None
    if text.lower().endswith(".ppg"):
        text = text[:-4]
    return text or None


def method_name(value):
    """Method name without '<Bruker:...>' decoration (e.g. 'EPI', 'DtiEpi')."""
    text = strip_bruker_string(value)
    if not text:
        return None
    if ":" in text:
        text = text.split(":", 1)[1]
    return text or None


def field_strength_tesla(value):
    """Nominal field strength (T) from the imaging frequency (MHz).

    Snapped to the nearest nominal field within 2 %, else rounded to 0.1.
    """
    freq = _first_float(value)
    if freq is None or freq <= 0:
        return None
    tesla = freq / _GAMMA_MHZ_PER_T
    nearest = min(_NOMINAL_FIELDS, key=lambda f: abs(f - tesla))
    if abs(nearest - tesla) / nearest <= 0.02:
        return nearest
    return round(tesla, 1)


def ms_to_s(value):
    """Milliseconds to seconds; several echoes stay a list."""
    values = _floats(value)
    if not values:
        return None
    seconds = [v / 1000.0 for v in values]
    return seconds[0] if len(seconds) == 1 else seconds


def ms_to_s_first(value):
    """First element, milliseconds to seconds."""
    number = _first_float(value)
    return None if number is None else number / 1000.0


def ms_to_s_positive(value):
    """First element, milliseconds to seconds, only when > 0."""
    number = _first_float(value)
    if number is None or number <= 0:
        return None
    return number / 1000.0


def first_float(value):
    """First element as float (degrees for flip angle)."""
    return _first_float(value)


def partial_fourier_fraction(value):
    """Fraction acquired from VisuAcqPartialFourier; None when all are 1.

    The product of the elements is the reduction factor (1 x 1.6 -> 1.6),
    reported as its inverse (0.625). A product below 1 is already a fraction.
    """
    values = _floats(value)
    if not values or all(v == 1 for v in values):
        return None
    product = 1.0
    for v in values:
        product *= v
    if product <= 0:
        return None
    if product == 1:
        return None
    return 1.0 / product if product > 1 else product


def acquisition_type(value):
    """'2D' or '3D' from VisuCoreDim / ACQ_dim."""
    number = _first_float(value)
    if number == 2:
        return "2D"
    if number == 3:
        return "3D"
    return None


def parallel_factor_in_plane(value):
    """Phase element (index 1) of PVM_EncPpi when > 1, else None."""
    factor = _phase_factor(value)
    return factor if factor is not None and factor > 1 else None


def _phase_factor(ppi):
    values = _floats(ppi)
    if len(values) < 2:
        return None
    return values[1] if values[1] >= 1 else None


def _ees_seconds(echo_spacing_ms, ppi, nshots):
    spacing = _first_float(echo_spacing_ms)
    factor = _phase_factor(ppi)
    shots = _first_float(nshots)
    if spacing is None or spacing <= 0 or factor is None or shots is None or shots < 1:
        return None
    return spacing / 1000.0 / factor / shots


def effective_echo_spacing(echo_spacing, ppi, nshots):
    """Seconds: PVM_EpiEchoSpacing (ms) / 1000 / in-plane factor / shots."""
    return _ees_seconds(echo_spacing, ppi, nshots)


def total_readout_time(echo_spacing, ppi, nshots, grad_encoding, core_size, matrix):
    """Seconds: EffectiveEchoSpacing * (phase matrix size - 1)."""
    ees = _ees_seconds(echo_spacing, ppi, nshots)
    if ees is None:
        return None
    names = [_clean_string(n).lower() for n in _as_list(grad_encoding)]
    if "phase_enc" not in names:
        return None
    index = names.index("phase_enc")
    sizes = _floats(core_size)
    if len(sizes) <= index:
        sizes = _floats(matrix)
    if len(sizes) <= index:
        return None
    size = sizes[index]
    if size < 2:
        return None
    return ees * (size - 1)


def number_of_shots(value):
    """PVM_EpiNShots as int."""
    number = _first_float(value)
    if number is None or number < 1:
        return None
    return int(round(number))


def dummy_scans(value, method=None, npro=None):
    """Discarded volumes from PVM_DummyScans as int; 0 is kept.

    A SORDINO or ZTE scan counts dummies in spokes: PVM_DummyScans / NPro, None when that is no
    whole number or NPro is not there to tell.
    """
    number = _first_float(value)
    if number is None or number < 0:
        return None
    if number == 0 or not _counts_spokes(method):
        return int(round(number))
    spokes = _first_float(npro)
    if spokes is not None and spokes > 0 and number % spokes == 0:
        return int(number // spokes)
    logging.getLogger("brkraw_bids").warning(
        "NumberOfVolumesDiscardedByScanner left out: %g dummy spokes with NPro %s make no whole number of volumes",
        number, "absent" if spokes is None else f"{spokes:g}")
    return None


def _counts_spokes(method):
    """Whether the method is SORDINO or ZTE, whose scan counters run in spokes."""
    name = (strip_bruker_string(method) or "").lower()
    return "sordino" in name or "zte" in name


def task_name(task):
    """TaskName from the context map value bids.task; None when empty."""
    if task is None:
        return None
    text = str(task).strip()
    return text or None


def resonant_nucleus(value):
    """ResonantNucleus string (e.g. '1H') from acqp NUCLEUS; None when empty or 'off'."""
    for item in _as_list(value):
        text = _clean_string(item)
        if text and text.lower() != "off":
            return text
    return None


def positive_int_first(value):
    """First element as a positive int; None otherwise."""
    number = _first_float(value)
    if number is None or number < 1:
        return None
    return int(round(number))


def spectral_points(matrix, dig_shift, rx_filter):
    """Written MRS point count: first PVM_SpecMatrix element minus the pre-echo points.

    Pre-echo points: PVM_DigShift when present, else floor(ACQ_RxFilterInfo[0][0]) when > 0,
    else 0 (same rule as brkraw-mrs). None when the matrix is missing or nothing remains.
    """
    points = positive_int_first(matrix)
    if points is None:
        return None
    shift = _first_float(dig_shift)
    if shift is None:
        shift = _first_float(rx_filter)
    removed = int(math.floor(shift)) if shift is not None and shift > 0 else 0
    remaining = points - removed
    return remaining if remaining >= 1 else None


def positive_float_first(value):
    """First element as float when > 0 (angles in degrees, frequencies in MHz)."""
    number = _first_float(value)
    if number is None or number <= 0:
        return None
    return number


def steam_mixing_time(method, mixing_time):
    """MixingTime (s) from StTM (ms); only for a STEAM method."""
    name = method_name(method)
    if not name or "steam" not in name.lower():
        return None
    return ms_to_s_positive(mixing_time)


def water_suppression(mode, onoff):
    """True when PVM_WsMode is not None and PVM_WsOnOff is On; False when the mode is None.

    None (omitted) when the mode is absent or unrecognised.
    """
    text = strip_bruker_string(mode)
    if text is None:
        return None
    if text.lower() in ("none", "no_suppression"):
        return False
    state = on_off_bool(onoff)
    return bool(state) if state is not None else None


def on_off_bool(value):
    """True for 'On'/'Yes', False for 'Off'/'No'/'None' (case-insensitive); None when unknown."""
    text = strip_bruker_string(value)
    if text is None:
        return None
    low = text.lower()
    if low in ("on", "yes", "true"):
        return True
    if low in ("off", "no", "false", "none"):
        return False
    return None


def voxel_size_mm(value):
    """Three voxel edge lengths (mm) from PVM_VoxArrSize; None unless 3 positive values."""
    values = _floats(value)
    if len(values) < 3:
        return None
    first = values[:3]
    return first if all(v > 0 for v in first) else None


def omit_zero_time(value):
    """A time (one value, or a list) as it is; None when it is or holds 0 (no echo time to tell)."""
    if any(_to_float(item) == 0 for item in _as_list(value)):
        return None
    return value


def series_repetition_time(value, method, repetitions, npro, spoke_tr, old_spoke_tr, visu_tr):
    """RepetitionTime (s) of a SORDINO or ZTE series: NPro x the TR of one spoke (ms).

    ``value`` (the TR of the sequence) is kept for other methods and for one volume. None without
    NPro: the spoke TR is never the TR of a series.
    """
    volumes = _first_float(repetitions)
    if not _counts_spokes(method) or volumes is None or volumes <= 1:
        return value
    spokes = _first_float(npro)
    if spokes is None or spokes <= 0:
        return None
    for tr in (spoke_tr, old_spoke_tr, visu_tr):
        number = _first_float(tr)
        if number is not None and number > 0:
            return spokes * number / 1000.0
    return None
