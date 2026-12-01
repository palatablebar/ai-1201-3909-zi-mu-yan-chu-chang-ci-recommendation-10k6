from dataclasses import dataclass
from math import atan2, degrees, hypot

from ..model import ContractError, integer, mapping, number, sequence
from .contracts import ItemAssessment


@dataclass(frozen=True)
class Optical:
    maximum_angle: float
    min_width: float
    maximum_distance: float
    lean: float


def settings(option):
    return Optical(number(option.get('maximum_angle',43),'maximum view angle',1,89),
                   number(option.get('minimum_caption_width',1.6),'minimum caption width',.5,25),
                   number(option.get('maximum_distance',21),'maximum distance',2,150),
                   number(option.get('seat_eye_height',1.16),'eye height',.6,2.5))


def position(raw):
    if not isinstance(raw,list) or len(raw)!=3:
        raise ContractError('INVALID_VENUE_POINT')
    return tuple(number(value,'coordinate',-130,130) for value in raw)


def shadow(seat, screen, divider):
    ys = abs(screen[1]-seat[1])
    if ys<1e-9:
        return False
    plane = divider.get('y')
    y = number(plane,'divider row',-130,130)
    step = (y-seat[1])/(screen[1]-seat[1])
    if not 0<step<1:
        return False
    projected_h = seat[2] + step*(screen[2]-seat[2])
    projected_x = seat[0] + step*(screen[0]-seat[0])
    left = number(divider.get('left'),'divider left',-130,130)
    right = number(divider.get('right'),'divider right',left,130)
    return left<=projected_x<=right and projected_h<=number(divider.get('height'),'divider height',0,30)


def sightline(layout, plan):
    x,y,z = position(layout.get('seat'))
    chair = (x,y,z+plan.lean)
    screen = position(layout.get('screen'))
    angle = degrees(atan2(abs(screen[0]-x),abs(screen[1]-y)))
    far = hypot(screen[0]-x,screen[1]-y)
    if angle>plan.maximum_angle or far>plan.maximum_distance:
        return None,'CAPTION_VIEW_ANGLE'
    for barrier in sequence(layout.get('dividers',[]),'seating dividers',30):
        if shadow(chair,screen,mapping(barrier,'divider')):
            return None,'CAPTION_OBSTRUCTED'
    width = number(layout.get('width'),'screen width',0,35)
    if width < plan.min_width:
        return None,'CAPTION_SCREEN_TOO_SMALL'
    return (angle,far),''


def caption_channels(raw, viewer, at):
    channels = sequence(raw,'subtitle offers',40)
    available = []
    for track in channels:
        metadata = mapping(track,'subtitle track')
        language = metadata.get('locale')
        if language not in (viewer,'any'):
            continue
        opens = integer(metadata.get('starts',0),'track activates')
        retired = integer(metadata.get('ends',2**53-1),'track expires')
        if not opens<=at<retired:
            continue
        title = metadata.get('channel')
        if isinstance(title,str) and len(title)<45:
            available.append(title)
    return sorted(set(available))


def projected_reserve(room, visitor):
    handrails = room.get('wheelchair_positions')
    if handrails is None:
        return None
    vacancies = sequence(handrails,'wheelchair slots',36)
    band = visitor.facets.get('access_section')
    output = []
    for value in vacancies:
        raw = mapping(value,'wheelchair slot')
        if band and raw.get('section')!=band:
            continue
        if raw.get('reserved') is True:
            continue
        station = integer(raw.get('row'),'aisle row',1,100)
        output.append(station)
    return sorted(set(output))


def audio_readiness(hall, visitor):
    device = visitor.facets.get('caption_receiver')
    if device is None:
        return True
    units = mapping(hall.get('receivers',{}),'receiving devices')
    count = integer(units.get(device,0),'available caption receivers',0,250)
    return count>0


def access_gates(hall, request, at):
    """Enforce receiver / subtitle-language / wheelchair demands.

    The facility record lives inside the venue survey (``layout``). A venue
    without survey data is evaluated against an empty hall, so every demanded
    facility check fails closed instead of being skipped. Returns the denial
    reason or an empty string when all demanded facilities are verified.
    """
    if not audio_readiness(hall, request):
        return 'CAPTION_RECEIVER_UNAVAILABLE', [], None
    tracks = caption_channels(hall.get('tracks', []), request.facets.get('subtitle_locale'), at)
    if request.facets.get('subtitle_locale') and not tracks:
        return 'CAPTION_LANGUAGE_UNAVAILABLE', tracks, None
    reserve = projected_reserve(hall, request)
    if request.facets.get('access_section') and not reserve:
        return 'WHEELCHAIR_SLOT_UNAVAILABLE', tracks, reserve
    return '', tracks, reserve


def check(row, request, rule, cohort):
    attributes = row['attributes']
    if request.facets.get('step_free')=='yes' and attributes.get('step_free') is not True:
        return ItemAssessment.refuse('STEP_FREE_ROUTE_REQUIRED')
    plan = attributes.get('layout')
    surveyed = plan is not None
    # Missing survey is an empty hall for accessibility purposes: the three
    # facility checks below must never be bypassed for an unsurveyed venue.
    hall = mapping(plan,'hall layout') if surveyed else {}
    denial, tracks, reserve = access_gates(hall, request, request.at)
    if denial:
        return ItemAssessment.refuse(denial)
    if not surveyed:
        # No geometric survey on file. For searches without accessibility
        # demands the candidate keeps a conservative penalty so niche shows do
        # not disappear; with such a demand the gates above already failed
        # closed.
        return ItemAssessment(.84,{'sightline':'unverified_layout'})
    pair, failure = sightline(hall,rule)
    if failure:
        return ItemAssessment.refuse(failure)
    angle, distance = pair
    return ItemAssessment(1.2-.22*angle/rule.maximum_angle,{'caption_angle':round(angle,2),'screen_distance':round(distance,2),'caption_channels':tracks,'accessible_rows':reserve or []})
