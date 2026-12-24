"""One automatic recheck per partial stage; explicit human closure keeps the gap visible."""
from .archive import now_iso


def start_missing_recheck(c, request_id, confirmation_source_hash, programme_fingerprint, works):
    """Persist one explicit, resumable second pass before any catalogue call.

    The hash is private provenance only.  The public site receives named work
    outcomes after the pass has actually completed.
    """
    status = c.status
    existing = status.get("missing_recheck") or {}
    if existing.get("request_id") == request_id and any(
            existing.get(key) != value for key, value in
            (("confirmation_source_hash", confirmation_source_hash), ("programme_fingerprint", programme_fingerprint))):
        raise RuntimeError("missing recheck request witness changed; use a new request id")
    if existing.get("request_id") == request_id and existing.get("state") == "completed":
        return False
    if existing.get("request_id") != request_id:
        existing = {"request_id": request_id, "confirmation_source_hash": confirmation_source_hash,
                    "programme_fingerprint": programme_fingerprint,
                    "opened_at": now_iso(), "works": {}}
    existing.setdefault("works", {})
    for work in works:
        existing["works"].setdefault(work, {"state": "pending"})
    existing.update(state="running", updated_at=now_iso())
    status["missing_recheck"] = existing
    c.save_status(status)
    return True


def record_missing_recheck_work(c, work, **result):
    status = c.status
    item = status.get("missing_recheck")
    if not item:
        return
    row = item.setdefault("works", {}).setdefault(work, {})
    row.update(result, completed_at=now_iso())
    item["updated_at"] = now_iso()
    c.save_status(status)


def complete_missing_recheck(c):
    status = c.status
    item = status.get("missing_recheck")
    if not item:
        return
    item.update(state="completed", completed_at=now_iso())
    c.save_status(status)


def defer_missing_recheck(c, retry_at):
    status = c.status
    item = status.get("missing_recheck")
    if not item:
        return
    item.update(state="deferred", retry_at=retry_at, updated_at=now_iso())
    c.save_status(status)


def reopen_for_missing_recheck(c, names, request_id):
    """One explicit technical retry, without changing human-closed decisions."""
    status, changed = c.status, False
    for name in names:
        item = status.get("partial_reviews", {}).get(name)
        if not item or item.get("state") in ("closed_by_human", "accepted_by_human"):
            continue
        if item.get("state") == "pending" and item.get("request_id") == request_id:
            changed = True
            continue
        if item.get("state") == "awaiting_human":
            item.setdefault("history", []).append({key: value for key, value in item.items() if key != "history"})
            item.update(state="pending", attempts=0, reopened_at=now_iso(),
                        reason="explicit_missing_recheck", request_id=request_id)
            changed = True
    if changed:
        c.save_status(status)
    return [name for name in names if status.get("partial_reviews", {}).get(name, {}).get("request_id") == request_id
            and status["partial_reviews"][name].get("state") == "pending"]


def fail_missing_recheck(c, reason):
    status = c.status
    item = status.get("missing_recheck")
    if item:
        item.update(state="failed", error=reason[:300], updated_at=now_iso())
        c.save_status(status)


def observe(status, name, state):
    reviews = status.setdefault('partial_reviews', {})
    if state == 'partial':
        item = reviews.setdefault(name, {'state':'pending', 'attempts':0, 'opened_at':now_iso()})
        if item['state'] == 'reviewing':
            item.update(state='awaiting_human', reviewed_at=now_iso())
    elif state in ('done', 'skipped') and name in reviews:
        reviews[name].update(state='resolved', resolved_at=now_iso())


def begin(c, name):
    status = c.status
    observe(status, name, 'partial')
    item = status['partial_reviews'][name]
    if item['state'] in ('awaiting_human', 'closed_by_human', 'reviewing', 'programme_pending',
                         'accepted_by_human', 'api_pending'):
        return False
    item.update(state='reviewing', attempts=1, started_at=now_iso())
    c.save_status(status)
    return True


def pending(c):
    return [n for n, v in c.status.get('partial_reviews', {}).items()
            if c.stage(n)['state'] == 'partial' and v['state'] == 'pending']


def close(c, name, confirmation):
    if not confirmation or not confirmation.strip():
        raise ValueError('Give your own confirmation after checking by hand; a missing recording is never assumed')
    status = c.status
    item = status.get('partial_reviews', {}).get(name)
    if not item or item['state'] != 'awaiting_human' or c.stage(name)['state'] != 'partial':
        raise ValueError('Only a gap that was re-checked and is waiting for you can be closed')
    item.update(state='closed_by_human', closed_at=now_iso(), confirmation=confirmation.strip())
    c.save_status(status)


