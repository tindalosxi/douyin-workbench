"""Minimal XLSX writer (standard library only, inline strings, no sharedStrings)."""
import io
import zipfile
from xml.sax.saxutils import escape

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _col(n):
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def _cell(ref, value):
    if isinstance(value, bool):
        value = str(value)
    if isinstance(value, (int, float)):
        return '<c r="%s"><v>%s</v></c>' % (ref, value)
    text = escape(str(value if value is not None else ""))
    return '<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, text)


def build(headers, rows, sheet_name="Sheet1"):
    out = io.BytesIO()
    parts = {}
    parts["[Content_Types].xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>')
    parts["_rels/.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>')
    parts["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="%s" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="%s" sheetId="1" r:id="rId1"/></sheets></workbook>'
        % (NS, escape(sheet_name)[:28] or "Sheet1"))
    parts["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>')
    parts["xl/styles.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="%s">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>' % NS)
    body = []
    body.append('<row r="1">' + "".join(
        _cell(_col(i + 1) + "1", h) for i, h in enumerate(headers)) + '</row>')
    for ri, row in enumerate(rows, 2):
        cells = []
        for ci, val in enumerate(row):
            if ci > 60:
                break
            cells.append(_cell(_col(ci + 1) + str(ri), val))
        body.append('<row r="%d">%s</row>' % (ri, "".join(cells)))
    parts["xl/worksheets/sheet1.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="%s"><sheetData>%s</sheetData></worksheet>' % (NS, "".join(body)))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(name, content.encode("utf-8"))
    return out.getvalue()


def posts_xlsx(posts, breakdowns=None):
    headers = ["标题", "链接", "类型", "发布时间", "播放", "点赞", "评论", "收藏", "分享", "时长(秒)", "口播稿"]
    rows = [[p.get("title", ""), p.get("url", ""),
             "视频" if p.get("content_type") == "video" else "图文",
             (p.get("publish_at") or "")[:10], p.get("plays", 0), p.get("likes", 0),
             p.get("comments", 0), p.get("collects", 0), p.get("shares", 0),
             p.get("duration", 0), p.get("transcript", "")] for p in posts]
    if breakdowns:
        fields = [("ref", "报告编号"), ("hook", "开场类型"), ("structure", "脚本结构"),
                  ("quote", "口播证据"), ("analysis", "AI 逐条拆解"), ("reuse", "复用建议")]
        headers.extend(label for _, label in fields)
        for post, row in zip(posts, rows):
            breakdown = breakdowns.get(post.get("id"), {})
            row.extend(breakdown.get(key, "") for key, _ in fields)
    return build(headers, rows)


def shots_xlsx(shots):
    columns = [
        ("镜号", "idx"), ("起点（秒）", "start"), ("终点（秒）", "end"),
        ("时长（秒）", "duration"), ("截图路径", "frame"), ("口播参考", "subtitle"),
        ("镜头语言", "ai_language"), ("画面描述", "ai_visual"), ("画面文案", "ai_text"),
        ("本镜作用", "ai_role"), ("翻拍建议", "ai_reshoot"),
        ("亮度", "brightness"), ("对比度", "contrast"), ("帧差", "delta"),
    ]
    return build([title for title, _ in columns],
                 ([shot.get(key) for _, key in columns] for shot in shots), "分镜")
