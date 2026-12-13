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


def _draw_header_banner(c, x, y_top, w, h, title, subtitle, badge_text, style, logo_path=None):
    """Dessine le bandeau bleu nuit avec logo encadré à gauche (fidèle aux modèles PDF)."""
    primary = _hex_color(style.get('primary_color'), '#163A50')
    secondary = _hex_color(style.get('secondary_color'), '#008073')
    radius = 6 if style.get('border_style') == 'rounded' else (0 if style.get('border_style') == 'square' else 2)
    font_reg, font_bold, _ = _font_pair(style.get('font_family'))

    y_bottom = y_top - h
    c.setFillColor(primary)
    c.roundRect(x, y_bottom, w, h, radius, fill=1, stroke=0)

    # Boîte logo à gauche
    logo_box = h - 8
    logo_x = x + 6
    logo_y = y_bottom + 4
    c.setFillColor(colors.white)
    c.roundRect(logo_x, logo_y, logo_box, logo_box, max(2, radius - 2), fill=1, stroke=0)

    logo_img = _safe_image_reader(logo_path)
    if logo_img:
        c.drawImage(
            logo_img, logo_x + 2, logo_y + 2,
            width=logo_box - 4, height=logo_box - 4,
            preserveAspectRatio=True, anchor='c', mask='auto'
        )
    else:
        # Livre ouvert si l’établissement n’a pas fourni d’emblème.
        c.saveState()
        c.translate(logo_x, logo_y)
        c.scale(logo_box, logo_box)
        for left, right, color in ((.12, .48, primary), (.88, .52, secondary)):
            page = c.beginPath()
            page.moveTo(left, .76)
            page.lineTo(right, .65)
            page.lineTo(right, .20)
            page.lineTo(left, .31)
            page.close()
            c.setFillColor(color)
            c.drawPath(page, fill=1, stroke=0)
        c.restoreState()

    text_x = logo_x + logo_box + 8
    c.setFillColor(colors.white)
    title_size = max(10, min(16, h * 0.34))
    c.setFont(font_bold, title_size)
    c.drawString(text_x, y_top - h * 0.36, title)

    c.setFillColor(colors.HexColor('#D8E6F0'))
    sub_size = max(6.5, min(8.8, h * 0.19))
    c.setFont(font_reg, sub_size)
    c.drawString(text_x, y_top - h * 0.62, subtitle[:85])

    if badge_text:
        c.setFillColor(colors.HexColor('#7DD3FC'))
        c.setFont(font_bold, max(6.2, min(8.0, h * 0.17)))
        c.drawString(text_x, y_top - h * 0.84, badge_text)

    return y_bottom


# =====================================================================
# RENDU REÇU DE PAIEMENT (STANDARD A5/A4/A6 + 2-UP + THERMIQUE)
# =====================================================================

def _receipt_text(c, x, y, value, font, size, width):
    """Ajuster une référence sans perdre ses derniers caractères."""
    text = str(value or '').replace('\n', ' ')
    measured = c.stringWidth(text, font, size)
    c.setFont(font, min(size, size * width / measured) if measured else size)
    c.drawString(x, y, text)


def _receipt_rows(data):
    rows = data.get('fee_lines') or []
    if len(rows) <= 5:
        return rows
    return rows[:4] + [{
        'label': f"{len(rows)-4} autres factures",
        **{key: sum(line[key] for line in rows[4:]) for key in ('due', 'paid', 'balance')},
    }]


