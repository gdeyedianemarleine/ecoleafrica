"""
Moteur de génération PDF professionnel (ReportLab + QR Code + pypdf) pour ÉCOLE PRO AFRICA.

Prend en charge :
- Reçus de paiement : A5 paysage, A5 portrait, A4 portrait, A4 paysage, A6 portrait,
  Thermique 80 mm, Thermique 58 mm, et imposition 2 reçus A5 paysage sur une feuille A4 portrait.
- Bulletins de paie : A4 portrait, A4 paysage, A5 paysage, A5 portrait.
- Identité visuelle personnalisable (bleu nuit & vert turquoise par défaut), logo, cachet, signature.
- QR code de vérification cryptographique.
- Gestion ORIGINAL / DUPLICATA / APERÇU / ANNULÉ / MODÈLE VIERGE.
- Fusion collective multi-documents (batch PDF).
"""

import io
import os

import qrcode
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, A5, A6, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .number_to_words import amount_to_fcfa_words, format_fcfa


def _hex_color(value, fallback='#163A50'):
    try:
        if value and isinstance(value, str) and value.startswith('#') and len(value) in (4, 7):
            return colors.HexColor(value)
    except Exception:
        pass
    return colors.HexColor(fallback)


def _font_pair(font_family):
    if font_family == 'Times-Roman':
        return ('Times-Roman', 'Times-Bold', 'Times-Italic')
    if font_family == 'Courier':
        return ('Courier', 'Courier-Bold', 'Courier-Oblique')
    return ('Helvetica', 'Helvetica-Bold', 'Helvetica-Oblique')


def _build_qr_image_reader(url_text):
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=6,
        border=1,
    )
    qr.add_data(url_text)
    qr.make(fit=True)
    img = qr.make_image(fill_color='#163A50', back_color='white').convert('RGB')
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return ImageReader(buf)


def _safe_image_reader(path):
    if str(path).startswith('institute/identite/'):
        from io import BytesIO
        from django.core.files.storage import default_storage
        try:
            with default_storage.open(path) as logo:
                return ImageReader(BytesIO(logo.read()))
        except OSError:
            return None
    if not path or not os.path.exists(path):
        return None
    try:
        return ImageReader(path)
    except Exception:
        return None


def _draw_wrapped_text(c, text, x, y, max_width, font_name, font_size, line_height=None, color=colors.HexColor('#1E293B')):
    """Dessine un texte avec retour à la ligne automatique et retourne le y final."""
    if not text:
        return y
    line_height = line_height or (font_size + 2.5)
    c.setFont(font_name, font_size)
    c.setFillColor(color)
    words = str(text).split()
    lines = []
    cur = ''
    for w in words:
        candidate = f"{cur} {w}".strip()
        if c.stringWidth(candidate, font_name, font_size) <= max_width:
            cur = candidate
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    for line in lines:
        c.drawString(x, y, line)
        y -= line_height
    return y


def _get_page_dimensions(paper_format, thermal_height_mm=160):
    mapping = {
        'A4_PORTRAIT': A4,
        'A4_LANDSCAPE': landscape(A4),
        'A5_PORTRAIT': A5,
        'A5_LANDSCAPE': landscape(A5),
        'A6_PORTRAIT': A6,
        'THERMAL_80': (80 * mm, thermal_height_mm * mm),
        'THERMAL_58': (58 * mm, thermal_height_mm * mm),
    }
    return mapping.get(paper_format, landscape(A5))


SPECIMEN = 'SPÉCIMEN'
WATERMARKS = {'ANNULÉ': '#DC2626', SPECIMEN: '#DC2626', 'DUPLICATA': '#0F766E'}


def _draw_watermark(c, width, height, label, color_hex='#DC2626'):
    if not label:
        return
    c.saveState()
    c.translate(width / 2.0, height / 2.0)
    c.rotate(32)
    c.setFillColor(_hex_color(color_hex))
    try:
        c.setFillAlpha(0.11)
    except Exception:
        pass
    font_size = max(22, min(54, int(min(width, height) * 0.13)))
    c.setFont('Helvetica-Bold', font_size)
    c.drawCentredString(0, 0, label)
    c.restoreState()


def _specimen(data, badge_text, verify_url):
    """Un exemple reste un exemple : il ne sort ni en original, ni avec un code de vérification."""
    return (SPECIMEN, '') if data.get('specimen') else (badge_text, verify_url)


def _receipt_rows(data):
    rows = data.get('fee_lines') or []
    if len(rows) <= 5:
        return rows
    return rows[:4] + [{
        'label': f"{len(rows)-4} autres factures",
        **{key: sum(line[key] for line in rows[4:]) for key in ('due', 'paid', 'balance')},
    }]


