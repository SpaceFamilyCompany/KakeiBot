"""帳票（Document）を PDF・Excel・確認用PNG に書き出す。

3つとも同じ並び（表題→宛名と発行者→合計金額→明細表→小計→備考）にして、
画面で確認した内容とファイルの中身がずれないようにする。
"""

from __future__ import annotations

import io
from pathlib import Path

from .ledger import Document, jdate, yen

FONT_PATH = Path(__file__).parent / "fonts" / "ipaexg.ttf"
FONT_NAME = "IPAexGothic"


def _issuer_lines(doc: Document) -> list[str]:
    iss = doc.issuer
    lines = [str(iss.get("name") or "")]
    for key, label in (("address", ""), ("tel", "TEL ")):
        if iss.get(key):
            lines.append(f"{label}{iss[key]}")
    if doc.kind in ("invoice", "statement") and iss.get("registration_number"):
        lines.append(f"登録番号 {iss['registration_number']}")
    return [l for l in lines if l]


def _info_lines(doc: Document) -> list[tuple[str, str]]:
    return [("発行日", jdate(doc.issue_date)), *doc.info] if doc.info else \
           [("発行日", jdate(doc.issue_date)),
            ("対象期間", f"{jdate(doc.period[0])} 〜 {jdate(doc.period[1])}")]


# ────────────────────────────────────────────
# PDF
# ────────────────────────────────────────────

def to_pdf(doc: Document) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer, Table,
                                    TableStyle)

    if FONT_NAME not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT_NAME, str(FONT_PATH)))

    def st(size, align=0, leading=None, bold=False):
        # wordWrap="CJK" で句読点が行頭に来ないように折り返す
        return ParagraphStyle("s", fontName=FONT_NAME, fontSize=size, wordWrap="CJK",
                              leading=leading or size * 1.45, alignment=align)

    buf = io.BytesIO()
    margin = 18 * mm
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=margin, rightMargin=margin,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=doc.title, author=str(doc.issuer.get("name") or ""))
    width = A4[0] - margin * 2 - 12   # フレームの内側余白（左右6pt）を引く
    story = [Paragraph(doc.title, st(20, 1)), Spacer(1, 8 * mm)]

    # 宛名（左）と 発行日・発行者（右）
    name = Table([[Paragraph(f"{doc.recipient}　{doc.recipient_suffix}", st(14))]],
                 colWidths=[width * 0.52])
    name.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), 0.8, colors.black),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    left = [name, Spacer(1, 4 * mm), Paragraph(doc.lead, st(9.5))]
    right = [Paragraph(f"{k}：{v}", st(9, 2)) for k, v in _info_lines(doc)]
    right += [Spacer(1, 3 * mm)] + [Paragraph(l, st(9, 2)) for l in _issuer_lines(doc)]
    head = Table([[left, right]], colWidths=[width * 0.55, width * 0.45])
    head.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    story += [head, Spacer(1, 7 * mm)]

    # 合計金額
    total = Table([[Paragraph(doc.total_label, st(12)), Paragraph(yen(doc.total), st(18, 2))]],
                  colWidths=[width * 0.35, width * 0.35], hAlign="LEFT")
    total.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.2, colors.black),
        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#EEF1F5")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story += [total, Spacer(1, 7 * mm)]

    # 明細表
    al = {"left": 0, "center": 1, "right": 2}
    header = [Paragraph(c.name, st(9.5, 1)) for c in doc.columns]
    body = [[Paragraph(_pdf_cell(v, width * c.width - 12), st(9.5, al[c.align]))
             for v, c in zip(r, doc.columns)]
            for r in doc.rows] or [[Paragraph("対象期間に清掃の記録がありません", st(9.5))]
                                   + [""] * (len(doc.columns) - 1)]
    table = Table([header] + body, colWidths=[width * c.width for c in doc.columns],
                  repeatRows=1)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9AA3AF")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E3E8EF")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    style += [("BACKGROUND", (0, i), (-1, i), colors.HexColor("#F7F9FB"))
              for i in range(2, len(body) + 1, 2)]
    if not doc.rows:
        style.append(("SPAN", (0, 1), (-1, 1)))
    table.setStyle(TableStyle(style))
    story += [table, Spacer(1, 4 * mm)]

    # 小計・税・合計
    summ = Table([[Paragraph(k, st(9.5)), Paragraph(v, st(9.5, 2))] for k, v in doc.summary],
                 colWidths=[width * 0.28, width * 0.22], hAlign="RIGHT")
    summ.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#9AA3AF")),
        ("LINEBELOW", (0, -1), (-1, -1), 1.0, colors.black),
    ]))
    story += [summ]

    if doc.notes:
        story += [Spacer(1, 8 * mm), Paragraph("備考", st(10))]
        story += [Paragraph(n, st(9)) for n in doc.notes]

    pdf.build(story)
    return buf.getvalue()


