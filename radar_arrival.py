"""Conservative, conditional echo-entry and echo-clearing windows for tracked TMD observations."""

from datetime import datetime, timezone
import math

import cv2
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

def _bounded_shape(cell, shape, margin):
    """The tracked footprint is clear of crop edges and has no enclosed gaps."""
    points = cell[2]
    left,top = np.min(points,axis=0)
    right,bottom = np.max(points,axis=0)
    height,width = shape
    if (left<margin or top<margin or right>=width-margin or bottom>=height-margin):
        return False
    raster = np.zeros((bottom-top+3,right-left+3),dtype=np.uint8)
    raster[points[:,1]-top+1,points[:,0]-left+1]=1
    cv2.floodFill(raster,None,(0,0),2)  # exterior; any enclosed zero is unknown
    return bool(np.all(raster))


def _passing_edge(pixels, motion, radius, core, pixel_km):
    """Latest pixel crossing and coherent occupancy, excluding tangencies."""
    speed=float(np.linalg.norm(motion))
    unit=motion/speed
    along=pixels@unit
    cross=pixels[:,0]*unit[1]-pixels[:,1]*unit[0]
    in_path=np.abs(cross)<radius
    if np.count_nonzero(in_path)<3:
        return None
    chord=np.sqrt(radius**2-cross[in_path]**2)
    first=(-along[in_path]-chord)/speed
    last=(-along[in_path]+chord)/speed
    end=float(np.max(last))
    close=max(.8,1.5*pixel_km/speed)
    # The observed trailing boundary must be supported by a patch, not a
    # lone extremal pixel. Core crossings must remain continuous.
    if np.count_nonzero(last>=end-close)<3:
        return None
    if core:
        if np.count_nonzero(np.abs(cross)<.65*radius)<3:
            return None
        order=np.argsort(first)
        if np.any(first[order][1:]>np.maximum.accumulate(last[order])[:-1]+1e-6):
            return None
    return end


def departure_window(
    latest_scan, now, cells, masks, target, scale, earlier_velocity, later_velocity, *,
    arrival, cadence_minutes, spatial_error_km, max_age_minutes, rounding_minutes,
):
    """Conditional clearing of this echo from the ~5 km area, not rain ending.

    Only expose after a valid entry window and a complete, three-scan analysis
    crop. Use all three observed shapes and both velocities, not GIF timing
    or an assumption that the echo ends at its center.
    """
    age=(now-latest_scan)/60
    if arrival is None or not 0<=age<=max_age_minutes or len(cells)!=3 or len(masks)!=3:
        return None
    u,v=np.asarray(earlier_velocity),np.asarray(later_velocity)
    nominal=(u+v)/2
    speed=float(np.linalg.norm(nominal))
    if not .2<=speed<=1.35:
        return None
    pixel_min=float(np.min(scale))
    pixel_max=float(np.max(scale))
    margin=math.ceil(spatial_error_km/pixel_min)+2
    core,possible=5-spatial_error_km,5+spatial_error_km
    if core<=0 or any(mask.shape!=masks[-1].shape for mask in masks):
        return None
    latest=cells[-1]
    latest_pixels={tuple(pixel) for pixel in latest[2]}
    early,late=[],[]
    for cell,mask in zip(cells,masks):
        if not _bounded_shape(cell,mask.shape,margin):
            return None
        shift=latest[0]-cell[0]
        aligned={tuple(pixel) for pixel in cell[2]+np.rint(shift).astype(int)}
        if len(aligned & latest_pixels)<.68*len(aligned | latest_pixels):
            return None
        pixels=(cell[2]+shift-target)*scale
        center=(latest[0]-target)*scale
        # A shallow grazing pass is not enough to time the rear boundary.
        for motion in (u,v,nominal):
            unit=motion/np.linalg.norm(motion)
            if abs(float(center[0]*unit[1]-center[1]*unit[0]))>.65*core:
                return None
            lo=_passing_edge(pixels,motion,core,True,pixel_max)
            hi=_passing_edge(pixels,motion,possible,False,pixel_max)
            if lo is None or hi is None:
                return None
            early.append(lo)
            late.append(hi)
        # Remaining observed pixels can invalidate an otherwise coherent
        # single-echo crossing. Inspect the real mask, even components too
        # small/large for the source tracker. Three pixels suppress a report
        # if near the pin or plausible along the echo's projection corridor.
        other=mask.copy()
        other[cell[2][:,1],cell[2][:,0]]=False
        sy,sx=np.where(other)
        if len(sx)>=3:
            actual=(np.column_stack((sx,sy))-target)*scale
            shifted=actual+shift*scale
            unit=nominal/speed
            along=shifted@unit
            cross=shifted[:,0]*unit[1]-shifted[:,1]*unit[0]
            corridor=(np.abs(cross)<=possible+2)&(along<=possible)&(along>=-45*speed-possible)
            near=np.sum(actual*actual,axis=1)<=(possible+3)**2
            if np.count_nonzero(corridor|near)>=3:
                return None
    # Large shifts in the trailing boundary between the reconstructed scan
    # silhouettes are evidence of growth/decay, not a precise clearing time.
    if max(early)-min(early)>cadence_minutes or max(late)-min(late)>cadence_minutes:
        return None
    center_end=_passing_edge((latest[2]-target)*scale,nominal,5,True,pixel_max)
    if center_end is None:
        return None
    half=cadence_minutes/2+spatial_error_km/speed
    low=min(min(early)-cadence_minutes/2,center_end-half)
    high=max(max(late)+cadence_minutes/2,center_end+half)
    step=rounding_minutes*60
    begin=math.floor((latest_scan+low*60)/step)*step
    end=math.ceil((latest_scan+high*60)/step)*step
    # The intervals must stay ordered even after outward rounding.
    if not (now < begin < end <= latest_scan+45*60
            and begin>=datetime.fromisoformat(arrival["to"]).timestamp()):
        return None
    return {"from":datetime.fromtimestamp(begin,timezone.utc).isoformat(),
            "to":datetime.fromtimestamp(end,timezone.utc).isoformat()}
