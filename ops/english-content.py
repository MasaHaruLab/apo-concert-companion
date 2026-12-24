"""Local English editing queue and release check. Never calls a model or publishes."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from concert_master import english


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["audit", "queue", "import", "fields", "import-fields"])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--packet", type=Path)
    args = parser.parse_args()
    if args.command == "fields":
        if not args.out:
            parser.error("fields requires --out")
        packet = english.field_packet(args.root)
        args.out.write_text(json.dumps(packet, ensure_ascii=False, indent=2) + "\n")
        print(f"Prepared {len(packet)} public field editing records")
    elif args.command == "import-fields":
        if not args.packet:
            parser.error("import-fields requires --packet")
        raw = json.loads(args.packet.read_text())
        sources = english.field_packet(args.root)
        if not isinstance(raw, dict) or not raw:
            parser.error("expected public field records")
        for key, row in raw.items():
            if key not in sources or not isinstance(row, dict) or row.get("source") != sources[key]["source"]:
                parser.error("unknown or stale public field")
            text = row.get("text")
            if not isinstance(text, str) or not text.strip() or __import__("re").search(r"[\u3400-\u9fff]", text):
                parser.error("public field needs complete English text")
            if english._tokens(row["source"]) != english._tokens(text):
                parser.error("field URL, citation or timestamp changed")
        destination = args.root / "content/en/fields.json"
        def merge(current):
            current.update({key: {"text": row["text"]} for key, row in raw.items()})
            return current
        english.update_json_locked(args.root, destination, merge)
        print(f"Imported {len(raw)} source-bound public fields")
    elif args.command == "queue":
        if not args.out:
            parser.error("queue requires --out")
        args.out.mkdir(parents=True, exist_ok=True)
        count = 0
        for path in sorted((args.root / "concerts").glob("[0-9][0-9][0-9][0-9]/*/concert.json")):
            files = {name: (path.parent / name).read_text() for name in english.PUBLIC_FILES if (path.parent / name).exists()}
            if not files:
                continue
            current = english.edition(args.root, path.parent.name, files)
            pending = {name: text for name, text in files.items() if name in current["missing"]}
            if pending:
                packet = english.packet(path.parent.name, pending)
                destination = args.out / f"{path.parent.name}.json"
                try:
                    existing = json.loads(destination.read_text()).get("files", {})
                except (FileNotFoundError, ValueError):
                    existing = {}
                try:
                    published = json.loads((args.root / "content/en" / f"{path.parent.name}.json").read_text()).get("files", {})
                except (FileNotFoundError, ValueError):
                    published = {}
                for name, document in packet["files"].items():
                    saved = {block.get("source_sha256"): block.get("text", "")
                             for block in [*published.get(name, {}).get("blocks", []),
                                           *existing.get(name, {}).get("blocks", [])] if isinstance(block, dict)}
                    for block in document["blocks"]:
                        block["text"] = saved.get(block["source_sha256"], "")
                destination.write_text(json.dumps(packet, ensure_ascii=False, indent=2) + "\n")
                count += 1
        print(f"Prepared {count} public-content editing packets")
    elif args.command == "import":
        if not args.packet:
            parser.error("import requires --packet")
        raw = json.loads(args.packet.read_text())
        ident = raw.get("concert_id", "")
        if not __import__("re").fullmatch(r"\d{4}-\d{2}-\d{2}-[a-z0-9-]+", ident):
            parser.error("invalid concert id")
        source = args.root / "concerts" / ident[:4] / ident
        records = raw.get("files", {})
        if not records or any(name not in english.PUBLIC_FILES for name in records):
            parser.error("only public reading documents can be imported")
        for name, record in records.items():
            errors = english.validate((source / name).read_text(), record)
            if errors:
                parser.error(f"{name}: {'; '.join(errors)}")
        destination = args.root / "content/en" / f"{ident}.json"
        def merge(current):
            current["concert_id"] = ident
            files = current.get("files")
            if not isinstance(files, dict):
                files = {}
                current["files"] = files
            # Source paragraphs belong in the working queue, not the stored edition.
            for name, record in records.items():
                files[name] = {"source_sha256": record["source_sha256"], "blocks": [
                    {"source_sha256": block["source_sha256"], "text": block["text"]} for block in record["blocks"]]}
            return current
        english.update_json_locked(args.root, destination, merge)
        print(f"Imported {len(records)} source-bound English documents for {ident}")
    else:
        report = english.audit(args.root)
        if args.out:
            args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(f"English: {report['ready']}/{report['documents']} public documents ready")
        return 0 if report["complete"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