# ────────────────────────────────────────────
# Excel
# ────────────────────────────────────────────

def to_xlsx(doc: Document) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = doc.title[:31]
    ncol = len(doc.columns)
    font = "IPAexゴシック"
    thin = Side(style="thin", color="9AA3AF")
    grid = Border(left=thin, right=thin, top=thin, bottom=thin)
    al = {"left": "left", "center": "center", "right": "right"}

    for i, c in enumerate(doc.columns, 1):
        ws.column_dimensions[get_column_letter(i)].width = max(10, round(c.width * 90))

    def put(r, c, v, size=10.5, bold=False, align="left", fmt=None, wrap=True):
        # 見出しまわりは折り返さず、隣の空きセルへはみ出させる（列幅が狭くても崩れない）
        cell = ws.cell(row=r, column=c, value=v)
        cell.font = Font(name=font, size=size, bold=bold)
        cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=wrap)
        if fmt:
            cell.number_format = fmt
        return cell

    r = 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncol)
    put(r, 1, doc.title, 18, True, "center")
    ws.row_dimensions[r].height = 30
    r += 2
    put(r, 1, f"{doc.recipient}　{doc.recipient_suffix}", 13, True, wrap=False)
    ws.cell(row=r, column=1).border = Border(bottom=Side("thin"))
    for k, v in _info_lines(doc):
        put(r, ncol, f"{k}：{v}", 9.5, align="right", wrap=False); r += 1
    for line in _issuer_lines(doc):
        put(r, ncol, line, 9.5, align="right", wrap=False); r += 1
    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncol)
    put(r, 1, doc.lead, 10); r += 2

    put(r, 1, doc.total_label, 12, True, wrap=False)
    # 金額は2列ぶんの幅をとる（1列だと桁が多いと ### になる）
    ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=3)
    put(r, 2, doc.total, 15, True, "right", '"¥"#,##0')
    box = Side("medium")
    for col in (1, 2, 3):
        ws.cell(row=r, column=col).border = Border(
            top=box, bottom=box, left=box if col in (1, 2) else None,
            right=box if col in (1, 3) else None)
    ws.cell(row=r, column=1).fill = PatternFill("solid", fgColor="EEF1F5")
    ws.row_dimensions[r].height = 26
    r += 2

    head_fill = PatternFill("solid", fgColor="E3E8EF")
    for i, col in enumerate(doc.columns, 1):
        cell = put(r, i, col.name, 10, True, "center")
        cell.fill, cell.border = head_fill, grid
    first = r + 1
    for row in doc.rows:
        r += 1
        widths = [ws.column_dimensions[get_column_letter(i)].width for i in range(1, ncol + 1)]
        row = [_xlsx_wrap(v, w) for v, w in zip(row, widths)]
        ws.row_dimensions[r].height = 16 * max(v.count("\n") + 1 for v in row) + 4
        for i, (v, col) in enumerate(zip(row, doc.columns), 1):
            # 金額は数値で入れて、Excel 上で足し算し直せるようにする
            if v.startswith("¥"):
                cell = put(r, i, int(v[1:].replace(",", "")), align="right", fmt='"¥"#,##0')
            else:
                cell = put(r, i, v, align=al[col.align])
            cell.border = grid
    if not doc.rows:
        r += 1
        put(r, 1, "対象期間に清掃の記録がありません")
    r += 2
    for k, v in doc.summary:
        put(r, ncol - 1, k, 10, align="right", wrap=False)
        neg = v.startswith("-")
        num = int(v.lstrip("-¥").replace(",", ""))
        put(r, ncol, -num if neg else num, 10, True, "right", '"¥"#,##0;"-¥"#,##0')
        r += 1
    if doc.notes:
        r += 1
        put(r, 1, "備考", 10, True); r += 1
        for n in doc.notes:
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncol)
            put(r, 1, n, 9.5); r += 1

    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{first - 1}:{first - 1}"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ────────────────────────────────────────────
