"""Manual detector: timestamps from a CSV or JSON file. The always-works baseline.

This is also the scorekeeper-sync integration point (research: Glory League model) — any
stat app or scorebook that yields event times feeds this detector.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from hoopclips.detectors import DetectorError
from hoopclips.events import CandidateEvent, parse_timecode


class ManualDetector:
    name = "manual"

    def detect(self, video: Path, **options) -> list[CandidateEvent]:
        timestamps = options.get("timestamps")
        if not timestamps:
            raise DetectorError("manual detector requires --timestamps <file.csv|file.json>")
        path = Path(timestamps)
        if not path.exists():
            raise DetectorError(f"timestamps file not found: {path}")
        events = self._from_json(path) if path.suffix.lower() == ".json" else self._from_csv(path)
        start, end = options.get("start"), options.get("end")
        if start is not None:
            events = [e for e in events if e.t >= float(start)]
        if end is not None:
            events = [e for e in events if e.t <= float(end)]
        return events

    def _from_csv(self, path: Path) -> list[CandidateEvent]:
        """Columns: time, note, [player]. A 3rd column is an *exact* player attribution
        (jersey number, name, color) carried straight from the scorekeeper/scorebook —
        wired to clip→player association without any CV guess."""
        events: list[CandidateEvent] = []
        with path.open(newline="") as handle:
            for row in csv.reader(handle):
                if not row or not row[0].strip() or row[0].lstrip().startswith("#"):
                    continue
                try:
                    t = parse_timecode(row[0])
                except ValueError:
                    continue  # header row or stray text
                note = row[1].strip() if len(row) > 1 else ""
                player = row[2].strip() if len(row) > 2 else ""
                events.append(CandidateEvent(t=t, source=self.name, note=note, player=player))
        return events

    def _from_json(self, path: Path) -> list[CandidateEvent]:
        data = json.loads(path.read_text())
        items = data.get("events", data) if isinstance(data, dict) else data
        events: list[CandidateEvent] = []
        for item in items:
            if isinstance(item, (int, float)):
                events.append(CandidateEvent(t=float(item), source=self.name))
            elif isinstance(item, dict) and "t" in item:
                events.append(
                    CandidateEvent(
                        t=float(item["t"]),
                        label=item.get("label", "made_basket"),
                        confidence=float(item.get("confidence", 1.0)),
                        source=self.name,
                        note=item.get("note", ""),
                        player=str(item.get("player", "")),
                    )
                )
            else:
                raise DetectorError(f"unrecognized event entry in {path}: {item!r}")
        return events
