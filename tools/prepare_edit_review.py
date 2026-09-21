"""Create private timestamped contact sheets; never promote edits to shot labels."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import subprocess
import tempfile

from hoopclips.ffmpeg import ffmpeg_path, probe_dimensions


def review_rows(examples: dict, step: float = .5) -> list[dict]:
    if not math.isfinite(step) or step <= 0:
        raise ValueError('step must be finite and positive')
    rows = []
    for example in examples['examples']:
        if not example['use_for_boundary_training']:
            continue
        if not math.isfinite(example['playback_speed']) or abs(example['playback_speed'] - 1) > .0001:
            raise ValueError('retimed examples cannot be semantic review targets')
        start, end = example['start_s'], example['end_s']
        if not all(math.isfinite(t) for t in (start, end)) or start < 0 or end <= start:
            raise ValueError('invalid source interval')
        rows.append({
            'id': example['id'], 'edit_index': example['edit_index'],
            'source_id': example['source_id'], 'start_s': start, 'end_s': end,
            'sample_times_s': [start + i * step for i in range(math.ceil((end-start)/step))
                               if i == 0 or start + i * step < end - min(1e-9, step * 1e-6)],
            'review_status': 'pending', 'annotation_origin': 'ai_proposal',
            'action': None, 'outcome': 'unknown', 'basket_time_bracket_s': None,
            'player_description': None, 'trusted_player': None,
            'eligible_for_semantic_training': False,
        })
    return rows


def prepare(examples: dict, out: Path, step: float = .5, crop: tuple[int, int, int, int] | None = None):
    from PIL import Image, ImageDraw  # Optional review-tool dependency, not runtime.
    rows = review_rows(examples, step)
    sources = {s['id']: s for s in examples['sources']}
    if crop is not None and (len(crop) != 4 or any(isinstance(v, bool) or not isinstance(v, int) for v in crop)
                             or min(crop[:2]) < 0 or min(crop[2:]) <= 0):
        raise ValueError('crop must be nonnegative x,y and positive integer width,height')
    checked = set()
    for row in rows:
        source = sources[row['source_id']]
        if Path(source['path']).stat().st_size != source['size_bytes']:
            raise ValueError('source size changed')
        if crop is not None and row['source_id'] not in checked:
            width, height = probe_dimensions(Path(source['path']))
            if crop[0]+crop[2] > width or crop[1]+crop[3] > height:
                raise ValueError('crop extends outside source frame')
            checked.add(row['source_id'])
    crop_filter = f'crop={crop[2]}:{crop[3]}:{crop[0]}:{crop[1]},' if crop else ''
    video_filter = crop_filter + 'scale=480:270:force_original_aspect_ratio=decrease,pad=480:270:(ow-iw)/2:(oh-ih)/2'
    out.mkdir(parents=True, exist_ok=False)
    for row in rows:
        sheet = Image.new('RGB', (4 * 480, math.ceil(len(row['sample_times_s']) / 4) * 292), '#181818')
        draw = ImageDraw.Draw(sheet)
        with tempfile.TemporaryDirectory(prefix='hoop-review-') as scratch:
            for index, timestamp in enumerate(row['sample_times_s']):
                # A missing decoded frame must fail, never reuse a previous JPEG.
                frame = Path(scratch) / f'frame-{index}.jpg'
                subprocess.run([ffmpeg_path(), '-hide_banner', '-loglevel', 'error', '-y',
                                '-ss', str(timestamp), '-i', sources[row['source_id']]['path'],
                                '-frames:v', '1', '-vf', video_filter, str(frame)], check=True)
                x, y = (index % 4) * 480, (index // 4) * 292
                with Image.open(frame) as picture:
                    sheet.paste(picture, (x, y))
                draw.text((x+5, y+273), f"Edit {row['edit_index']:02d} | source {timestamp:.3f}s", fill='white')
        row['contact_sheet'] = f"edit-{row['edit_index']:02d}.jpg"
        sheet.save(out / row['contact_sheet'], quality=90)
        print(row['contact_sheet'], flush=True)
    manifest = {'schema_version': 1, 'game_id': examples['game_id'],
                'timebase': 'original_source_seconds', 'sampling_step_s': step,
                'crop_xywh': crop,
                'note': 'Sampled frames are review aids, not exact basket timestamps or human labels.',
                'annotations': rows}
    (out / 'annotations.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--examples', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--step', type=float, default=.5)
    parser.add_argument('--crop', type=int, nargs=4, metavar=('X', 'Y', 'WIDTH', 'HEIGHT'))
    args = parser.parse_args()
    prepare(json.loads(args.examples.read_text()), args.out, args.step, tuple(args.crop) if args.crop else None)