def _draw_receipt_on_rect(c, ox, oy, w, h, data, style, badge_text='ORIGINAL', verify_url='', is_blank=False):
    """Même grille proportionnelle que le bulletin, y compris pour chaque souche A5."""
    c.saveState()
    c.translate(ox, oy)
    small = w < 130 * mm
    pad = 12 if small else 17 if min(w, h) < 450 else 25
    size = 7 if small else 8.5 if min(w, h) < 450 else 11
    span = w - 2 * pad
    unit = (h - 2 * pad) / 1000
    regular, bold, _ = _font_pair(style.get('font_family'))
    navy = _hex_color(style.get('primary_color'), '#153452')
    teal = _hex_color(style.get('secondary_color'), '#00796F')
    pale = _hex_color(style.get('accent_bg_color'), '#E4F4F0')
    ink, muted, line, fog = [colors.HexColor(code) for code in ('#142C42', '#496279', '#CFDAE4', '#F3F7FB')]
    white = colors.white
    opts = style.get('optional_fields') or {}
    badge_text, verify_url = _specimen(data, badge_text, verify_url)
    badge = 'MODÈLE VIERGE' if is_blank else badge_text
    if is_blank:
        data = {}

    def show(key):
        return opts.get('show_' + key, True)

    def box(x, top, width, height, fill, rounded=False):
        radius = 4 if rounded and style.get('border_style') != 'square' else 0
        c.setFillColor(fill)
        c.roundRect(pad + x * span, h - pad - (top + height) * unit, width * span, height * unit,
                    radius, fill=1, stroke=0)

    def text(x, middle, width, value, scale=1, strong=False, color=ink, align='left'):
        value = ' '.join(str(value or '').split())
        if not value:
            return
        font = bold if strong else regular
        fs = min(size * scale, width * span / c.stringWidth(value, font, 1))
        c.setFont(font, fs)
        c.setFillColor(color)
        offset = {'left': 0, 'center': .5, 'right': 1}[align]
        draw = {'left': c.drawString, 'center': c.drawCentredString, 'right': c.drawRightString}[align]
        draw(pad + (x + width * offset) * span, h - pad - middle * unit - fs * .33, value)

    def image(picture, x, top, width, height):
        if picture:
            c.drawImage(picture, pad + x * span, h - pad - (top + height) * unit, width * span, height * unit,
                        preserveAspectRatio=True, anchor='c', mask='auto')

    def field(x, y, width, label, value):
        text(x, y, width, label, .82, True, muted)
        text(x, y + 28, width, value, 1.07, True)
        if is_blank:
            box(x, y + 41, width, 1, line)

    def joined(*keys):
        return '  /  '.join(str(data[k]) for k in keys if data.get(k))

    box(0, 0, 1, 110, navy, True)
    logo = _safe_image_reader(style.get('logo_path'))
    if logo:
        logo_w = 72 * unit / span
        box(.018, 19, logo_w, 72, white, True)
        image(logo, .022, 23, logo_w - .008, 64)
        start = .037 + logo_w
    else:
        box(.02, 20, .006, 70, colors.HexColor('#54DDC0'))
        start = .044
    text(start, 35, .66 - start, 'REÇU DE PAIEMENT', 1.87, True, white)
    text(start, 81, .66 - start, style.get('header_subtitle') or 'Frais scolaires', .94, False, white)
    text(.68, 33, .30, badge, 1.03, True,
         colors.HexColor('#A1F6E2' if badge == 'ORIGINAL' else '#FFE09A'), 'right')
    text(.68, 77, .30, data.get('document_number') or 'N° __________________', 1.06, True, white, 'right')

    text(.01, 141, .66, data.get('school_name') or 'Établissement', 1.25, True, navy)
    text(.01, 172, .66, joined('school_address', 'school_phone'), .89, False, muted)
    text(.69, 141, .30, data.get('payment_datetime') or 'Date et heure', 1.06, True, navy, 'right')
    text(.69, 172, .30, 'Année scolaire  ' + str(data.get('academic_year', '')), .90, False, muted, 'right')
    box(0, 201, 1, 140, fog, True)
    field(.019, 223, .524, 'Élève', data.get('student_name'))
    matricule = joined('student_matricule', 'student_national_matricule') if show('national_matricule') else data.get('student_matricule')
    field(.571, 223, .41, 'Matricule', matricule)
    if show('payer_info'):
        field(.019, 291, .524, 'Payeur / lien', data.get('payer_info'))
    field(.571 if show('payer_info') else .019, 291, .41, 'Classe / statut' if show('student_status') else 'Classe',
          joined('student_class', 'student_status') if show('student_status') else data.get('student_class'))

    rows = _receipt_rows(data)
    invoiced = any(row.get('invoice') for row in rows)
    if is_blank:
        rows = [{}] * 5
    elif not show('fee_breakdown') or not rows:
        rows = [dict(label=data.get('payment_type_label', 'Frais scolaires'), due=data.get('total_due'),
                     paid=data.get('amount_paid'), balance=data.get('remaining_balance'))]
    # Les reçus sur facture décrivent le versement courant. Les anciens versements directs
    # conservent dans leur instantané le cumul par nature de frais.
    box(0, 361, 1, 48, navy, True)
    text(.019, 385, .39, 'Factures concernées · F CFA' if invoiced else 'Frais scolaires · F CFA', 1, True, white)
    columns = [(.43, 'due', 'Dû avant' if invoiced else 'Facturé'),
               (.62, 'paid', 'Versé' if invoiced or is_blank or not show('fee_breakdown') else 'Cumul versé'),
               (.81, 'balance', 'Solde')]
    for x, _, title in columns:
        text(x, 385, .17, title, .95, True, white, 'right')
    row_h = min(63, 155 / len(rows))
    for i, row in enumerate(rows):
        top = 409 + i * row_h
        box(0, top, 1, row_h, fog if i % 2 == 0 else white)
        box(0, top + row_h - 1, 1, 1, line)
        text(.019, top + row_h / 2, .39, row.get('label'), .95)
        for x, key, _ in columns:
            text(x, top + row_h / 2, .17, '' if is_blank else format_fcfa(row.get(key)),
                 .99, key == 'paid', teal if key == 'paid' else ink, 'right')

    total_y = 423 + len(rows) * row_h
    box(0, total_y, .495, 97, teal, True)
    box(.505, total_y, .495, 97, pale, True)
    for x, key, title, color in ((.02, 'amount_paid', 'Versement du jour', white),
                                 (.525, 'remaining_balance', 'Solde de ces factures' if invoiced else 'Reste à payer', navy)):
        text(x, total_y + 23, .455, title, .96, True, color)
        text(x, total_y + 66, .455, '' if is_blank else format_fcfa(data.get(key), True), 1.6, True, color)

    if show('amount_in_words'):
        words = data.get('amount_in_words') or amount_to_fcfa_words(data.get('amount_paid'))
        text(.01, total_y + 120, .98, 'Montant en lettres' if is_blank else words, .98, True, navy)
    qr = show('qr_code') and verify_url and not is_blank
    qr_w = 119 * unit / span if qr else 0
    available = .98 - qr_w - (.04 if qr else 0)
    x2 = .01 + available * .51
    cw = available * .47
    info_y = (total_y + 853) / 2
    field(.01, info_y, cw, 'Mode de paiement', data.get('payment_method'))
    field(x2, info_y, cw, 'Référence du paiement', data.get('payment_reference'))
    if show('cashier_name'):
        field(.01, info_y + 62, cw, 'Agent encaisseur', data.get('cashier_name'))
    if show('next_due_date'):
        field(x2, info_y + 62, cw, 'Prochaine échéance', data.get('next_due_date'))
    if qr:
        image(_build_qr_image_reader(verify_url), .99 - qr_w, info_y - 8, qr_w, 119)
        text(.97 - qr_w, info_y + 125, qr_w + .03, 'Vérifier le reçu', .73, True, muted, 'center')
    if show('observations'):
        text(.01, info_y + 126, available, data.get('observations'), .82, False, muted)

    if show('stamp') and not is_blank:
        image(_safe_image_reader(style.get('signature_path')), .51, 854, .22, 78)
        image(_safe_image_reader(style.get('stamp_path')), .74, 849, .22, 83)
    if show('payer_signature'):
        box(.01, 936, .44, 1, line)
        text(.01, 956, .44, 'Signature du payeur (facultative)', .83, True, muted)
    box(.51, 936, .48, 1, line)
    text(.51, 956, .48, 'Signature et cachet de l’établissement', .83, True, muted)
    text(.01, 989, .98, style.get('footer_legal_note') or 'Conservez ce reçu comme justificatif de paiement.',
         .78, False, muted, 'center')
    if badge_text in WATERMARKS and not is_blank:
        _draw_watermark(c, w, h, badge_text, WATERMARKS[badge_text])
    c.restoreState()