def _draw_receipt_on_rect(c, ox, oy, w, h, data, style, badge_text='ORIGINAL', verify_url='', is_blank=False):
    """
    Dessine un reçu de paiement complet dans le rectangle (ox, oy, w, h).
    Utilisable aussi bien en pleine page (A5, A4, A6) qu'en mode 2 reçus A5 sur A4.
    """
    primary = _hex_color(style.get('primary_color'), '#163A50')
    secondary = _hex_color(style.get('secondary_color'), '#008073')
    accent_bg = _hex_color(style.get('accent_bg_color'), '#EAF6F4')
    muted = colors.HexColor('#64748B')
    dark = colors.HexColor('#0F172A')
    line_col = colors.HexColor('#CBD5E1')
    font_reg, font_bold, _ = _font_pair(style.get('font_family'))
    radius = 4 if style.get('border_style') == 'rounded' else 0
    opts = style.get('optional_fields') or {}

    compact = w < 130 * mm  # A6
    pad = 6 * mm if compact else 9 * mm
    inner_x = ox + pad
    inner_w = w - 2 * pad
    y = oy + h - pad

    # Filigrane si DUPLICATA ou ANNULÉ
    if badge_text in ('DUPLICATA', 'ANNULÉ'):
        c.saveState()
        c.translate(ox + w / 2.0, oy + h / 2.0)
        c.rotate(28)
        c.setFillColor(colors.HexColor('#DC2626') if badge_text == 'ANNULÉ' else colors.HexColor('#0F766E'))
        try:
            c.setFillAlpha(0.09)
        except Exception:
            pass
        c.setFont(font_bold, 28 if compact else 42)
        c.drawCentredString(0, 0, badge_text)
        c.restoreState()

    # 1. En-tête bleu nuit
    banner_h = 16 * mm if compact else 18.5 * mm
    y = _draw_header_banner(
        c, inner_x, y, inner_w, banner_h,
        title='REÇU DE PAIEMENT',
        subtitle=style.get('header_subtitle') or 'Frais scolaires | ÉCOLE PRO AFRICA',
        badge_text='MODÈLE VIERGE' if is_blank else badge_text,
        style=style,
        logo_path=style.get('logo_path'),
    )
    y -= 4.5 * mm

    # 2. Grille d'informations (3 colonnes sur A5/A4, 2 colonnes sur A6)
    cols = 2 if compact else 3
    col_w = inner_w / cols
    lbl_sz = 6.2 if compact else 7.2
    val_sz = 7.2 if compact else 8.4
    row_gap = 7.8 * mm if compact else 9.0 * mm

    school_contact = ' | '.join(filter(None, [data.get('school_address'), data.get('school_phone')]))
    student_class = data.get('student_class', '')
    student_status = data.get('student_status', '')
    if opts.get('show_student_status', True) and student_status:
        class_statut = f"{student_class} / {student_status}".strip(' /')
    else:
        class_statut = student_class

    matricule_val = data.get('student_matricule', '')
    if opts.get('show_national_matricule', True) and data.get('student_national_matricule'):
        matricule_val = f"{matricule_val} ({data['student_national_matricule']})".strip()

    meta_fields = [
        ('Établissement', data.get('school_name', '')),
        ('Reçu n°', data.get('document_number', '')),
        ('Année scolaire', data.get('academic_year', '')),
        ('Adresse / téléphone', school_contact),
        ('Date et heure', data.get('payment_datetime', '')),
        ('Matricule élève', matricule_val),
        ("Nom et prénoms de l'élève", data.get('student_name', '')),
        ('Classe / statut', class_statut),
    ]
    if opts.get('show_payer_info', True):
        meta_fields.append(('Payeur / lien', data.get('payer_info', '')))

    for idx, (label, val) in enumerate(meta_fields):
        col = idx % cols
        row = idx // cols
        fx = inner_x + col * col_w
        fy = y - row * row_gap
        c.setFont(font_bold, lbl_sz)
        c.setFillColor(muted)
        c.drawString(fx, fy, label)
        c.setFont(font_reg, val_sz)
        c.setFillColor(dark)
        val_str = '' if is_blank else str(val or '—')
        _receipt_text(c, fx, fy - (3.3 * mm), val_str, font_reg, val_sz, col_w - 4 * mm)
        c.setStrokeColor(colors.HexColor('#E2E8F0'))
        c.setLineWidth(0.5)
        c.line(fx, fy - (4.6 * mm), fx + col_w - 4 * mm, fy - (4.6 * mm))

    num_meta_rows = (len(meta_fields) + cols - 1) // cols
    y -= num_meta_rows * row_gap + 2 * mm

    # 3. Tableau des frais (bandeau vert turquoise)
    tbl_hdr_h = 6.5 * mm if compact else 7.5 * mm
    c.setFillColor(secondary)
    c.roundRect(inner_x, y - tbl_hdr_h, inner_w, tbl_hdr_h, radius, fill=1, stroke=0)

    c.setFillColor(colors.white)
    c.setFont(font_bold, 6.8 if compact else 8.0)
    c_nature = inner_x + 3 * mm
    c_du = inner_x + inner_w * 0.57
    c_verse = inner_x + inner_w * 0.77
    c_solde = inner_x + inner_w - 3 * mm
    hdr_ty = y - tbl_hdr_h + (2.1 * mm)
    c.drawString(c_nature, hdr_ty, 'Nature des frais')
    c.drawRightString(c_du, hdr_ty, 'Dû (F CFA)')
    c.drawRightString(c_verse, hdr_ty, 'Versé (F CFA)')
    c.drawRightString(c_solde, hdr_ty, 'Solde (F CFA)')
    y -= tbl_hdr_h

    fee_lines = _receipt_rows(data)
    if is_blank:
        fee_lines = [{'label': '', 'due': '', 'paid': '', 'balance': ''} for _ in range(3)]
    elif not opts.get('show_fee_breakdown', True) and fee_lines:
        fee_lines = [{
            'label': data.get('payment_type_label', 'Frais scolaires'),
            'due': data.get('total_due', 0),
            'paid': data.get('amount_paid', 0),
            'balance': data.get('remaining_balance', 0),
        }]

    row_h = 5.5 * mm if compact else 6.5 * mm
    for idx, line in enumerate(fee_lines[:5]):
        if idx % 2 == 0:
            c.setFillColor(colors.HexColor('#F8FAFC'))
            c.rect(inner_x, y - row_h, inner_w, row_h, fill=1, stroke=0)
        c.setStrokeColor(colors.HexColor('#E2E8F0'))
        c.setLineWidth(0.4)
        c.line(inner_x, y - row_h, inner_x + inner_w, y - row_h)

        ty = y - row_h + (1.8 * mm)
        c.setFillColor(dark)
        c.setFont(font_reg, 6.8 if compact else 8.0)
        if not is_blank:
            _receipt_text(c, c_nature, ty, line.get('label'), font_reg, 6.8 if compact else 8, inner_w * .38)
            c.setFont(font_reg, 6.8 if compact else 8.0)
            c.drawRightString(c_du, ty, format_fcfa(line.get('due', 0)))
            c.drawRightString(c_verse, ty, format_fcfa(line.get('paid', 0)))
            c.drawRightString(c_solde, ty, format_fcfa(line.get('balance', 0)))
        y -= row_h

    y -= 2.5 * mm

    # 4. Bandeau Total payé ce jour + Solde
    tot_h = 7.5 * mm if compact else 8.5 * mm
    c.setFillColor(accent_bg)
    c.roundRect(inner_x, y - tot_h, inner_w, tot_h, radius, fill=1, stroke=0)
    tot_ty = y - tot_h + (2.4 * mm)
    c.setFont(font_bold, 7.5 if compact else 9.0)
    c.setFillColor(secondary)
    c.drawString(c_nature, tot_ty, 'Total payé ce jour')
    c.setFillColor(dark)
    if not is_blank:
        c.drawRightString(c_verse - 2 * mm, tot_ty, format_fcfa(data.get('amount_paid', 0), with_currency=True))
    c.setFillColor(secondary)
    c.drawString(c_verse + 1 * mm, tot_ty, 'Solde :')
    c.setFillColor(dark)
    if not is_blank:
        c.drawRightString(c_solde, tot_ty, format_fcfa(data.get('remaining_balance', 0)))
    y -= tot_h + 4 * mm

    # 5. Montant en lettres + Mode / Échéance / Caissier + QR Code à droite
    qr_size = (16 * mm if compact else 21 * mm) if (opts.get('show_qr_code', True) and verify_url and not is_blank) else 0
    info_w = inner_w - (qr_size + 4 * mm if qr_size else 0)
    half_w = info_w * 0.56

    if opts.get('show_amount_in_words', True):
        c.setFont(font_bold, lbl_sz)
        c.setFillColor(muted)
        c.drawString(inner_x, y, 'Montant en toutes lettres')
        words = '' if is_blank else (data.get('amount_in_words') or amount_to_fcfa_words(data.get('amount_paid', 0)))
        _draw_wrapped_text(c, words, inner_x, y - 3.4 * mm, half_w - 3 * mm, font_reg, val_sz - 0.3, line_height=3.4 * mm)

    c.setFont(font_bold, lbl_sz)
    c.setFillColor(muted)
    c.drawString(inner_x + half_w, y, 'Mode / référence paiement')
    c.setFont(font_reg, val_sz)
    c.setFillColor(dark)
    mode_ref = '' if is_blank else f"{data.get('payment_method', '')} / {data.get('payment_reference', '')}".strip(' /')
    _receipt_text(c, inner_x + half_w, y - 3.4 * mm, mode_ref, font_reg, val_sz, info_w - half_w)

    # QR Code
    if qr_size:
        qr_img = _build_qr_image_reader(verify_url)
        qr_x = inner_x + inner_w - qr_size
        qr_y = y - qr_size + 2 * mm
        c.drawImage(qr_img, qr_x, qr_y, width=qr_size, height=qr_size)
        c.setFont(font_reg, 5.2)
        c.setFillColor(muted)
        c.drawCentredString(qr_x + qr_size / 2.0, qr_y - 2.3 * mm, 'Vérification QR')

    y -= 10.5 * mm

    if opts.get('show_next_due_date', True):
        c.setFont(font_bold, lbl_sz)
        c.setFillColor(muted)
        c.drawString(inner_x, y, 'Échéance suivante')
        c.setFont(font_reg, val_sz)
        c.setFillColor(dark)
        c.drawString(inner_x, y - 3.4 * mm, '' if is_blank else str(data.get('next_due_date') or 'Soldé / N/A'))

    if opts.get('show_cashier_name', True):
        c.setFont(font_bold, lbl_sz)
        c.setFillColor(muted)
        c.drawString(inner_x + half_w, y, 'Agent encaisseur')
        c.setFont(font_reg, val_sz)
        c.setFillColor(dark)
        c.drawString(inner_x + half_w, y - 3.4 * mm, '' if is_blank else str(data.get('cashier_name') or '—')[:30])

    y -= 9 * mm

    # Observations (surtout visible en A5 Portrait / A4)
    obs = data.get('observations', '')
    if opts.get('show_observations', True) and (obs or h > 165 * mm):
        obs_h = 11 * mm if h > 165 * mm else 7.5 * mm
        if y - obs_h > oy + 20 * mm:
            c.setFillColor(colors.HexColor('#F1F5F9'))
            c.roundRect(inner_x, y - obs_h, info_w, obs_h, radius, fill=1, stroke=0)
            c.setFont(font_bold, lbl_sz)
            c.setFillColor(muted)
            c.drawString(inner_x + 2.5 * mm, y - 3.2 * mm, 'Observations')
            if obs and not is_blank:
                _draw_wrapped_text(c, obs[:180], inner_x + 2.5 * mm, y - 6.5 * mm, info_w - 5 * mm, font_reg, val_sz - 0.5)

    # 6. Signatures, Cachet & Pied de page
    footer_y = oy + pad + 2 * mm
    sig_y = footer_y + 7.5 * mm

    # Cachet / signature image côté établissement
    if opts.get('show_stamp', True) and not is_blank:
        stamp_img = _safe_image_reader(style.get('stamp_path'))
        if stamp_img:
            st_sz = 14 * mm if compact else 18 * mm
            c.drawImage(
                stamp_img,
                inner_x + inner_w * 0.65, sig_y + 1 * mm,
                width=st_sz, height=st_sz,
                preserveAspectRatio=True, mask='auto',
            )
        sig_img = _safe_image_reader(style.get('signature_path'))
        if sig_img:
            c.drawImage(
                sig_img,
                inner_x + inner_w * 0.52, sig_y + 1.5 * mm,
                width=24 * mm, height=10 * mm,
                preserveAspectRatio=True, mask='auto',
            )

    c.setStrokeColor(line_col)
    c.setLineWidth(0.6)
    if opts.get('show_payer_signature', True):
        c.line(inner_x, sig_y, inner_x + inner_w * 0.42, sig_y)
        c.setFont(font_reg, 6.2 if compact else 7.0)
        c.setFillColor(muted)
        c.drawString(inner_x, sig_y - 3.2 * mm, 'Signature du payeur (facultative)')

    c.line(inner_x + inner_w * 0.50, sig_y, inner_x + inner_w, sig_y)
    c.setFont(font_reg, 6.2 if compact else 7.0)
    c.setFillColor(muted)
    c.drawString(inner_x + inner_w * 0.50, sig_y - 3.2 * mm, 'Signature et cachet établissement')

    # Ligne pied de page
    c.setStrokeColor(colors.HexColor('#E2E8F0'))
    c.line(inner_x, footer_y + 1.5 * mm, inner_x + inner_w, footer_y + 1.5 * mm)
    c.setFont(font_reg, 5.6 if compact else 6.4)
    c.setFillColor(muted)
    footer_note = style.get('footer_legal_note') or "Document officiel de paiement. Conserver une copie."
    c.drawString(inner_x, footer_y - 1.5 * mm, footer_note[:105])