def accepted_by_human(c, name, provenance, *, stage_done=True, works=None):
    """Record an explicit discussion acceptance without fabricating a matcher pass.

    Provenance remains in the private archive status.  Public consumers receive
    only the accepted state and never the original discussion quote or path.
    """
    status = c.status
    review = status.setdefault('partial_reviews', {}).setdefault(name, {
        'state': 'pending', 'attempts': 0, 'opened_at': now_iso(),
    })
    review.setdefault('history', []).append({key: value for key, value in review.items() if key != 'history'})
    if stage_done:
        review.update(state='accepted_by_human', accepted_at=now_iso(), provenance=provenance,
                      **({'accepted_works': list(works)} if works else {}))
        status.setdefault('stages', {})[name] = {'state': 'done', 'at': now_iso(), 'accepted_by_human': True}
    else:
        # A subset confirmation protects its stated work but leaves the stage's
        # existing awaiting-human state visible for every unresolved gap.
        review.update(accepted_at=now_iso(), accepted_provenance=provenance,
                      **({'accepted_works': list(works)} if works else {}))
    c.save_status(status)


def unavailable_by_human(c, name, provenance, works):
    """The owner looked too and found nothing: the gap is cleared, the stage stays partial.

    The works stay listed as "not on the playlist" on the concert page; nothing
    pretends a recording was found.
    """
    status = c.status
    review = status.setdefault('partial_reviews', {}).setdefault(name, {
        'state': 'pending', 'attempts': 0, 'opened_at': now_iso(),
    })
    review.setdefault('history', []).append({key: value for key, value in review.items() if key != 'history'})
    review.update(state='closed_by_human', closed_at=now_iso(), provenance=provenance,
                  unavailable_works=list(works), confirmation='owner could not find these works either')
    stage = status.setdefault('stages', {}).setdefault(name, {})
    if stage.get('state') not in ('done', 'skipped'):
        stage.update(state='partial', at=now_iso())
    c.save_status(status)


def api_pending(c, name, provenance, *, http_status=None, retry_at=None, works=None):
    """Persist a human confirmation while separating an unread Spotify snapshot.

    The stage deliberately remains partial: an unavailable API must never be
    represented as a verified playlist.  The public projection can explain the
    distinction without exposing the private discussion provenance.
    """
    status = c.status
    review = status.setdefault('partial_reviews', {}).setdefault(name, {
        'state': 'pending', 'attempts': 0, 'opened_at': now_iso(),
    })
    review.setdefault('history', []).append({key: value for key, value in review.items() if key != 'history'})
    review.update(state='api_pending', accepted_at=now_iso(), provenance=provenance,
                  http_status=http_status, retry_at=retry_at,
                  **({'accepted_works': list(works)} if works else {}))
    status.setdefault('stages', {}).setdefault(name, {})['state'] = 'partial'
    status['stages'][name]['at'] = now_iso()
    c.save_status(status)


def public(c):
    return {name:{key:item.get(key) for key in ('state','attempts','reviewed_at','closed_at','accepted_at','http_status','retry_at') if key in item}
            for name,item in c.status.get('partial_reviews',{}).items()}


def is_terminal(c, name):
    state = c.stage(name)['state']
    return state in ('done', 'skipped') or (state == 'partial' and
        c.status.get('partial_reviews', {}).get(name, {}).get('state') == 'closed_by_human')


def reassess_for_policy(c, names, policy):
    """One traceable reassessment after an implemented matcher correction.

    This is technical recovery, never human closure or permission to erase a
    successful choice. The caller supplies only stages affected by that policy.
    """
    if not policy:
        return False
    status = c.status
    changed = False
    for name in names:
        item = status.get('partial_reviews', {}).get(name)
        if (status.get('stages', {}).get(name, {}).get('state') != 'partial'
                or not item or item.get('state') not in ('awaiting_human', 'programme_pending')
                or policy in item.get('reassessed_policies', [])):
            continue
        prior = {key: value for key, value in item.items() if key != 'history'}
        item.setdefault('history', []).append(prior)
        item['reassessed_policies'] = [*item.get('reassessed_policies', []), policy]
        item.update(state='pending', attempts=0, policy=policy, reopened_at=now_iso(),
                    reason='implemented_matcher_correction')
        changed = True
    if changed:
        c.save_status(status)
    return changed


def programme_pending(c, name, policy, confirmation_record):
    """Keep a known reference plan partial until the official programme appears.

    This is neither an automatic retry nor a human closure: the listener has
    already confirmed the pre-listening order, while the concert programme is
    still unpublished.
    """
    status = c.status
    item = status.get('partial_reviews', {}).get(name)
    if not item or item.get('state') == 'closed_by_human':
        return False
    if item.get('state') == 'programme_pending' and item.get('policy') == policy:
        return False
    prior = {key: value for key, value in item.items() if key != 'history'}
    item.setdefault('history', []).append(prior)
    policies = list(item.get('reassessed_policies', []))
    if policy not in policies:
        policies.append(policy)
    item.update(state='programme_pending', policy=policy, reason='programme_pending',
                confirmation_record=confirmation_record, reassessed_policies=policies,
                pending_at=now_iso())
    c.save_status(status)
    return True
