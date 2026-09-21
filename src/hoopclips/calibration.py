"""Source-local, reviewed hoop checkpoints for offline calibration experiments."""
from bisect import bisect_right
import math


class CalibrationSchedule:
    """Hold the most recent checkpoint; never interpolate across a camera move.

    A legacy single box/opening is equivalent to a checkpoint at zero. Checkpoints
    describe geometry, not shot labels. They must be chosen independently of targets.
    """

    def __init__(self, spec: dict, dims: tuple[int, int]):
        rows = spec.get('checkpoints', [{**spec, 'at_s': 0.}])
        self.times, self.geometries = [], []
        for row in rows:
            t, box, opening = row['at_s'], row['box'], row['opening']
            if (isinstance(t, bool) or not isinstance(t, (float, int)) or
                    not math.isfinite(t) or t < 0 or
                    (self.times and t <= self.times[-1])):
                raise ValueError('checkpoint times must be finite, nonnegative and strictly increasing')
            if (len(box) != 4 or any(isinstance(v, bool) or not isinstance(v, int) for v in box)):
                raise ValueError('box must contain four integer pixel coordinates')
            x, y, w, h = box
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x+w > dims[0] or y+h > dims[1]:
                raise ValueError('box must lie within source dimensions')
            if (len(opening) != 3 or any(isinstance(v, bool) or not isinstance(v, (int, float))
                                       or not math.isfinite(v) for v in opening)):
                raise ValueError('opening must contain three finite coordinates')
            a, b, plane = opening
            if not (x <= a < b <= x+w and y < plane < y+h):
                raise ValueError('opening must lie within the rim box')
            self.times.append(t)
            self.geometries.append((tuple(box), tuple(opening)))
        if not self.times or self.times[0] != 0:
            raise ValueError('calibration must begin at source time zero')

    def __call__(self, source_time: float):
        if not math.isfinite(source_time) or source_time < 0:
            raise ValueError('invalid source time')
        return self.geometries[bisect_right(self.times, source_time)-1]
