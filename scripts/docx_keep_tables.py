"""Keep every table of a .docx on one page (rows can't split, each row kept with the next),
and give the CUDA C table (the one with 'Images per second') roomier columns."""
import re, sys, zipfile

src, dst = sys.argv[1], sys.argv[2]
zin = zipfile.ZipFile(src)
xml = zin.read("word/document.xml").decode()

def fix_table(m):
    t = m.group(0)
    rows = re.findall(r"<w:tr[ >].*?</w:tr>", t, flags=re.S)
    for n, row in enumerate(rows):
        last = n == len(rows) - 1
        new = row
        # row may not break across pages
        if "<w:trPr>" in new:
            if "<w:cantSplit/>" not in new:
                new = new.replace("<w:trPr>", "<w:trPr><w:cantSplit/>", 1)
        elif "<w:trPr/>" in new:
            new = new.replace("<w:trPr/>", "<w:trPr><w:cantSplit/></w:trPr>", 1)
        else:
            new = re.sub(r"^(<w:tr[^>]*>)", r"\1<w:trPr><w:cantSplit/></w:trPr>", new, count=1)
        if not last:  # keep this row with the next one -> whole table moves together
            new = new.replace("<w:pPr></w:pPr>", "<w:pPr><w:keepNext/></w:pPr>")
            new = new.replace("<w:pPr/>", "<w:pPr><w:keepNext/></w:pPr>")
            new = re.sub(r"<w:pPr>(?!<w:keepNext/>)", "<w:pPr><w:keepNext/>", new)
            new = re.sub(r"<w:p>(?!<w:pPr)", "<w:p><w:pPr><w:keepNext/></w:pPr>", new)
        t = t.replace(row, new, 1)
    if "Images per second" in t:
        grid = [int(x) for x in re.findall(r'<w:gridCol w:w="(\d+)"/>', t)]
        total = sum(grid)
        share = [0.23, 0.21, 0.14, 0.15, 0.12, 0.15]
        w = [int(total * s) for s in share]
        w[-1] += total - sum(w)
        old = re.findall(r'<w:gridCol w:w="\d+"/>', t)
        for o, nw in zip(old, w):
            t = t.replace(o, f'<w:gridCol w:w="{nw}"/>', 1)
        for row in re.findall(r"<w:tr[ >].*?</w:tr>", t, flags=re.S):
            cells = re.findall(r'<w:tcW w:w="\d+" w:type="dxa"/>', row)
            new = row
            for c, nw in zip(cells, w):
                new = new.replace(c, f'<w:tcW w:w="{nw}" w:type="dxa"/>', 1)
            t = t.replace(row, new, 1)
        print("CUDA C table columns:", grid, "->", w)
    return t

xml2, n = re.subn(r"<w:tbl>.*?</w:tbl>", fix_table, xml, flags=re.S)
print("tables fixed:", n)
# keep the paragraph right before each table with it (the sentence that introduces it)
xml2 = re.sub(r"<w:p>(<w:pPr>)?((?:(?!<w:p>).)*?</w:p>)(<w:tbl>)",
              lambda m: "<w:p><w:pPr><w:keepNext/>" + (m.group(2) if m.group(1) else "</w:pPr>" + m.group(2)) + m.group(3),
              xml2, flags=re.S)
zout = zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED)
for item in zin.infolist():
    data = xml2.encode() if item.filename == "word/document.xml" else zin.read(item.filename)
    zout.writestr(item, data)
zout.close()
