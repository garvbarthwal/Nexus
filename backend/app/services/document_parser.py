"""Bounded text extraction in a child process; no attachment code is executed."""
from io import BytesIO
import json
import sys
import xml.etree.ElementTree as ET
from zipfile import ZipFile


def extract(data: bytes, kind: str, limit: int) -> dict:
    truncated = False
    if kind == "txt":
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        text = data.decode(encoding)
        if "\x00" in text:
            return {"status": "invalid_file"}
    elif kind == "docx":
        with ZipFile(BytesIO(data)) as archive:
            entry = archive.getinfo("word/document.xml")
            if entry.file_size > 4_000_000:
                return {"status": "too_complex"}
            xml = archive.read(entry)
        if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
            return {"status": "invalid_file"}
        root = ET.fromstring(xml)
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        parts = []
        size = 0
        for paragraph in root.iter(ns + "p"):
            line = "".join(element.text or "" for element in paragraph.iter(ns + "t"))
            parts.append(line)
            size += len(line) + 1
            if size > limit:
                truncated = True
                break
        text = "\n".join(parts)
    elif kind == "pdf":
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            return {"status": "encrypted"}
        parts = []
        size = 0
        truncated = len(reader.pages) > 40
        for page in reader.pages[:40]:
            text = page.extract_text() or ""
            parts.append(text)
            size += len(text) + 1
            if size > limit:
                truncated = True
                break
        text = "\n".join(parts)
    else:
        return {"status": "unsupported"}
    text = text.replace("\x00", "").strip()
    if not text:
        return {"status": "no_text"}
    return {"status": "ready", "text": text[:limit], "truncated": truncated or len(text) > limit}


def main() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024, 256 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    except ImportError:
        pass
    try:
        result = extract(sys.stdin.buffer.read(20_000_001), sys.argv[1], int(sys.argv[2]))
    except Exception:
        result = {"status": "invalid_file"}
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
