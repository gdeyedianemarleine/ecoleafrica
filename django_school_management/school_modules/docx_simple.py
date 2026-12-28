"""Document Word (.docx) modifiable, sans dépendance : titres, paragraphes et tableaux (ECMA-376)."""
import re
import zipfile
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PACKAGE = 'http://schemas.openxmlformats.org/package/2006'
MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml'
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
WIDTH = 14570  # largeur utile d'une page A4 paysage, en vingtièmes de point

CONTENT_TYPES = (
    f'{HEAD}<Types xmlns="{PACKAGE}/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    f'<Override PartName="/word/document.xml" ContentType="{MIME}.document.main+xml"/>'
    f'<Override PartName="/word/styles.xml" ContentType="{MIME}.styles+xml"/>'
    f'<Override PartName="/word/footer1.xml" ContentType="{MIME}.footer+xml"/></Types>')
ROOT = (f'{HEAD}<Relationships xmlns="{PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/></Relationships>')
LINKS = (f'{HEAD}<Relationships xmlns="{PACKAGE}/relationships">'
         f'<Relationship Id="rId1" Type="{R}/styles" Target="styles.xml"/>'
         f'<Relationship Id="rId2" Type="{R}/footer" Target="footer1.xml"/></Relationships>')


def tag(name, value):
    return f'<w:{name} w:val="{value}"/>'


def _style(key, name, size, bold=False, color='', before=0, after=80, outline=None):
    default = ' w:default="1"' if key == 'Normal' else ''
    based = '' if key == 'Normal' else tag('basedOn', 'Normal')
    heading = outline is not None
    return (f'<w:style w:type="paragraph" w:styleId="{key}"{default}>{tag("name", name)}{based}<w:qFormat/>'
            f'<w:pPr>{"<w:keepNext/>" if heading else ""}<w:spacing w:before="{before}" w:after="{after}"/>'
            f'{tag("outlineLvl", outline) if heading else ""}</w:pPr>'
            '<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
            f'{"<w:b/>" if bold else ""}{tag("color", color) if color else ""}{tag("sz", size)}</w:rPr></w:style>')


STYLES = (f'{HEAD}<w:styles xmlns:w="{W}">' + _style('Normal', 'Normal', 20)
          + _style('Title', 'Title', 34, True, '18345C', after=60)
          + _style('Heading1', 'heading 1', 26, True, '18345C', 280, 100, 0)
          + _style('Heading2', 'heading 2', 22, True, '1F4E8C', 200, 80, 1)
          + _style('Note', 'Note', 17, color='5A6B80')
          + _style('Cell', 'Cell', 17, after=0) + '</w:styles>')


def clean(value):
    """Caractères interdits en XML 1.0 retirés, décimales à la française."""
    text = '' if value is None else str(value).replace('.', ',') if isinstance(value, (Decimal, float)) else str(value)
    return re.sub('[^\t\n\r\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]', '', text)


def paragraph(text, style='Normal', bold=False, right=False):
    runs = '<w:r><w:br/></w:r>'.join(
        f'<w:r>{"<w:rPr><w:b/></w:rPr>" if bold else ""}<w:t xml:space="preserve">{escape(line)}</w:t></w:r>'
        for line in clean(text).split('\n'))
    return f'<w:p><w:pPr>{tag("pStyle", style)}{tag("jc", "right") if right else ""}</w:pPr>{runs}</w:p>'


def table(headers, rows, total=None):
    lines = [*rows, *([total] if total else [])]
    # Largeur selon le contenu, bornée pour que chaque colonne reste lisible.
    weights = [min(40, max([6, len(max(str(h).split() or [''], key=len))] + [len(clean(r[i])) for r in lines]))
               for i, h in enumerate(headers)]
    widths = [WIDTH * w // sum(weights) for w in weights]
    numeric = [bool(lines) and all(not isinstance(r[i], str) or r[i] == '—' for r in lines) for i in range(len(headers))]

    def line(values, head=False, strong=False):
        shade = '<w:shd w:val="clear" w:color="auto" w:fill="DCE6F3"/>' if head or strong else ''
        cells = ''.join(
            f'<w:tc><w:tcPr><w:tcW w:w="{widths[i]}" w:type="dxa"/>{shade}</w:tcPr>'
            f'{paragraph(value, "Cell", head or strong, numeric[i] and not head)}</w:tc>'
            for i, value in enumerate(values))
        return f'<w:tr><w:trPr><w:cantSplit/>{"<w:tblHeader/>" if head else ""}</w:trPr>{cells}</w:tr>'

    edges = ''.join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="9AAEC5"/>'
                    for side in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'))
    return (f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblBorders>{edges}</w:tblBorders>'
            '<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>'
            + ''.join(f'<w:gridCol w:w="{w}"/>' for w in widths) + '</w:tblGrid>' + line(headers, head=True)
            + ''.join(map(line, rows)) + (line(total, strong=True) if total else '') + '</w:tbl>' + paragraph(''))


def build(parts, footer=''):
    """`parts` : fragments produits par paragraph() et table()."""
    section = ('<w:sectPr><w:footerReference w:type="default" r:id="rId2"/>'
               '<w:pgSz w:w="16838" w:h="11906" w:orient="landscape"/>'
               '<w:pgMar w:top="1000" w:right="1134" w:bottom="1000" w:left="1134" w:header="500" w:footer="500" w:gutter="0"/>'
               '</w:sectPr>')
    output = BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', CONTENT_TYPES)
        archive.writestr('_rels/.rels', ROOT)
        archive.writestr('word/_rels/document.xml.rels', LINKS)
        archive.writestr('word/styles.xml', STYLES)
        archive.writestr('word/footer1.xml', f'{HEAD}<w:ftr xmlns:w="{W}">{paragraph(footer, "Note")}</w:ftr>')
        archive.writestr('word/document.xml', f'{HEAD}<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>'
                         + ''.join(parts) + section + '</w:body></w:document>')
    return output.getvalue()
