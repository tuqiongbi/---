"""Extract passages from an operator-approved supplemental corpus at build time."""
import hashlib
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import fitz

WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
ARTICLE = re.compile(r"^\s*(?:\*\*)?(第[零〇一二三四五六七八九十百千万0-9]+条|\d+(?:\.\d+)+)(?=\s|[、：:*.]|$)")

def blocks(path):
    suffix = path.suffix.lower()
    if suffix in (".md",".txt"):
        heading = ""
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("#"):
                heading = line.lstrip("# ").strip()
            elif line.strip():
                yield heading, line.strip(), None
    elif suffix == ".docx":
        with zipfile.ZipFile(path) as archive:
            body = ET.fromstring(archive.read("word/document.xml")).find(WORD+"body")
        for child in body:
            if child.tag == WORD+"p":
                yield "", "".join(node.text or "" for node in child.iter(WORD+"t")), None
            elif child.tag == WORD+"tbl":
                for row in child.findall(WORD+"tr"):
                    cells = ["".join(node.text or "" for node in cell.iter(WORD+"t")) for cell in row.findall(WORD+"tc")]
                    yield "表格", " ｜ ".join(cells), None
    else:
        with fitz.open(path) as doc:
            for page in doc:
                paragraphs = page.get_text("blocks",sort=True)
                content = [b[4].strip() for b in paragraphs if b[6]==0 and b[4].strip()]
                if not content:
                    raise ValueError(f"{path.name} 第 {page.number+1} 页无可检索文本，请先核查或 OCR")
                for paragraph in content:
                    yield "",paragraph,page.number+1

def read_corpus(directory):
    if not directory.is_dir():
        raise ValueError(f"规范目录不存在 {directory}")
    files=sorted(p for p in directory.rglob("*") if p.is_file() and not p.name.startswith("."))
    for path in files:
        if path.suffix.lower() not in {".md",".txt",".docx",".pdf"}:
            raise ValueError(f"暂不支持的规范文件 {path.name}")
        version=hashlib.sha256(path.read_bytes()).hexdigest()
        file=path.relative_to(directory).as_posix()
        emitted=False
        for index,(heading,text,page) in enumerate(blocks(path),1):
            if not text.strip():
                continue
            article=ARTICLE.match(text)
            locator=article.group(1) if article else heading
            for part,start in enumerate(range(0,len(text),700),1):
                ref=" · ".join(x for x in (f"第{page}页" if page else "",locator,f"段{index}",f"片{part}" if len(text)>700 else "") if x)
                emitted=True
                yield dict(file=file,ref=ref,text=text[start:start+700],version=version,kind="supplement")
        if not emitted:
            raise ValueError(f"规范无可检索内容 {file}")
