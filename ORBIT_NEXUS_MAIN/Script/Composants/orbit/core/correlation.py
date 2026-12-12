"""ENGINE 3.0: bounded temporal associations, never causal inference.

Input is the same privacy-filtered, ordered read snapshot as intelligence.
Each trace matches the nearest preceding trace (descending date/ID order) of each other qualified
source, within a fixed window. Counts are associations, not sessions.
"""
from dataclasses import dataclass, field

WINDOW_SECONDS = 120
MAX_EXAMPLES = 3
MAX_PAIRS = 30


@dataclass
class Associations:
    last: dict = field(default_factory=dict)
    pairs: dict = field(default_factory=dict)

    def observe(self, rid, stamp, evidence):
        sid = evidence.source_id
        if evidence.evidence_class not in ('O', 'D', 'I') or sid == 'other':
            return
        for other, (newer_id, newer_stamp, newer_class) in self.last.items():
            delta = newer_stamp - stamp
            if other == sid or not 0 <= delta <= WINDOW_SECONDS:
                continue
            key = tuple(sorted((sid, other)))
            group = self.pairs.setdefault(key, {'count': 0, 'examples': []})
            group['count'] += 1
            if len(group['examples']) < MAX_EXAMPLES:
                group['examples'].append({'older_id': rid, 'newer_id': newer_id,
                    'older_source': sid, 'newer_source': other,
                    'older_class': evidence.evidence_class, 'newer_class': newer_class,
                    'delta_seconds': delta})
        self.last[sid] = (rid, stamp, evidence.evidence_class)

    def report(self):
        return {'window_seconds': WINDOW_SECONDS, 'pair_types': len(self.pairs),
                'pairs': [{'sources': list(key), **group} for key, group in
                    sorted(self.pairs.items(), key=lambda item: (-item[1]['count'], item[0]))[:MAX_PAIRS]]}
