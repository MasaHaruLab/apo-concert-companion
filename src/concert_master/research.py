"""English manuscripts from research, with faithful Chinese editions for the public UI.

The *.en.md files are primary; the matching *.md files are Chinese translations.
Existing completed research is preserved by the resumable pipeline.

Concert content written into the archive (model + web):

  research.md         「音乐背景」: per work, five fixed sections, documentary-narration voice, sources at the end
  meta.json           one-line bilingual intro + short bios of conductor / soloists / talk speaker (hover cards)
  listening-guide.md  「聆听指南」: per work, time-stamped listening points tied to the chosen recording
  selection.md        「选版说明」: one narrative on why these recordings were chosen
"""
from __future__ import annotations

import json
import re

from .archive import Concert, read_json, write_json
from . import english
from .english_primary import write_pair
from .llm import LLM, extract_json

NO_HEDGING = """Writing discipline (must follow):
- Write for concert listeners, not as a paper or verification report. Do not add disclaimers, self-justification, or reminders to verify anything.
- Do not use labels such as Facts, Interpretation, or Uncertain. Where a view is disputed, state that naturally in one sentence.
- Include only claims you can support; omit uncertain material rather than disclaiming it.
- Use [n] markers at sentence ends for sources and collect them under the final heading "## Sources". Never cite Wikipedia or its copies; use signed programme notes, orchestra and publisher pages, archives and scholarship, and leave out what only Wikipedia says.
- Preserve the programme's names and work titles exactly when they are supplied."""

RESEARCH_PROMPT = """Write an English "Music background" guide for a classical concert. The reader is a serious listener who wants to be moved before the performance and understand the works more deeply. Search reliable sources (composer biographies and correspondence, score-publisher prefaces, authoritative criticism and comparative reviews, and orchestra or artist interviews). Use the {orchestra} site only to confirm performance facts.

音乐会：{title}，{date}，{series}
演出者：{artists}
演前讲座：{talk}
节目（按顺序，注意具体版本）：
{program}

Voice: a music documentary narrator: vivid, story-led and inviting, while remaining concrete and well sourced. Write directly in English.
Length: give each work substantial treatment (about 1,500 Chinese-character equivalent), suitable for progressive reading.

{rules}

Output Markdown in English. Use the following structure exactly so the page can fold sections:

## 1. <Composer> — <Work>
### The composer
(Who they were, and their life and creative period when they wrote this work.)
### Historical and creative context
(Why and for whom it was written; historical and personal setting; premiere and reception.)
### A story worth knowing
(An anecdote, premiere drama, or connection to other works or people.)
### Musical character and how to listen
(Themes, structure, orchestration, distinctive colours and listening landmarks; use movements, sections or rehearsal marks, never recording timestamps.)
### Its place in this concert
(The performers' relationship to the work or composer; without reliable material, the programme meaning of the work.)

(Repeat the structure for every work, incrementing the number.)

## Sources
A numbered list: title — URL

After the complete body, put a ```json code block on a new line for page metadata (not part of the prose):
{{"tagline_en": "<English guide line under 25 words>",
  "tagline_zh": "<a faithful Simplified-Chinese translation of tagline_en, with no added facts>",
  "people": [{{"name": "<English name matching the artists/speaker above>", "bio_en": "<English biography, 2-3 sentences>", "bio_zh": "<faithful Simplified-Chinese translation of bio_en, no added facts>"}}]}}
Include conductors, soloists, and pre-concert speakers only when supported by material. The English fields are canonical; the Chinese fields must translate those exact English fields faithfully and add no facts.
"""

GUIDE_PROMPT = """Write an English "Listening guide" from the selected recordings below: a timestamped list for a listener to follow while hearing them. Keep proper names and musical terms accurate. Only if a record below is itself labelled "Human-selected pre-listening album", say once and plainly that the album is a pre-listening choice whose match with the live programme is unconfirmed, and do not infer missing concert repertoire. If no record carries that label, write nothing about who chose the recordings, the live programme or film scores.

Write English prose only. Do not reproduce Chinese labels, titles, quotations, or punctuation from source records; use the supplied Roman-script concert and recording names.

Concert: {title} ({date})
Selected recordings (Spotify tracks and durations, in playlist order):
{recordings}

Music background (reference only):
{research}

{rules}

Output Markdown in this exact structure:

## 1. <Composer> — <Work>
<One sentence naming this edition: artists, label, year.>
- **Track 1 · 0:00** <what to hear: themes, orchestration, modulation or colour, specific enough to follow>
- **Track 1 · approx. 3:20** <...>
(Timestamps must match the edition above; use "approx." only for proportional movement estimates. Give 6–12 points per work.)

(Repeat for every work, incrementing the number.)
Output Markdown only.
"""