def _render_thermal_receipt(data, style, paper_format='THERMAL_80', badge_text='ORIGINAL', verify_url=''):
    """Génère un ticket thermique 80 mm ou 58 mm proprement formaté."""
    badge_text, verify_url = _specimen(data, badge_text, verify_url)
    is_58 = paper_format == 'THERMAL_58'
    width = (58 if is_58 else 80) * mm
    pad = 3.5 * mm if is_58 else 4.5 * mm
    inner_w = width - 2 * pad
    font_reg, font_bold, _ = _font_pair(style.get('font_family') or 'Courier')
    opts = style.get('optional_fields') or {}

    # Adapter la longueur du rouleau aux lignes présentes et au bloc de contrôle.
    rows = _receipt_rows(data)
    invoiced = any(row.get('invoice') for row in rows)
    details = opts.get('show_fee_breakdown', True)
    if not details:
        rows = [dict(label=data.get('payment_type_label', 'Frais scolaires'), paid=data.get('amount_paid'))]
    qr = opts.get('show_qr_code', True) and verify_url
    words = data.get('amount_in_words') or amount_to_fcfa_words(data.get('amount_paid', 0))
    words_height = 6 + 3 * (len(words) // 30) if opts.get('show_amount_in_words', True) else 0
    height = (90 + 3.5 * len(rows) + (28 if qr else 0) + words_height) * mm
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    c.setTitle('Reçu de paiement')
    blank = badge_text == 'MODÈLE VIERGE'

    def fit(position, baseline, width, value, font, size, align='center'):
        value = ' '.join(str(value).split())
        c.setFont(font, min(size, width / max(.1, c.stringWidth(value, font, 1))))
        {'left': c.drawString, 'center': c.drawCentredString, 'right': c.drawRightString}[align](
            position, baseline, value)

    y = height - 6 * mm
    cx = width / 2.0

    c.setFillColor(_hex_color(style.get('primary_color'), '#163A50'))
    c.setFont(font_bold, 8.5 if is_58 else 10.0)
    fit(cx, y, inner_w, data.get('school_name') or 'École Africa', font_bold, 8.5 if is_58 else 10)
    y -= 4.0 * mm

    c.setFillColor(colors.HexColor('#334155'))
    c.setFont(font_reg, 6.2 if is_58 else 7.2)
    if data.get('school_address'):
        fit(cx, y, inner_w, data['school_address'], font_reg, 6.2 if is_58 else 7.2)
        y -= 3.2 * mm
    if data.get('school_phone'):
        fit(cx, y, inner_w, data['school_phone'], font_reg, 6.2 if is_58 else 7.2)
        y -= 3.5 * mm

    c.setDash(2, 2)
    c.line(pad, y, width - pad, y)
    c.setDash()
    y -= 4.2 * mm

    c.setFillColor(_hex_color(style.get('secondary_color'), '#008073'))
    c.setFont(font_bold, 8.0 if is_58 else 9.2)
    fit(cx, y, inner_w, f"REÇU DE PAIEMENT ({badge_text})", font_bold, 8 if is_58 else 9.2)
    y -= 4.0 * mm

    c.setFillColor(colors.black)
    c.setFont(font_reg, 6.5 if is_58 else 7.5)
    meta_rows = [
        ('N°', data.get('document_number', '')),
        ('Date', data.get('payment_datetime', '')),
        ('Année', data.get('academic_year', '')),
        ('Élève', data.get('student_name', '')),
        ('Matr.', data.get('student_matricule', '')),
        ('Classe', f"{data.get('student_class', '')} {data.get('student_status', '')}".strip()
         if opts.get('show_student_status', True) else data.get('student_class')),
        ('Mode', data.get('payment_method', '')),
        ('Réf.', data.get('payment_reference', '')),
    ]
    if opts.get('show_cashier_name', True):
        meta_rows.append(('Caissier', data.get('cashier_name', '')))
    for k, v in meta_rows:
        c.setFont(font_bold, 6.2 if is_58 else 7.0)
        c.drawString(pad, y, f"{k}:")
        c.setFont(font_reg, 6.2 if is_58 else 7.0)
        fit(width - pad, y, inner_w * .74, v or '—', font_reg, 6.2 if is_58 else 7, 'right')
        y -= 3.6 * mm

    y -= 1 * mm
    c.setDash(2, 2)
    c.line(pad, y, width - pad, y)
    c.setDash()
    y -= 4.0 * mm

    # Lignes de frais
    c.setFont(font_bold, 6.5 if is_58 else 7.5)
    c.drawString(pad, y, 'Frais')
    c.drawRightString(width - pad, y, 'Cumul (F)' if rows and not invoiced and details else 'Versé (F)')
    y -= 3.5 * mm
    for row in rows:
        fit(pad, y, inner_w * .63, row.get('label', ''), font_reg, 6.2 if is_58 else 7.2, 'left')
        fit(width - pad, y, inner_w * .34, '' if blank else format_fcfa(row.get('paid')), font_reg, 6.2 if is_58 else 7.2, 'right')
        y -= 3.5 * mm

    y -= 1 * mm
    c.setDash(2, 2)
    c.line(pad, y, width - pad, y)
    c.setDash()
    y -= 4.5 * mm

    c.setFont(font_bold, 7.8 if is_58 else 9.0)
    c.drawString(pad, y, 'TOTAL PAYÉ')
    fit(width - pad, y, inner_w * .55, '' if blank else format_fcfa(data.get('amount_paid'), True), font_bold, 7.8 if is_58 else 9, 'right')
    y -= 4.2 * mm

    c.setFont(font_reg, 6.5 if is_58 else 7.5)
    c.drawString(pad, y, 'Solde factures' if invoiced else 'Reste à payer')
    fit(width - pad, y, inner_w * .55, '' if blank else format_fcfa(data.get('remaining_balance'), True), font_reg, 6.5 if is_58 else 7.5, 'right')
    y -= 4.5 * mm

    if not blank and opts.get('show_amount_in_words', True):
        y = _draw_wrapped_text(c, words, pad, y, inner_w, font_reg, 5.8 if is_58 else 6.6, line_height=3.0 * mm)
        y -= 2 * mm

    if qr:
        qr_sz = 20 * mm if is_58 else 24 * mm
        qr_img = _build_qr_image_reader(verify_url)
        c.drawImage(qr_img, cx - qr_sz / 2.0, y - qr_sz, width=qr_sz, height=qr_sz)
        y -= qr_sz + 3.5 * mm

    c.setFont(font_reg, 5.5 if is_58 else 6.2)
    c.setFillColor(colors.HexColor('#64748B'))
    fit(cx, max(6 * mm, y), inner_w,
        'Aperçu sans valeur.' if badge_text == SPECIMEN else 'Conservez ce justificatif de paiement.',
        font_reg, 5.5 if is_58 else 6.2)
    if badge_text == SPECIMEN:
        _draw_watermark(c, width, height, SPECIMEN)

    c.showPage()
    c.save()
    return buf.getvalue()


def render_receipt_pdf(data, style, paper_format=None, badge_text='ORIGINAL', verify_url='', is_blank=False, two_up_a5_on_a4=False):
    """Génère un reçu de paiement PDF dans le format demandé (ou 2x A5 sur A4)."""
    fmt = paper_format or style.get('paper_format') or 'A5_LANDSCAPE'

    if fmt in ('THERMAL_80', 'THERMAL_58'):
        return _render_thermal_receipt(
            {} if is_blank else data, style, paper_format=fmt, badge_text='MODÈLE VIERGE' if is_blank else badge_text,
            verify_url='' if is_blank else verify_url,
        )

    if two_up_a5_on_a4:
        return render_two_up_a5_on_a4(
            [(data, badge_text, verify_url), (data, 'SOUCHE ÉCOLE / DUPLICATA' if badge_text == 'ORIGINAL' else badge_text, verify_url)],
            style=style,
            is_blank=is_blank,
        )

    page_w, page_h = _get_page_dimensions(fmt)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(page_w, page_h))
    c.setTitle('Reçu vierge' if is_blank else f"Reçu {data.get('document_number', '')}")
    _draw_receipt_on_rect(c, 0, 0, page_w, page_h, data, style, badge_text=badge_text, verify_url=verify_url, is_blank=is_blank)
    c.showPage()
    c.save()
    return buf.getvalue()


