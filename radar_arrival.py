"""Conservative, conditional echo-entry windows for tracked TMD observations."""

from datetime import datetime, timezone
import math

import numpy as np


def _edge_entry(pixels, velocity, radius):
    """Minutes until a small leading-edge patch enters the target disk."""
    speed = float(np.linalg.norm(velocity))
    unit = velocity / speed
    along = pixels @ unit
    cross = pixels - along[:, None]*unit
    space = radius**2 - np.sum(cross*cross, axis=1)
    intersects = space >= 0
    if np.count_nonzero(intersects) < 3:
        return None
    half_chord = np.sqrt(space[intersects])
    entry = (-along[intersects]-half_chord)/speed
    exit_at = (-along[intersects]+half_chord)/speed
    forward_entries = entry[exit_at > np.maximum(entry,0)]
    if len(forward_entries) < 3:
        return None
    # An isolated leading pixel is not enough to predict entry.
    return float(np.partition(forward_entries,2)[2])


def arrival_window(
    latest_scan, now, offsets_km, earlier_velocity, later_velocity, *,
    cadence_minutes, spatial_error_km, max_age_minutes, rounding_minutes,
):
    """Estimate broad entry into the ~5 km area, if motion holds.

    Call only after matching the same echo in three successive, verified
    observation frames. Inputs are actual scan seconds and km/min; directions
    use the same axes as the pixel offsets from the pin. Not a surface-rain
    prediction, a storm warning, or a time for rain to stop.
    """
    age = (now-latest_scan)/60
    if not math.isfinite(age) or not 0 <= age <= max_age_minutes:
        return None
    pixels = np.asarray(offsets_km,dtype=float)
    u,v = np.asarray(earlier_velocity,dtype=float),np.asarray(later_velocity,dtype=float)
    if pixels.ndim!=2 or pixels.shape[1]!=2 or len(pixels)<3 or u.shape!=(2,) or v.shape!=(2,):
        return None
    if not all(np.all(np.isfinite(array)) for array in (pixels,u,v)):
        return None
    a,b = float(np.linalg.norm(u)),float(np.linalg.norm(v))
    if not (.2<=min(a,b) and max(a,b)<=1.35 and u@v>=.9*a*b
            and np.linalg.norm(u-v)<=.4*max(a,b)):
        return None
    core_radius,possible_radius = 5-spatial_error_km,5+spatial_error_km
    if core_radius<=0:
        return None
    nominal=(u+v)/2
    early,late=[],[]
    for motion in (u,v,nominal):
        # Do not display an arrival if the echo may already overlap the
        # neighborhood in the elapsed time since the latest observed scan.
        if np.min(np.linalg.norm(pixels+age*motion,axis=1)) <= possible_radius:
            return None
        earliest=_edge_entry(pixels,motion,possible_radius)
        latest=_edge_entry(pixels,motion,core_radius)
        if earliest is None or latest is None or earliest<=age:
            return None
        early.append(earliest)
        late.append(latest)
    center=_edge_entry(pixels,nominal,5)
    half_minimum=cadence_minutes/2+spatial_error_km/max(a,b)
    low=min(min(early)-cadence_minutes/2,center-half_minimum)
    high=max(max(late)+cadence_minutes/2,center+half_minimum)
    step=rounding_minutes*60
    begin=math.floor((latest_scan+low*60)/step)*step
    end=math.ceil((latest_scan+high*60)/step)*step
    # Don't clip the uncertainty range to fit the UI or research horizon.
    if not (now < begin < end <= latest_scan+45*60):
        return None
    return {"from":datetime.fromtimestamp(begin,timezone.utc).isoformat(),
            "to":datetime.fromtimestamp(end,timezone.utc).isoformat()}