SELECTION_PROMPT = """Turn the selection record below into an English "Why these recordings" note: one coherent 300–500 word narrative. Explain why each recording was selected, what it helps the listener hear, and the trade-offs against alternatives. For a human-selected pre-listening album, say it was selected by the listener and distinguish it from the unverified live programme; never invent critic support or claim it is the complete film score. Name the critic or publication when citing a review. Do not use a list or self-disclaimers, and never mention evidence thresholds, ranking eligibility, verification status or further checks: present each choice and its trade-off to the listener. Write English prose only; never reproduce non-English source text.

Concert: {title} ({date})
Selection record:
{records}

Output the narrative only.
"""


def _program(d: dict) -> str:
    return "\n".join(f"{w['order']}. {w['composer']} — {w['work']}"
                     + (f"（中文：{w.get('composer_zh', '')}{w['work_zh']}）" if w.get("work_zh") else "")
                     + (f" (orch./arr. {w['orchestrator_or_arranger']})" if w.get("orchestrator_or_arranger") else "")
                     + f" [{w.get('version')}; {w.get('version_note') or ''}]" for w in d["program"])


CJK = "\u4e00-\u9fff\u3000-\u303f\uff00-\uffef"
PRIMARY_CJK = "\u3400-\u9fff"


def _english_only(text: str, llm: LLM, kind: str) -> str:
    """One bounded repair, preserving structure rather than deleting foreign text."""
    if not re.search(f"[{PRIMARY_CJK}]", text):
        return text
    repaired = llm.ask(
        "Rewrite this Markdown as English prose only. Preserve every URL, timestamp, citation, heading and list structure, and factual claim. Translate any non-English heading text and words faithfully; do not delete them or add facts. Output Markdown only.\n\n" + text,
        kind=f"{kind}_english_repair", research=False, want_json=False)
    def shape(value: str):
        return ([len(line) - len(line.lstrip('#')) for line in value.splitlines() if line.startswith("#")],
                [re.match(r"\s*(?:[-*+]|\d+\.)", line).group(0) for line in value.splitlines() if re.match(r"\s*(?:[-*+] |\d+\. )", line)],
                sorted(re.findall(r"\b\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?\b", value)))
    if not isinstance(repaired, str) or re.search(f"[{PRIMARY_CJK}]", repaired) or shape(repaired) != shape(text) or english._tokens(text) != english._tokens(repaired):
        raise ValueError("English corrective pass still contains non-English prose")
    return repaired


def cjk_punct(text: str) -> str:
    """Full-width punctuation next to Chinese text; Latin text, URLs and Markdown are left alone."""
    text = re.sub(rf"(?<=[{CJK}])\(([^()\n]*)\)", r"（\1）", text)
    text = re.sub(rf"\(([^()\n]*[{CJK}][^()\n]*)\)", r"（\1）", text)
    text = re.sub(rf'"([^"\n]*[{CJK}][^"\n]*)"', r"“\1”", text)
    text = re.sub(rf"(?<=[{CJK}]),\s?", "，", text)
    text = re.sub(rf",\s?(?=[{CJK}])", "，", text)
    text = re.sub(rf"(?<=[{CJK}]);\s?", "；", text)
    text = re.sub(rf"(?<=[{CJK}]):\s?(?!//)", "：", text)
    text = re.sub(rf"(?<=[{CJK}])\?", "？", text)
    text = re.sub(rf"(?<=[{CJK}])!", "！", text)
    return text


def punct_values(obj):
    """Apply cjk_punct to every string inside a JSON-like structure (never to the JSON text itself)."""
    if isinstance(obj, str):
        return cjk_punct(obj)
    if isinstance(obj, list):
        return [punct_values(x) for x in obj]
    if isinstance(obj, dict):
        return {k: punct_values(v) for k, v in obj.items()}
    return obj


def split_meta(text: str) -> tuple[str, dict | None]:
    """Separate the trailing ```json page-metadata block from the Markdown body."""
    idx = text.rfind("```json")
    if idx == -1:
        return text.strip(), None
    try:
        meta = extract_json(text[idx:])
    except Exception:  # noqa: BLE001 - body is still usable without the metadata
        return text[:idx].strip(), None
    return text[:idx].strip(), meta


def write_research(c: Concert, llm: LLM, orchestra: str = "orchestra's own") -> None:
    d = c.data
    talk = d.get("pre_concert_talk") or {}
    prompt = RESEARCH_PROMPT.format(
        orchestra=orchestra,
        title=d["title"], date=d["performances"][0]["date"], series=d.get("series"), rules=NO_HEDGING,
        artists="; ".join(f"{a['name']} ({a.get('role')})" for a in d.get("artists", [])),
        talk=json.dumps(talk, ensure_ascii=False) if talk else "未公布", program=_program(d))
    text = llm.ask(prompt, kind="research_notes", research=True, want_json=False)
    body, meta = split_meta(text)
    if "## Sources" not in body:
        raise RuntimeError("research notes came back without a Sources section; refusing to save")
    pair = write_pair(c, "research.md", body, llm)
    if meta:
        meta = punct_values(meta)
        meta["canonical_language"] = "en"
        write_json(c.path("meta.json"), meta)
    return {"research": pair}


