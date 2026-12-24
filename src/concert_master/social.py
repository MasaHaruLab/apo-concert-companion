"""Post a published concert article to X and LinkedIn, in English and in Chinese.

For each collection whose article reached the WeChat draft box
(``drafts/public-receipt.json``), ``cm social scan`` moves it one step at a time:

  waiting_for_publish   the account may not read WeChat's published list (errcode 48001), so
                        the owner says it: a WeChat link in one of the concert's discussions
                        dated on or after the draft, or `cm social published`; the link's
                        page title must be the article's.  Gives up after watch_days
  ready_for_review      [social].writer_command wrote
                        four posts and a preview next to the article
  waiting_for_credentials / posted
                        X: English then Chinese, linking only the concert's English page;
                        LinkedIn: English then Chinese, linking both the English page and
                        the WeChat article

Until ``auto_post`` is true every batch waits for ``cm social approve``.  Each post is
recorded the moment it exists and is never sent twice; a post whose outcome is unknown
(network error after sending) stops that platform until ``cm social mark`` settles it.
Missing credentials keep one platform waiting while the other goes out.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import html
import http.server
import json
import os
import re
import secrets as pysecrets
import shlex
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

import requests

from .archive import now_iso, read_json, write_json
from .config import Config

RECEIPT = "social-receipt.json"
ORDER = {"x": ("x_en", "x_zh"), "li": ("li_en", "li_zh")}
LABELS = {"x_en": "X · English", "x_zh": "X · 中文", "li_en": "LinkedIn · English", "li_zh": "LinkedIn · 中文"}
URL = re.compile(r"https?://[!-~]+")
X_LIMIT, LI_EN_LIMIT, LI_ZH_LIMIT = 280, 1200, 700
X_TWEETS = "https://api.x.com/2/tweets"
X_KEYS = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")
LI_POSTS = "https://api.linkedin.com/rest/posts"
LI_TOKEN = Path(os.environ.get("CM_LINKEDIN_TOKEN", Path.home() / ".config" / "concert-master" / "linkedin-token.json"))
LI_REDIRECT = os.environ.get("LINKEDIN_REDIRECT_URI", "http://127.0.0.1:8899/linkedin/callback")
LI_SCOPES = "openid profile w_member_social"
WRITER_ATTEMPTS = 3
LEARN_ATTEMPTS = 3


class PostRejected(RuntimeError):
    """The platform answered and created nothing: safe to try again on a later scan."""


# ---- checks shared with the post writer ---------------------------------
def x_length(text: str) -> int:
    """X's weighted count: each link is 23, CJK and other wide characters count 2."""
    def narrow(ch):
        n = ord(ch)
        return n <= 0x10FF or 0x2000 <= n <= 0x200D or 0x2010 <= n <= 0x201F or 0x2032 <= n <= 0x2037
    return 23 * len(URL.findall(text)) + sum(1 if narrow(ch) else 2 for ch in URL.sub("", text))


def problems(posts: dict, en_page: str, wechat_url: str) -> list[str]:
    found = []
    for key in LABELS:
        text = posts.get(key)
        if not isinstance(text, str) or not text.strip():
            found.append(f"{key} 缺失")
            continue
        if en_page not in text:
            found.append(f"{key} 没有英文页链接")
        if key.startswith("x_"):
            if wechat_url in text:
                found.append(f"{key} 不能放公众号链接")
            if x_length(text) > X_LIMIT:
                found.append(f"{key} 计数 {x_length(text)} 超过 {X_LIMIT}")
        else:
            if wechat_url not in text:
                found.append(f"{key} 没有公众号链接")
            if len(text) > (LI_EN_LIMIT if key == "li_en" else LI_ZH_LIMIT):
                found.append(f"{key} {len(text)} 字超过上限")
    return found