def _render_thermal_receipt(data, style, paper_format='THERMAL_80', badge_text='ORIGINAL', verify_url=''):
    """Génère un ticket thermique 80 mm ou 58 mm proprement formaté."""
    is_58 = paper_format == 'THERMAL_58'
    width = (58 if is_58 else 80) * mm
    height = 175 * mm
    pad = 3.5 * mm if is_58 else 4.5 * mm
    inner_w = width - 2 * pad
    font_reg, font_bold, _ = _font_pair(style.get('font_family') or 'Courier')
    opts = style.get('optional_fields') or {}

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    y = height - 6 * mm
    cx = width / 2.0

    c.setFillColor(_hex_color(style.get('primary_color'), '#163A50'))
    c.setFont(font_bold, 8.5 if is_58 else 10.0)
    c.drawCentredString(cx, y, (data.get('school_name') or 'ÉCOLE PRO AFRICA')[:28])
    y -= 4.0 * mm

    c.setFillColor(colors.HexColor('#334155'))
    c.setFont(font_reg, 6.2 if is_58 else 7.2)
    if data.get('school_address'):
        c.drawCentredString(cx, y, str(data['school_address'])[:34])
        y -= 3.2 * mm
    if data.get('school_phone'):
        c.drawCentredString(cx, y, str(data['school_phone'])[:34])
        y -= 3.5 * mm

    c.setDash(2, 2)
    c.line(pad, y, width - pad, y)
    c.setDash()
    y -= 4.2 * mm

    c.setFillColor(_hex_color(style.get('secondary_color'), '#008073'))
    c.setFont(font_bold, 8.0 if is_58 else 9.2)
    c.drawCentredString(cx, y, f"REÇU DE PAIEMENT ({badge_text})")
    y -= 4.0 * mm

    c.setFillColor(colors.black)
    c.setFont(font_reg, 6.5 if is_58 else 7.5)
    meta_rows = [
        ('N°', data.get('document_number', '')),
        ('Date', data.get('payment_datetime', '')),
        ('Année', data.get('academic_year', '')),
        ('Élève', data.get('student_name', '')),
        ('Matr.', data.get('student_matricule', '')),
        ('Classe', f"{data.get('student_class', '')} {data.get('student_status', '')}".strip()),
        ('Mode', data.get('payment_method', '')),
        ('Réf.', data.get('payment_reference', '')),
        ('Caissier', data.get('cashier_name', '')),
    ]
    for k, v in meta_rows:
        c.setFont(font_bold, 6.2 if is_58 else 7.0)
        c.drawString(pad, y, f"{k}:")
        c.setFont(font_reg, 6.2 if is_58 else 7.0)
        c.drawRightString(width - pad, y, str(v or '—')[:24 if is_58 else 30])
        y -= 3.6 * mm

    y -= 1 * mm
    c.setDash(2, 2)
    c.line(pad, y, width - pad, y)
    c.setDash()
    y -= 4.0 * mm

    # Lignes de frais
    c.setFont(font_bold, 6.5 if is_58 else 7.5)
    c.drawString(pad, y, 'Frais')
    c.drawRightString(width - pad, y, 'Versé (F)')
    y -= 3.5 * mm
    c.setFont(font_reg, 6.2 if is_58 else 7.2)
    for line in _receipt_rows(data):
        c.drawString(pad, y, str(line.get('label', ''))[:18 if is_58 else 24])
        c.drawRightString(width - pad, y, format_fcfa(line.get('paid', 0)))
        y -= 3.5 * mm

    y -= 1 * mm
    c.setDash(2, 2)
    c.line(pad, y, width - pad, y)
    c.setDash()
    y -= 4.5 * mm

    c.setFont(font_bold, 7.8 if is_58 else 9.0)
    c.drawString(pad, y, 'TOTAL PAYÉ')
    c.drawRightString(width - pad, y, format_fcfa(data.get('amount_paid', 0), with_currency=True))
    y -= 4.2 * mm

    c.setFont(font_reg, 6.5 if is_58 else 7.5)
    c.drawString(pad, y, 'Reste à payer')
    c.drawRightString(width - pad, y, format_fcfa(data.get('remaining_balance', 0), with_currency=True))
    y -= 4.5 * mm

    if opts.get('show_amount_in_words', True):
        words = data.get('amount_in_words') or amount_to_fcfa_words(data.get('amount_paid', 0))
        y = _draw_wrapped_text(c, words, pad, y, inner_w, font_reg, 5.8 if is_58 else 6.6, line_height=3.0 * mm)
        y -= 2 * mm

    if opts.get('show_qr_code', True) and verify_url:
        qr_sz = 20 * mm if is_58 else 24 * mm
        qr_img = _build_qr_image_reader(verify_url)
        c.drawImage(qr_img, cx - qr_sz / 2.0, y - qr_sz, width=qr_sz, height=qr_sz)
        y -= qr_sz + 3.5 * mm

    c.setFont(font_reg, 5.5 if is_58 else 6.2)
    c.setFillColor(colors.HexColor('#64748B'))
    c.drawCentredString(cx, max(6 * mm, y), 'Merci pour votre confiance — ÉCOLE PRO AFRICA')

    c.showPage()
    c.save()
    return buf.getvalue()