def render_two_up_a5_on_a4(items, style, is_blank=False):
    """
    Imprime deux reçus A5 paysage sur une même feuille A4 portrait (210 × 297 mm),
    séparés par un trait de découpe en pointillés.
    items: liste de tuples (data, badge_text, verify_url).
    """
    page_w, page_h = A4  # 210 x 297 mm
    half_h = page_h / 2.0  # 148.5 mm (~A5 paysage)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle('Reçus de paiement — 2×A5 sur A4')

    for i in range(0, len(items), 2):
        top_item = items[i]
        _draw_receipt_on_rect(
            c, 0, half_h, page_w, half_h,
            top_item[0], style,
            badge_text=top_item[1], verify_url=top_item[2], is_blank=is_blank,
        )
        # Trait de découpe
        c.saveState()
        c.setStrokeColor(colors.HexColor('#94A3B8'))
        c.setDash(4, 3)
        c.setLineWidth(0.7)
        c.line(8 * mm, half_h, page_w - 8 * mm, half_h)
        c.restoreState()

        if i + 1 < len(items):
            bot_item = items[i + 1]
            _draw_receipt_on_rect(
                c, 0, 0, page_w, half_h,
                bot_item[0], style,
                badge_text=bot_item[1], verify_url=bot_item[2], is_blank=is_blank,
            )
        c.showPage()

    c.save()
    return buf.getvalue()