def read_preview(path: Path) -> dict:
    """The owner may edit the posts in the vault preview before approving them."""
    if not path.is_file():
        return {}
    posts, key, body = {}, None, []
    for line in path.read_text().splitlines() + ["## end"]:
        if line.startswith("## "):
            if key:
                posts[key] = "\n".join(body).strip()
            key = next((k for k, label in LABELS.items() if line[3:].startswith(label)), None)
            body = []
        elif key:
            body.append(line)
    return posts


# ---- X ---------------------------------------------------------------------
def oauth1_header(method: str, url: str, keys: dict, params: dict | None = None,
                  nonce: str | None = None, timestamp: str | None = None) -> str:
    """OAuth 1.0a user-context header (HMAC-SHA1); JSON bodies are not signed."""
    enc = lambda s: urllib.parse.quote(str(s), safe="~")
    oauth = {"oauth_consumer_key": keys["X_API_KEY"], "oauth_nonce": nonce or pysecrets.token_hex(16),
             "oauth_signature_method": "HMAC-SHA1", "oauth_timestamp": timestamp or str(int(time.time())),
             "oauth_token": keys["X_ACCESS_TOKEN"], "oauth_version": "1.0"}
    signed = sorted((enc(k), enc(v)) for k, v in {**(params or {}), **oauth}.items())
    base = "&".join([method.upper(), enc(url), enc("&".join(f"{k}={v}" for k, v in signed))])
    key = f"{enc(keys['X_API_SECRET'])}&{enc(keys['X_ACCESS_TOKEN_SECRET'])}"
    oauth["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{enc(k)}="{enc(v)}"' for k, v in sorted(oauth.items()))


def x_poster(keys: dict, client=requests):
    def post(key: str, text: str, link: str, title: str) -> dict:
        r = client.post(X_TWEETS, json={"text": text}, timeout=30,
                      headers={"Authorization": oauth1_header("POST", X_TWEETS, keys)})
        if r.status_code != 201:
            raise PostRejected(f"X {r.status_code}: {r.text[:300]}")
        tid = r.json()["data"]["id"]
        url = f"{X_TWEETS}/{tid}"
        try:
            got = client.get(url, timeout=30, headers={"Authorization": oauth1_header("GET", url, keys)})
            readback = got.status_code == 200 and (got.json().get("data") or {}).get("id") == tid
        except (requests.RequestException, ValueError):
            readback = False
        return {"id": tid, "url": f"https://x.com/i/web/status/{tid}", "readback": readback}
    return post


# ---- LinkedIn ------------------------------------------------------------------
def little_text(text: str) -> str:
    """LinkedIn commentary is 'little text': reserved characters must be escaped or the post is cut."""
    return re.sub(r"([\\|{}@\[\]()<>#*_~])", r"\\\1", text)


def li_poster(token: dict, version: str, client=requests):
    def post(key: str, text: str, link: str, title: str) -> dict:
        body = {"author": token["person_urn"], "commentary": little_text(text), "visibility": "PUBLIC",
                "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
                "content": {"article": {"source": link, "title": title}},
                "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
        r = client.post(LI_POSTS, json=body, timeout=30,
                      headers={"Authorization": f"Bearer {token['access_token']}", "LinkedIn-Version": version,
                               "X-Restli-Protocol-Version": "2.0.0"})
        if r.status_code != 201:
            raise PostRejected(f"LinkedIn {r.status_code}: {r.text[:300]}")
        urn = r.headers.get("x-restli-id")
        # Reading a post back needs r_member_social, which self-serve apps do not get:
        # the 201 and the returned post URN are the confirmation.
        return {"id": urn, "url": f"https://www.linkedin.com/feed/update/{urn}/" if urn else None,
                "readback": False, "confirmed_by": "201 x-restli-id" if urn else "201 without id"}
    return post


def posters(cfg: Config, now: dt.datetime, client=requests) -> dict:
    """A poster per platform, or the reason it has to wait.  Nothing here touches the network."""
    out = {}
    keys = {k: os.environ.get(k) for k in X_KEYS}
    out["x"] = x_poster(keys, client) if all(keys.values()) else "X 凭据未填：secrets.env 里的 " + " / ".join(X_KEYS)
    token = read_json(LI_TOKEN, None)
    if not token:
        out["li"] = "LinkedIn 未授权：运行 cm social linkedin-auth"
    elif dt.datetime.fromisoformat(token["expires_at"]) <= now:
        out["li"] = "LinkedIn 授权已过期：运行 cm social linkedin-auth"
    else:
        out["li"] = li_poster(token, str(cfg.section("social").get("linkedin_version", "202609")), client)
    return out


def linkedin_auth(cfg: Config) -> dict:
    """One-time member consent on this Mac; the token (about 60 days) stays outside the repo."""
    from .config import secret
    cid, csecret = secret("LINKEDIN_CLIENT_ID"), secret("LINKEDIN_CLIENT_SECRET")
    state, result = pysecrets.token_urlsafe(16), {}
    u = urllib.parse.urlparse(LI_REDIRECT)

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            result.update({k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()})
            self.send_response(200)
            self.end_headers()
            self.wfile.write("LinkedIn authorised. You can close this tab.".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer((u.hostname, u.port or 80), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    url = "https://www.linkedin.com/oauth/v2/authorization?" + urllib.parse.urlencode(
        {"response_type": "code", "client_id": cid, "redirect_uri": LI_REDIRECT, "state": state, "scope": LI_SCOPES})
    print(f"Opening browser for LinkedIn consent. If nothing opens, visit:\n{url}")
    webbrowser.open(url)
    for _ in range(300):
        if result:
            break
        time.sleep(1)
    srv.server_close()
    if result.get("state") != state or "code" not in result:
        raise RuntimeError(f"LinkedIn authorisation failed: {result}")
    r = requests.post("https://www.linkedin.com/oauth/v2/accessToken", timeout=30, data={
        "grant_type": "authorization_code", "code": result["code"], "redirect_uri": LI_REDIRECT,
        "client_id": cid, "client_secret": csecret})
    if r.status_code != 200:
        raise RuntimeError(f"LinkedIn code exchange failed {r.status_code}: {r.text[:300]}")
    got = r.json()
    me = requests.get("https://api.linkedin.com/v2/userinfo", timeout=30,
                      headers={"Authorization": f"Bearer {got['access_token']}"}).json()
    expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=int(got["expires_in"]))
    token = {"access_token": got["access_token"], "expires_at": expires.isoformat(timespec="seconds"),
             "person_urn": f"urn:li:person:{me['sub']}", "scope": got.get("scope", LI_SCOPES)}
    LI_TOKEN.parent.mkdir(parents=True, exist_ok=True)
    LI_TOKEN.write_text(json.dumps(token, indent=2))
    LI_TOKEN.chmod(0o600)
    return {"token": str(LI_TOKEN), "expires_at": token["expires_at"], "reminder": _expiry_reminder(cfg, expires)}


def _expiry_reminder(cfg: Config, expires: dt.datetime) -> str:
    from . import notify
    cal = cfg.section("reminders").get("macos_calendar_name") or "Calendar"
    at = (expires - dt.timedelta(days=7)).astimezone(cfg.tz).replace(hour=9, minute=0, second=0, tzinfo=None)
    try:
        notify.calendar_create(cal, {"title": "LinkedIn 授权一周后过期", "at": at,
                                     "body": "在 Mac 上运行 cm social linkedin-auth，重新授权一次。"})
        return at.isoformat(sep=" ", timespec="minutes")
    except Exception as error:  # noqa: BLE001 - the token is saved either way
        return f"calendar reminder not written: {error}"


# ---- the pipeline ----------------------------------------------------------------
def _command(template: str, values: dict, runner) -> dict:
    argv = [os.path.expanduser(part.format(**values)) for part in shlex.split(template)]
    done = runner(argv, capture_output=True, text=True, timeout=3600)
    lines = [line.strip() for line in (done.stdout or "").splitlines() if line.strip().startswith("{")]
    try:
        result = json.loads(lines[-1]) if lines else {}
    except ValueError:
        result = {}
    if done.returncode != 0 or "error" in result:
        raise RuntimeError(result.get("error") or f"exit {done.returncode}: {(done.stderr or '')[-300:]}")
    return result


def en_page(cfg: Config, concert_id: str) -> str:
    site = str(cfg.section("social").get("site_url", "")).rstrip("/")
    return f"{site}/?lang=en#/c/{concert_id}"


WECHAT_LINK = re.compile(r"https://mp\.weixin\.qq\.com/s[/?][!-~]+")
BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"


def page_title(url: str, client=requests) -> str | None:
    """The og:title of a public WeChat article, or None when the page cannot be read."""
    try:
        r = client.get(url, timeout=20, headers={"User-Agent": BROWSER})
    except requests.RequestException:
        return None
    found = re.search(r'<meta\s+property="og:title"\s+content="([^"]*)"', getattr(r, "text", "") or "")
    return html.unescape(found.group(1)).strip() if found and r.status_code == 200 else None


def link_problem(url: str, title: str, client=requests) -> str | None:
    if not WECHAT_LINK.fullmatch(url):
        return "不是公众号文章链接"
    got = page_title(url, client)
    return None if got in (None, title) else f"链接里的文章是《{got}》，不是《{title}》"


def discussion_links(cfg: Config, manifest: dict, since: str) -> list[str]:
    """WeChat links the owner pasted into these concerts' discussions on or after `since`, newest last."""
    from . import discussions
    from .archive import Archive
    archive, found = Archive(cfg), []
    for row in manifest.get("concerts") or []:
        try:
            merged = discussions.merge(archive.get(row["id"]))
        except Exception:  # noqa: BLE001 - a concert without discussions has no link
            continue
        for m in merged["messages"]:
            day = Path(m.source).name[:10]
            if m.role == "user" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) and day >= since:
                found += WECHAT_LINK.findall(m.text)
    return list(dict.fromkeys(found))


def bundles(cfg: Config) -> list[Path]:
    root = cfg.local_dir / "collections"
    return sorted(p for p in root.iterdir() if (p / "drafts" / "public-receipt.json").is_file()) if root.is_dir() else []


def _proposal_reminder(cfg: Config, proposal: str, now: dt.datetime) -> str:
    """A calendar note for the owner: a style-guide proposal is waiting for 采纳 / 不采纳."""
    from . import notify
    cal = cfg.section("reminders").get("macos_calendar_name") or "Calendar"
    at = (now.astimezone(cfg.tz) + dt.timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0, tzinfo=None)
    try:
        notify.calendar_create(cal, {"title": "文风修改草案等你决定", "at": at,
                                     "body": f"在草案末尾写「决定：采纳」或「决定：不采纳」，可先改正文：{proposal}"})
        return at.isoformat(sep=" ", timespec="minutes")
    except Exception as error:  # noqa: BLE001 - the proposal is there either way
        return f"calendar reminder not written: {error}"


def _new_receipt(cfg: Config, bundle: Path, public: dict, manifest: dict) -> dict:
    main = max(manifest.get("concerts") or [{}], key=lambda row: row.get("date", ""))
    return {"collection": bundle.name, "state": "waiting_for_publish", "title": public.get("title"),
            "article": public.get("article"), "concert_title": main.get("title"), "en_page": en_page(cfg, main.get("id", ""))}


def advance(cfg: Config, bundle: Path, runner=subprocess.run, ready: dict | None = None,
            now: dt.datetime | None = None, approve: bool = False) -> dict | None:
    """Move one collection as far as it can go now; every step is written before the next."""
    s = cfg.section("social")
    now = now or dt.datetime.now(dt.timezone.utc)
    public = read_json(bundle / "drafts" / "public-receipt.json", {})
    if public.get("state") != "sent_to_draft_box":
        return None
    path = bundle / "drafts" / RECEIPT
    manifest = read_json(bundle / "manifest.json", {})
    rec = read_json(path, None) or _new_receipt(cfg, bundle, public, manifest)
    if not rec.get("wechat_url"):
        # Every rewrite sends a new draft: until the owner publishes, follow the latest one.
        rec.update(article=public.get("article"), title=public.get("title"))
    save = lambda **changes: (rec.update(changes, updated_at=now_iso()), write_json(path, rec), rec)[-1]
    if rec["state"] in ("posted", "not_published"):
        return rec
    if not rec.get("wechat_url"):
        sent_at = dt.datetime.fromisoformat(public.get("at") or now.isoformat())
        if (now - sent_at).days > int(s.get("watch_days", 30)):
            return save(state="not_published")
        used = {other.get("wechat_url") for other in (read_json(b / "drafts" / RECEIPT, {}) for b in bundles(cfg))}
        for url in reversed(discussion_links(cfg, manifest, sent_at.date().isoformat())):
            if url not in used and not link_problem(url, rec["title"]):
                rec["wechat_url"] = url
                break
        else:
            return save(state="waiting_for_publish", checked_at=now_iso())
    learned = rec.get("learned") or {}
    if s.get("learn_command") and not learned.get("published") and learned.get("attempts", 0) < LEARN_ATTEMPTS:
        # What the owner changed before publishing becomes reference for the next article.
        try:
            got = _command(s["learn_command"], {"article": rec["article"], "wechat_url": rec["wechat_url"]}, runner)
            rec["learned"] = {k: got.get(k) for k in ("published", "lessons", "voice", "proposal", "archived")} | {"at": now_iso()}
            if got.get("proposal"):
                rec["learned"]["reminder"] = _proposal_reminder(cfg, got["proposal"], now)
        except Exception as error:  # noqa: BLE001 - posts do not wait for the lesson; retried on later scans
            rec["learned"] = {"error": str(error)[-300:], "attempts": learned.get("attempts", 0) + 1, "at": now_iso()}
        save()
    reviewed = bool(rec.get("posts"))  # approval covers only posts the owner could already see
    if not reviewed:
        if rec.get("writer_attempts", 0) >= WRITER_ATTEMPTS:
            return save(state="needs_attention", reason="post writer failed three times")
        try:
            published = (rec.get("learned") or {}).get("published")
            source = published if published and Path(published).is_file() else rec["article"]
            # The preview sits beside the AI draft, never in the 文风 folder the writer learns from.
            preview = Path(rec["article"]).parent / "社媒" / f"{Path(rec['article']).stem}.md"
            got = _command(s["writer_command"], {"article": source, "en_page": rec["en_page"],
                                                  "wechat_url": rec["wechat_url"], "preview": preview}, runner)
        except Exception as error:  # noqa: BLE001
            return save(state="writer_failed", writer_attempts=rec.get("writer_attempts", 0) + 1,
                        reason=str(error)[-300:])
        rec.update(posts=got["posts"], preview=got.get("preview"))
    if approve and reviewed and not rec.get("sent"):
        rec.update(posts={**rec["posts"], **read_preview(Path(rec.get("preview") or ""))}, approved=now_iso())
    if not (s.get("auto_post") or rec.get("approved")):
        return save(state="ready_for_review")
    issues = problems(rec["posts"], rec["en_page"], rec["wechat_url"])
    if issues:
        return save(state="needs_attention", reason="；".join(issues))
    ready = ready if ready is not None else posters(cfg, now)
    links = {"x_en": rec["en_page"], "x_zh": rec["en_page"], "li_en": rec["en_page"], "li_zh": rec["wechat_url"]}
    titles = {"li_en": f"{rec.get('concert_title') or ''} · research, listening guide and playlist".strip(" ·"),
              "li_zh": rec.get("published_title") or rec["title"]}
    sent, waiting = rec.setdefault("sent", {}), {}
    for platform, keys in ORDER.items():
        for key in keys:
            if (sent.get(key) or {}).get("state") == "posted":
                continue
            if (sent.get(key) or {}).get("state") == "unknown":
                break
            poster = ready[platform]
            if isinstance(poster, str):
                waiting[platform] = poster
                break
            try:
                sent[key] = {"state": "posted", "at": now_iso(),
                             **poster(key, rec["posts"][key], links[key], titles.get(key, rec["title"]))}
            except PostRejected as error:
                sent[key] = {"state": "rejected", "at": now_iso(), "reason": str(error)[-300:]}
            except Exception as error:  # noqa: BLE001 - it may exist: never resend on our own
                sent[key] = {"state": "unknown", "at": now_iso(), "reason": str(error)[-300:]}
            save()
            if sent[key]["state"] != "posted":
                break
    states = [(sent.get(key) or {}).get("state") for key in LABELS]
    if all(state == "posted" for state in states):
        return save(state="posted", waiting={})
    if "unknown" in states:
        return save(state="needs_attention", waiting=waiting, reason="a post may exist: check it, then cm social mark")
    return save(state="waiting_for_credentials" if waiting else "will_retry", waiting=waiting)


def scan(cfg: Config, runner=subprocess.run, ready: dict | None = None, now: dt.datetime | None = None) -> dict:
    if not cfg.section("social").get("enabled"):
        return {"state": "disabled"}
    results = [advance(cfg, bundle, runner, ready, now) for bundle in bundles(cfg)]
    out = {"state": "done", "collections": [{"collection": r["collection"], "state": r["state"]} for r in results if r]}
    if cfg.section("social").get("voice_command"):
        # The owner decides on a style-guide proposal by writing 采纳 / 不采纳 in it; place it if they have.
        try:
            out["voice"] = _command(cfg.section("social")["voice_command"], {}, runner)
        except Exception as error:  # noqa: BLE001 - tried again on the next scan
            out["voice"] = {"state": "failed", "error": str(error)[-300:]}
    return out


def published(cfg: Config, collection: str, url: str, client=requests, runner=subprocess.run, ready: dict | None = None) -> dict:
    """The owner says the article is out and gives its link; the posts are written next."""
    bundle = cfg.local_dir / "collections" / collection
    public = read_json(bundle / "drafts" / "public-receipt.json", {})
    if public.get("state") != "sent_to_draft_box":
        raise SystemExit(f"{collection} has no article in the draft box")
    path = bundle / "drafts" / RECEIPT
    rec = read_json(path, None) or _new_receipt(cfg, bundle, public, read_json(bundle / "manifest.json", {}))
    if rec.get("wechat_url"):
        raise SystemExit(f"{collection} already has its WeChat link: {rec['wechat_url']}")
    rec.update(article=public.get("article"), title=public.get("title"))  # the draft that was published
    if not WECHAT_LINK.fullmatch(url):
        raise SystemExit("不是公众号文章链接")
    # The owner may retitle the article before publishing: their link stands, the new title is kept.
    title = page_title(url, client)
    rec.update(wechat_url=url, updated_at=now_iso(), **({"published_title": title} if title and title != rec["title"] else {}))
    write_json(path, rec)
    return advance(cfg, bundle, runner, ready)


def mark(cfg: Config, collection: str, key: str, url: str | None) -> dict:
    """Settle a post whose outcome was unknown: it exists at URL, or it was never created."""
    path = cfg.local_dir / "collections" / collection / "drafts" / RECEIPT
    rec = read_json(path, None)
    if not rec or (rec.get("sent", {}).get(key) or {}).get("state") != "unknown":
        raise SystemExit(f"{collection} {key} has no unknown post to settle")
    rec["sent"][key] = {"state": "posted", "url": url, "readback": False, "confirmed_by": "owner", "at": now_iso()} \
        if url else {"state": "rejected", "reason": "owner confirmed it was not created", "at": now_iso()}
    rec["state"] = "will_retry"
    write_json(path, rec)
    return rec