# 確認用 PNG（Discord に貼る画像）
# ────────────────────────────────────────────

def to_png(doc: Document) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    W, M = 1240, 80           # A4 幅を 150dpi 相当で描く
    inner = W - M * 2
    F = lambda s: ImageFont.truetype(str(FONT_PATH), s)
    f_title, f_big, f_head, f_txt, f_small = F(44), F(40), F(30), F(24), F(21)
    row_h = 46
    ink, line, sub, shade = (17, 24, 39), (154, 163, 175), (75, 85, 99), (227, 232, 239)
    warn_c = (180, 83, 9)

    right_lines = [f"{k}：{v}" for k, v in _info_lines(doc)] + [""] + _issuer_lines(doc)
    warn = doc.warnings
    rows = doc.rows or [["対象期間に清掃の記録がありません"]]
    xs = [M]
    for c in doc.columns:
        xs.append(xs[-1] + inner * c.width)

    # セルの中身を行に分ける。1行目は通常の文字、2行目以降（清掃日）は小さい文字で折り返す
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    def cell_lines(v, i):
        head, *rest = v.split("\n")
        sub_lines = [l for part in rest
                     for l in _pack(part, xs[i + 1] - xs[i] - 24,
                                    lambda t: measure.textlength(t, font=f_small))]
        return head, sub_lines
    heights = []
    for r in rows:
        extra = 0 if len(r) == 1 else max(len(cell_lines(v, i)[1]) for i, v in enumerate(r))
        heights.append(row_h + 30 * extra)
    H = (M + 90 + max(130, len(right_lines) * 32) + 40 + 110 + 30
         + row_h + sum(heights) + 30 + 40 * len(doc.summary)
         + (40 + 32 * len(doc.notes) if doc.notes else 0)
         + (70 + 34 * len(warn) if warn else 0) + M)

    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)

    def text_r(x, y, s, f, fill=ink):
        d.text((x - d.textlength(s, font=f), y), s, font=f, fill=fill)

    def fit(s, f, w):
        if d.textlength(s, font=f) <= w:
            return s
        while s and d.textlength(s + "…", font=f) > w:
            s = s[:-1]
        return s + "…"

    y = M
    tw = d.textlength(doc.title, font=f_title)
    d.text(((W - tw) / 2, y), doc.title, font=f_title, fill=ink)
    y += 90

    top = y
    d.text((M, y), f"{doc.recipient}　{doc.recipient_suffix}", font=f_head, fill=ink)
    d.line((M, y + 44, M + inner * 0.55, y + 44), fill=ink, width=2)
    lead_y = y + 64
    for part in _wrap(d, doc.lead, f_small, inner * 0.52):
        d.text((M, lead_y), part, font=f_small, fill=sub)
        lead_y += 30
    ry = top
    for l in right_lines:
        if l:
            text_r(W - M, ry, l, f_small, sub)
        ry += 32
    y = max(lead_y, ry, top + 130) + 40

    # 合計金額
    bw = inner * 0.62
    d.rectangle((M, y, M + bw, y + 80), outline=ink, width=3)
    d.rectangle((M + 3, y + 3, M + bw * 0.45, y + 77), fill=(238, 241, 245))
    d.text((M + 20, y + 24), doc.total_label, font=f_txt, fill=ink)
    text_r(M + bw - 20, y + 18, yen(doc.total), f_big)
    y += 110 + 30

    # 明細表
    d.rectangle((M, y, W - M, y + row_h), fill=shade)
    for i, c in enumerate(doc.columns):
        cw = d.textlength(c.name, font=f_txt)
        d.text(((xs[i] + xs[i + 1] - cw) / 2, y + 9), c.name, font=f_txt, fill=ink)
    tops = [y + row_h]
    for h in heights:
        tops.append(tops[-1] + h)
    for n, r in enumerate(rows):
        ry, rh = tops[n], heights[n]
        if n % 2 == 1:
            d.rectangle((M, ry, W - M, ry + rh), fill=(247, 249, 251))
        if len(r) == 1:
            d.text((M + 14, ry + 9), r[0], font=f_txt, fill=sub)
            continue
        for i, (v, c) in enumerate(zip(r, doc.columns)):
            head, sub_lines = cell_lines(v, i)
            head = fit(head, f_txt, xs[i + 1] - xs[i] - 24)
            if c.align == "right":
                text_r(xs[i + 1] - 12, ry + 9, head, f_txt)
            elif c.align == "center":
                vw = d.textlength(head, font=f_txt)
                d.text(((xs[i] + xs[i + 1] - vw) / 2, ry + 9), head, font=f_txt, fill=ink)
            else:
                d.text((xs[i] + 12, ry + 9), head, font=f_txt, fill=ink)
            for k, l in enumerate(sub_lines):
                d.text((xs[i] + 12, ry + 44 + 30 * k), l, font=f_small, fill=sub)
    bottom = tops[-1]
    for t in [y] + tops:
        d.line((M, t, W - M, t), fill=line, width=1)
    for x in xs:
        d.line((x, y, x, bottom), fill=line, width=1)
    y = bottom + 30

    # 小計・税・合計
    sx = W - M - inner * 0.5
    for i, (k, v) in enumerate(doc.summary):
        last = i == len(doc.summary) - 1
        d.text((sx, y), k, font=f_txt, fill=ink)
        text_r(W - M, y, v, f_txt)
        d.line((sx, y + 36, W - M, y + 36), fill=ink if last else line, width=2 if last else 1)
        y += 40

    if doc.notes:
        y += 20
        d.text((M, y), "備考", font=f_txt, fill=ink)
        y += 34
        for n in doc.notes:
            d.text((M, y), fit(n, f_small, inner), font=f_small, fill=sub)
            y += 32

    # 帳票に載らない確認事項（数えなかった予定など）
    if warn:
        y += 30
        d.rectangle((M, y, W - M, y + 40 + 34 * len(warn)), outline=warn_c, width=2)
        d.text((M + 16, y + 8), f"要確認：数えていない予定 {len(warn)}件（帳票には載りません）",
               font=f_small, fill=warn_c)
        for i, w in enumerate(warn):
            d.text((M + 16, y + 42 + 34 * i), fit(w, f_small, inner - 32), font=f_small, fill=sub)

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _pdf_cell(v: str, width: float) -> str:
    """改行の後ろ（清掃日）を小さい灰色の字にして、Paragraph 用に組み立てる。"""
    from xml.sax.saxutils import escape

    from reportlab.pdfbase.pdfmetrics import stringWidth
    head, *rest = v.split("\n")
    out = escape(head)
    for part in rest:
        for line in _pack(part, width, lambda t: stringWidth(t, FONT_NAME, 8)):
            out += f'<br/><font size="8" color="#4B5563">{escape(line)}</font>'
    return out