def render_receipt_pdf(data, style, paper_format=None, badge_text='ORIGINAL', verify_url='', is_blank=False, two_up_a5_on_a4=False):
    """Génère un reçu de paiement PDF dans le format demandé (ou 2x A5 sur A4)."""
    fmt = paper_format or style.get('paper_format') or 'A5_LANDSCAPE'

    if fmt in ('THERMAL_80', 'THERMAL_58'):
        return _render_thermal_receipt(data, style, paper_format=fmt, badge_text=badge_text, verify_url=verify_url)

    if two_up_a5_on_a4:
        return render_two_up_a5_on_a4(
            [(data, badge_text, verify_url), (data, 'SOUCHE ÉCOLE / DUPLICATA' if badge_text == 'ORIGINAL' else badge_text, verify_url)],
            style=style,
            is_blank=is_blank,
        )

    page_w, page_h = _get_page_dimensions(fmt)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(page_w, page_h))
    c.setTitle(f"Reçu {data.get('document_number', '')}")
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
    fmt = paper_format or style.get('paper_format') or 'A4_PORTRAIT'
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
        c.setFillColor(fill)
        c.setStrokeColor(line)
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
        c.setFillColor(color)
        offset = {'left': 0, 'center': .5, 'right': 1}[align]
        draw = {'left': c.drawString, 'center': c.drawCentredString, 'right': c.drawRightString}[align]
        draw(pad+(x+w*offset)*span, height-pad-middle*unit-fs*.33, value)

    def picture(image, x, top, w, h):
        if image:
            c.drawImage(image, pad+x*span, height-pad-(top+h)*unit, w*span, h*unit,
                        preserveAspectRatio=True, anchor='c', mask='auto')

    def money(key):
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
    if show('employer_charges'):
        rows.append(('Autres charges patronales', '', '', '', '', 'other_employer_charges'))
    rows.append(('TOTAL', '', '', 'gross_salary', 'total_deductions', 'total_employer_charges'))
    edges = [0, .297, .441, .545, .691, .837, 1] if show('employer_charges') else [0, .34, .51, .64, .82, 1]
    header = ['Rubrique', 'Base / Qté', 'Taux salarié', 'Gains', 'Retenues', 'Part employeur']
    row_h = 352/len(rows)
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
            text(a+.011, y+h/2, b-a-.022, values[j], .92 if not idx else 1,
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
    if badge in ('DUPLICATA', 'ANNULÉ'):
        _draw_watermark(c, width, height, badge, '#DC2626' if badge == 'ANNULÉ' else '#0F766E')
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