# =====================================================================
# RENDU BULLETIN DE PAIE (A4 PORTRAIT, A4 PAYSAGE, A5 PAYSAGE/PORTRAIT)
# =====================================================================

def render_payslip_pdf(data, style, paper_format=None, badge_text='ORIGINAL', verify_url='', is_blank=False):
    """A single account of earnings and withholdings. Never recompute a signed salary."""
    badge_text, verify_url = _specimen(data, badge_text, verify_url)
    fmt = paper_format or style.get('paper_format') or 'A4_PORTRAIT'
    economy = fmt == 'A4_ECO'  # Noir sur blanc, sans aplats de couleur.
    if economy:
        fmt = 'A4_PORTRAIT'
    width, height = _get_page_dimensions(fmt)
    if fmt not in ('A4_PORTRAIT', 'A4_LANDSCAPE', 'A5_LANDSCAPE', 'A5_PORTRAIT'):
        width, height = landscape(A5)
    small = min(width, height) < 450
    size = 7.2 if small else 9.5
    pad = 15 if small else 26
    span = width - 2*pad
    # Vertical bands occupy the same proportion of the printable area on each paper.
    unit = (height - 2*pad)/1000
    reg, bold, _ = _font_pair(style.get('font_family'))
    navy = _hex_color(style.get('primary_color'), '#153452')
    teal = _hex_color(style.get('secondary_color'), '#00796F')
    pale = _hex_color(style.get('accent_bg_color'), '#E4F4F0')
    ink, muted, line, fog = [colors.HexColor(code) for code in ('#142C42', '#496279', '#CFDAE4', '#F3F7FB')]
    white = colors.white
    opts = style.get('optional_fields') or {}
    radius = 0 if style.get('border_style') == 'square' else 5
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=(width, height))
    c.setTitle('Bulletin de paie' if not is_blank else 'Bulletin de paie vierge')
    c.setLineWidth(.45)
    badge = 'MODÈLE VIERGE' if is_blank else badge_text
    if is_blank:
        data = {}
    def show(key):
        return opts.get('show_'+key, True)

    def box(x, top, w, h, fill, border=False, rounded=False):
        if economy:
            fill, border = white, True
        c.setFillColor(fill)
        c.setStrokeColor(colors.black if economy else line)
        c.roundRect(pad+x*span, height-pad-(top+h)*unit, w*span, h*unit,
                    radius if rounded else 0, fill=1, stroke=int(border))

    extra = []
    def text(x, middle, w, value, scale=1, strong=False, color=ink, align='left', label=''):
        value = ' '.join(str(value or '').split())
        if not value:
            return
        font = bold if strong else reg
        available = w*span
        fs = min(size*scale, available/max(.1, c.stringWidth(value, font, 1)))
        if label and fs < size*.78:
            extra.append((label, value))
            value = f'Voir annexe ({len(extra)})'
            fs = size*.85
        c.setFont(font, fs)
        c.setFillColor(colors.black if economy else color)
        offset = {'left': 0, 'center': .5, 'right': 1}[align]
        draw = {'left': c.drawString, 'center': c.drawCentredString, 'right': c.drawRightString}[align]
        draw(pad+(x+w*offset)*span, height-pad-middle*unit-fs*.33, value)

    def picture(image, x, top, w, h):
        if image:
            c.drawImage(image, pad+x*span, height-pad-(top+h)*unit, w*span, h*unit,
                        preserveAspectRatio=True, anchor='c', mask='auto')

    def money(key):
        if isinstance(key, int):
            return format_fcfa(key) if key else ''
        return '' if is_blank or not key else format_fcfa(data.get(key))

    # En-tête, période et état du document.
    box(0, 0, 1, 86, navy, rounded=True)
    logo = _safe_image_reader(style.get('logo_path'))
    start = .023
    if logo:
        badge_width = unit*64/span
        box(.014, 11, badge_width, 64, white, rounded=True)
        picture(logo, .018, 15, badge_width-.008, 56)
        start = .035+badge_width
    else:
        box(.018, 20, .006, 46, colors.HexColor('#54DDC0'))
        start = .04
    text(start, 32, .64-start, 'BULLETIN DE PAIE', 1.92, True, white)
    text(start, 63, .63-start, style.get('header_subtitle') or 'Personnel scolaire   /   Confidentiel   /   F CFA',
         .88, False, white)
    text(.65, 28, .326, data.get('period_label', '').upper(), 1.28, True, white, 'right')
    text(.65, 60 if not is_blank else 43, .326, badge, 1.04, True,
         colors.HexColor('#FFE09A') if badge != 'ORIGINAL' else colors.HexColor('#A1F6E2'), 'right')

    def joined(*keys):
        return '  /  '.join(str(data[k]) for k in keys if data.get(k))

    left = [('Employeur', data.get('employer_name')), ('Adresse employeur', data.get('employer_address')),
            ('N° CNPS employeur', data.get('employer_cnps') if show('cnps_numbers') else ''),
            ('N° fiscal / activité', data.get('employer_tax_number') if show('tax_number') else ''),
            ('Date et mode de paiement', joined('payment_date', 'payment_method')),
            ('Référence du paiement', data.get('payment_reference'))]
    right = [('Salarié', data.get('employee_name')), ('Adresse salarié', data.get('employee_address')),
             ('N° CNPS salarié', data.get('employee_cnps') if show('cnps_numbers') else ''),
             ('Fonction et catégorie', joined('job_title', 'professional_category') if show('professional_category')
              else data.get('job_title')), ('Matricule', data.get('employee_matricule')),
             ('Numéro du bulletin', data.get('document_number'))]
    for i, (l, r) in enumerate(zip(left, right)):
        for x, (title, value) in ((0, l), (.505, r)):
            box(x, 100+i*34, .495, 34, pale if not i else fog if i % 2 else white, True)
            text(x+.012, 117+i*34, .169, title, .85, True, muted)
            text(x+.191, 117+i*34, .292, value or ('' if is_blank else '—'), 1.02, not i, ink, label=title)

    # Les avantages déjà versés en nature restent inclus dans le brut imposable.
    rows = [
        ('Salaire de base', data.get('base_qty_label'), '', 'base_salary', '', ''),
        ('Primes', '', '', 'primes', '', ''),
        ('Indemnités', '', '', 'indemnites', '', ''),
    ]
    if show('overtime') or data.get('overtime_amount'):
        rows.append(('Heures supplémentaires', data.get('overtime_hours'), '', 'overtime_amount', '', ''))
    if show('benefits_in_kind') or data.get('benefits_in_kind'):
        rows.append(('Avantages en nature', '', '', 'benefits_in_kind', '', ''))
    rows.extend([
        ('CNPS', money('cnps_base') if 'cnps_base' in data else '', data.get('cnps_rate_label'), '', 'cnps_employee', 'cnps_employer'),
        ('ITS', money('taxable_salary') if 'taxable_salary' in data else '', data.get('its_rate_label'), '', 'its_tax', ''),
        ('CMU', '', '', '', 'cmu_employee', ''),
        ('Avances sur salaire', '', '', '', 'salary_advance', ''),
        ('Autres retenues autorisées', '', '', '', 'other_deductions', ''),
    ])
    detail, itemized = data.get('lines') or [], False
    # Le détail de chaque rubrique remplace les cumuls tant que les lignes restent lisibles.
    if detail and 352/(len(detail)+1)*unit >= 1.25*5.5:
        itemized = True
        rows = [(d['label'], format_fcfa(d['base']) if isinstance(d['base'], int) else d['base'], d['rate'],
                 d['gain'], d['deduction'], d['employer']) for d in detail]
    elif detail:
        extra.extend((d['label'], ' / '.join(f'{name} {format_fcfa(d[key])}' for name, key in (
            ('gain', 'gain'), ('retenue', 'deduction'), ('part employeur', 'employer')) if d[key])) for d in detail)
        rows[:] = [row for row in rows if not row[3] or data.get(row[3])]
    if show('employer_charges') and not itemized:
        rows.append(('Autres charges patronales', '', '', '', '', 'other_employer_charges'))
    rows.append(('TOTAL', '', '', 'gross_salary', 'total_deductions', 'total_employer_charges'))
    edges = [0, .297, .441, .545, .691, .837, 1] if show('employer_charges') else [0, .34, .51, .64, .82, 1]
    header = ['Rubrique', 'Base / Qté', 'Taux salarié', 'Gains', 'Retenues', 'Part employeur']
    row_h = 352/len(rows)
    dense = min(1, row_h*unit/(1.25*size))
    for idx, row in enumerate([None]+rows):
        total = idx == len(rows)
        y = 318 if not idx else 352+(idx-1)*row_h
        h = 34 if not idx else row_h
        if row:
            name, base, rate, gain, deduction, employer = row
            values = [name, base, rate, money(gain), money(deduction), money(employer)]
        else:
            values = header
        for j, (a, b) in enumerate(zip(edges, edges[1:])):
            bg = navy if not idx else pale if total else fog if idx % 2 == 0 or j == 5 else white
            box(a, y, b-a, h, bg, bool(idx))
            text(a+.011, y+h/2, b-a-.022, values[j], .92 if not idx else dense,
                 not idx or total or j in (3, 4), white if not idx else navy if total else ink,
                 'left' if not j else 'right' if j >= 3 else 'center')

    totals = [('SALAIRE BRUT', 'gross_salary')]
    if show('employer_charges'):
        totals.append(('COÛT EMPLOYEUR INDICATIF', 'employer_total_cost'))
    totals.append(('NET À PAYER', 'net_to_pay'))
    for i, (title, key) in enumerate(totals):
        net = key == 'net_to_pay'
        w = 1/len(totals)
        box(i*w, 719, w-.004 if not net else w, 78, teal if net else pale, rounded=True)
        text(i*w+.015, 739, w-.034, title, .88, True, white if net else navy)
        text(i*w+.015, 772, w-.034, '' if is_blank else format_fcfa(data.get(key), True),
             1.82 if net else 1.4, True, white if net else navy)
    if show('amount_in_words'):
        words = data.get('net_in_words') or ('' if is_blank else amount_to_fcfa_words(data.get('net_to_pay')))
        text(0, 818, .19, 'Net en toutes lettres', .91, True, navy)
        text(.2, 818, .8, words, .97, True, label='Net en toutes lettres')
    notes = ['Période de paie : ..........................................................                 Réf. versement social : ..........................................................'] if is_blank else []
    if data.get('scales'):
        notes.append('Barèmes : '+', '.join(data['scales'])+'.')
    if data.get('in_kind_offset'):
        notes.append('Déjà versé en nature : '+money('in_kind_offset')+' F CFA.')
    if data.get('social_reference'):
        notes.append(data['social_reference'])
    if show('observations') and data.get('observations'):
        notes.append(data['observations'])
    text(0, 846, 1, ' '.join(notes), .85, False, muted, label='Observations')

    has_qr = show('qr_code') and verify_url and not is_blank
    block = .435 if has_qr else .494
    for i, label in enumerate(['Visa de l’employeur et cachet', 'Émargement du salarié, si applicable']):
        if i and not show('employee_signature'):
            break
        x = i*(block+.012)
        box(x, 868, block, 104, white, True, True)
        text(x+.012, 885, block-.024, label, .87, True, muted)
    if not is_blank and show('stamp') and badge in ('ORIGINAL', 'DUPLICATA'):
        for x, key in ((.02, 'stamp_path'), (.21, 'signature_path')):
            picture(_safe_image_reader(style.get(key)), x, 905, .18, 62)
    if has_qr:
        picture(_build_qr_image_reader(verify_url), .894, 861, .106, 112)
    text(0, 990, 1, style.get('footer_legal_note') or 'Document confidentiel à conserver sans limitation de durée.',
         .8, False, muted, 'center', label='Mention du bulletin')
    if badge in WATERMARKS:
        _draw_watermark(c, width, height, badge, WATERMARKS[badge])
    c.showPage()
    if extra:
        from reportlab.lib.utils import simpleSplit
        y = 0
        for i, (label, value) in enumerate(extra, 1):
            for part in simpleSplit(f'{i}. {label} : {value}', reg, size, span):
                if not y:
                    text(0, 25, 1, 'ANNEXE   /   '+joined('document_number', 'period_label')+'   /   '+badge,
                         1.25, True, navy)
                    y = 72
                text(0, y, 1, part)
                y += 1.5*size/unit
                if y > 970:
                    c.showPage()
                    y = 0
            if y:
                y += 12
        if y:
            c.showPage()
    c.save()
    return out.getvalue()


def merge_pdfs(pdf_bytes_list):
    """Fusionne une liste de documents PDF en un seul fichier PDF collectif."""
    writer = PdfWriter()
    for raw in pdf_bytes_list:
        if not raw:
            continue
        reader = PdfReader(io.BytesIO(raw))
        for page in reader.pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
