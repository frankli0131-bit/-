from pathlib import Path
import difflib
import hashlib
import html
import re
from html.parser import HTMLParser


PATHS = [
    Path("/Users/jiaxili/Documents/OA前端.html"),
    Path("docs/附件-OA实名通讯卡申请单-前端源码.html"),
]


class TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def decode_snapshot(path: Path) -> tuple[str, str]:
    raw = path.read_text(encoding="utf-8")
    parser = TextExtractor()
    parser.feed(raw)
    decoded = html.unescape("\n".join(parser.parts)).replace("\xa0", " ")
    return raw, decoded


texts = []
for path in PATHS:
    raw, decoded = decode_snapshot(path)
    texts.append(decoded)
    print(f"\nFILE {path}")
    print(
        "sha256",
        hashlib.sha256(raw.encode()).hexdigest(),
        "decoded_chars",
        len(decoded),
    )
    for key in [
        "formtitle",
        "tId",
        "curTemId",
        "formAppid",
        "formViewOperation",
        "moduleId",
        "workflowId",
        "processId",
        "subject",
        "archiveName",
        "archiveId",
        "temCanSupervise",
        "canTrackWorkFlow",
        "deadlineTemplate",
        "advanceRemind",
    ]:
        values = []
        patterns = [
            rf'<input[^>]+id="{re.escape(key)}"[^>]*value="([^"]*)"',
            rf'<input[^>]+name="{re.escape(key)}"[^>]*value="([^"]*)"',
            rf"""\b{re.escape(key)}\s*[:=]\s*["']([^"']*)""",
            rf"\b{re.escape(key)}=([^&\"\s]+)",
        ]
        for pattern in patterns:
            values.extend(re.findall(pattern, decoded, re.I))
        if values:
            print(key, sorted(set(values)))

    iframes = re.findall(r"<iframe\b[^>]*>", decoded, re.I)
    print("iframes", len(iframes))
    for iframe in iframes[:10]:
        print(iframe[:1000])

    for needle in [
        "燃气集团实名通讯卡申请单",
        "部门资料",
        "信息档案中心",
        "运营调度中心",
        "安全运营部",
        "workflowId",
        "nodeName",
        "发起者",
    ]:
        hits = [
            match.group(0)
            for match in re.finditer(
                rf".{{0,120}}{re.escape(needle)}.{{0,220}}", decoded, re.I
            )
        ]
        if hits:
            print("HIT", needle)
            for hit in hits[:8]:
                print(" ", re.sub(r"\s+", " ", hit)[:500])

new, old = texts
matcher = difflib.SequenceMatcher(None, new, old)
print("\nSIMILARITY", matcher.ratio())
print("NEW_ONLY_BLOCKS")
for tag, i1, i2, j1, j2 in matcher.get_opcodes():
    if tag in ("replace", "delete") and i2 - i1 > 20:
        print(tag, repr(new[i1:i2][:600]))
print("OLD_ONLY_BLOCKS")
for tag, i1, i2, j1, j2 in matcher.get_opcodes():
    if tag in ("replace", "insert") and j2 - j1 > 20:
        print(tag, repr(old[j1:j2][:600]))
