"""Private, source-based inventory for the existing concert writing workflow.

Presence describes what can be read, never whether a conversation is finished.
"""
from __future__ import annotations


def inventory(*, files: dict, discussion: dict, exclusions: list) -> dict:
    excluded = {row.get('source') for row in exclusions}
    sources = [row.get('path') for row in discussion.get('sources', [])
               if row.get('path') and row['path'].split('/')[-1] not in excluded]
    research = [name for name in files if name in ('research.md', 'research.en.md') or name.startswith('article-research-')]
    guides = [name for name in ('listening-guide.md', 'listening-guide.en.md') if name in files]
    # Discussion files do not carry a reliable turn timestamp. Never derive the
    # actual conversation phase from an archive filename or file modification time.
    return {
        'research': {'state': 'available' if research else 'missing', 'sources': research, 'programme_coverage': 'not_assessed'},
        'guide': {'state': 'available' if guides else 'missing', 'sources': guides},
        'people_meta': {'state': 'available' if 'meta.json' in files else 'missing'},
        'pre_concert_discussion': {'state': 'timing_unknown' if sources else 'missing'},
        'post_concert_discussion': {'state': 'timing_unknown' if sources else 'missing'},
        'discussion_sources': sources,
        'discussion_depth': 'not_assessed',
    }


def fingerprint(concert, *, include_supplement: bool = True) -> str:
    """Bind a decision to all writing inputs without exposing their contents or hashes."""
    import hashlib
    from . import discussions
    digest = hashlib.sha256()
    paths = [concert.path('concert.json'), concert.path('research.md'), concert.path('research.en.md'),
             concert.path('listening-guide.md'), concert.path('listening-guide.en.md'), concert.path('meta.json'),
             concert.path('article-research-supplement.md'), concert.path('article-research-supplement.en.md')]
    if include_supplement:
        paths += [p for p in concert.dir.glob("article-research-*.md") if p.is_file()]
    else:
        paths = [p for p in paths if not p.name.startswith("article-research-")]
    paths += [source.path for source in discussions.sources(concert, include_linked=True)]
    for path in sorted(set(paths), key=lambda item: str(item)):
        if path.is_file():
            digest.update(str(path.relative_to(concert.dir.parents[2])).encode())
            digest.update(b'\0')
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
