"""Rebuild the checked-in clause index after a source document changes."""
import argparse
import json
import os
import tempfile
from import_passages import read_corpus
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import fitz

ROOT = Path(__file__).resolve().parents[1]
docs = ROOT / "题目材料/知识库"
rows = []
def add(file, ref, body):
    rows.append(dict(file=file.name, ref=ref, text=body.strip()))

md, word, pdf = [docs/name for name in ['01-江川市建设工程施工现场安全文明施工管理规定.md', '02-江川市建设工程施工现场安全隐患分级与整改期限规定.docx', '03-江川建工集团施工现场安全管理补充规定.pdf']]
for ref, body in re.findall(r"\*\*([\d.]+)\*\* (.+)", md.read_text()):
    add(md, ref, body)
ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
with zipfile.ZipFile(word) as archive:
    body = ET.fromstring(archive.read("word/document.xml")).find("w:body", ns)
def words(node):
    return "".join(t.text or "" for t in node.findall(".//w:t", ns))
tables = 0
for node in body:
    if node.tag.endswith("}tbl"):
        tables += 1
        for row in node.findall("w:tr", ns)[1:]:
            cells = [words(c) for c in row.findall("w:tc", ns)]
            add(word, f"表{tables}·{cells[0]}", " ｜ ".join(cells))
    elif node.tag.endswith("}p"):
        line = words(node)
        m = re.match(r"(第.+?条)\s*(.*)", line)
        if m:
            add(word, *m.groups())
        elif re.match(r"\d+[.、]", line) and rows[-1]["file"] == word.name:
            rows[-1]["text"] += " " + line
with fitz.open(pdf) as doc:
    source = "".join(p.get_text() for p in doc).replace("\n", "")
for m in re.finditer(r"(第[一二三四五六七八九十]+条)\s*(.*?)(?=第[一二三四五六七八九十]+条|$)", source):
    add(pdf, *m.groups())
assert tables == 2 and len([r for r in rows if r['file']==pdf.name]) == 10
parser=argparse.ArgumentParser(description="重建条款索引，可加入已批准共享的补充规范。")
parser.add_argument("--extra-dir",type=Path)
parser.add_argument("--output",type=Path,default=ROOT/"data/clauses.json")
args=parser.parse_args()
if args.extra_dir:
    rows.extend(read_corpus(args.extra_dir))
with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=args.output.parent,delete=False) as stream:
    json.dump(rows,stream,ensure_ascii=False,indent=2)
os.replace(stream.name,args.output)
print(f"已索引 {len(rows)} 个条款片段。")