def _pack(text: str, width: float, measure) -> list[str]:
    """「11/1(日)・11/3(火)・…」を「・」の直後でだけ折り返す（日付の途中で切らない）。"""
    tokens = [t + "・" for t in text.split("・")]
    tokens[-1] = tokens[-1][:-1]
    lines, cur = [], ""
    for t in tokens:
        if cur and measure(cur + t.rstrip("・")) > width:
            lines.append(cur)
            cur = t
        else:
            cur += t
    return lines + ([cur] if cur else [])


def _xlsx_wrap(v: str, col_width: float) -> str:
    """Excel 用に改行を入れておく（全角は幅2で数える）。Excel 任せだと日付の途中で切れる。"""
    import unicodedata
    if "\n" not in v:
        return v
    w = lambda s: sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)
    head, *rest = v.split("\n")
    out = [head]
    for part in rest:
        out += _pack(part, col_width - 3, w)
    return "\n".join(out)


_NO_LINE_START = "、。，．）」』】！？ー・…"


def _wrap(d, s: str, f, width: float) -> list[str]:
    """幅で折り返す。句読点や閉じ括弧は行頭に置かず前の行にぶら下げる。"""
    out, cur = [], ""
    for ch in s:
        if cur and d.textlength(cur + ch, font=f) > width and ch not in _NO_LINE_START:
            out.append(cur)
            cur = ch
        else:
            cur += ch
    return out + ([cur] if cur else [])