def write_guide(c: Concert, llm: LLM) -> None:
    d = c.data
    rec = read_json(c.path("recordings.json"), {})
    lines, records = [], []
    for w in sorted(rec.get("works", []), key=lambda w: w["order"]):
        ch = w.get("chosen")
        if not ch:
            lines.append(f"- {w['spec'].get('work')}: no suitable Spotify edition")
            continue
        if ch.get("selection_source") == "user_specified_album":
            lines.append(f"- Human-selected pre-listening album (live-programme equivalence unconfirmed): {ch['album']['name']} ({ch['album'].get('release_date')})")
        else:
            lines.append(f"- {w['spec'].get('composer')} — {w['spec'].get('work')} | {ch['recording']} | album: {ch['album']['name']} ({ch['album'].get('release_date')})")
        for i, t in enumerate(ch["tracks"], 1):
            lines.append(f"    Track {i}: {t['name']} [{t['duration_ms'] // 60000}:{t['duration_ms'] // 1000 % 60:02d}]")
        alts = [x.get("candidate") for x in w.get("attempts", []) if x.get("status") != "pass"][:2]
        others = [f"{x.get('conductor')} / {', '.join(x.get('soloists') or [])}" for x in (w.get("candidates") or [])[1:3]]
        records.append({"work": f"{w['spec'].get('composer')} — {w['spec'].get('work')}", "chosen": ch["recording"],
                        "why": ch.get("why"), "sources": [s.get("title") for s in ch.get("sources", [])][:4],
                        "other_candidates": others, "rejected_on_spotify": alts,
                        "selection_source": ch.get("selection_source"),
                        "programme_equivalence": ch.get("programme_equivalence")})
    research_en = c.path("research.en.md")
    research = research_en.read_text()[:20000] if research_en.exists() else ""
    text = llm.ask(GUIDE_PROMPT.format(title=d["title"], date=d["performances"][0]["date"], recordings="\n".join(lines),
                                       research=research, rules=NO_HEDGING),
                   kind="listening_guide", research=True, want_json=False)
    text = _english_only(text, llm, "listening_guide")
    pairs = {"guide": write_pair(c, "listening-guide.md", text, llm)}
    if records:
        sel = llm.ask(SELECTION_PROMPT.format(title=d["title"], date=d["performances"][0]["date"],
                                              records=json.dumps(records, ensure_ascii=False, indent=1)),
                      kind="selection_note", research=True, want_json=False)
        pairs["selection"] = write_pair(c, "selection.md", _english_only(sel, llm, "selection_note"), llm)
    return pairs


def supplement_for_article(c: Concert, llm: LLM, gaps: list[str]) -> bool:
    """Research genuine writing gaps once per unchanged source; preserve original research and metadata."""
    import hashlib
    original = []
    for name in ("concert.json", "research.en.md", "research.md", "meta.json"):
        path = c.path(name)
        original.append({"name": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None})
    from .writing_lifecycle import fingerprint
    binding = fingerprint(c, include_supplement=False)
    receipt_path = c.path("article-research-receipt.json")
    if read_json(receipt_path, {}).get("binding") == binding:
        return False
    # First-time research uses the normal native pipeline, only when no prior research exists.
    if not c.path("research.md").exists() and not c.path("research.en.md").exists():
        result = write_research(c, llm)
        if result["research"].get("state") != "done":
            raise RuntimeError("research translation incomplete")
    else:
        context = "\n\n".join(p.read_text() for p in ([c.path("research.en.md"), c.path("research.md")] + sorted(c.dir.glob("article-research-*.en.md"))) if p.is_file())
        prompt = ("Research only these material gaps for a concert article. Write in English, cite reliable sources with [n] and a final ## Sources section. "
                  "Keep known programme identities exact; if evidence is unavailable say so rather than inventing. "
                  "Do not rewrite the existing research.\nConcert: " + json.dumps(c.data, ensure_ascii=False) +
                  "\nExisting research:\n" + context + "\nGaps:\n" + json.dumps(gaps, ensure_ascii=False))
        body = llm.ask(prompt, kind="article_research_supplement", research=True, want_json=False)
        if "## Sources" not in body:
            raise RuntimeError("research supplement missing sources")
        result = write_pair(c, f"article-research-{binding[:16]}.md", body, llm)
        if result.get("state") != "done":
            raise RuntimeError("research supplement translation incomplete")
    final_sources = []
    for name in ("concert.json", "research.en.md", "research.md", "meta.json"):
        path = c.path(name)
        final_sources.append({"name": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None})
    final_binding = fingerprint(c, include_supplement=False)
    write_json(receipt_path, {"binding": final_binding, "sources": original, "gaps": gaps})
    return True
