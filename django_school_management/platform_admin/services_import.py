"""
Service d'importation en masse et idempotente des établissements depuis un partage web
Google Sheets publié au format CSV (ex: référentiel MENA/DESPS 3 500+ établissements).

Conçu pour être :
- Rapide (bulk_create / bulk_update par lots de 500, sans N+1)
- Idempotent (ré-importer ne crée jamais de doublon)
- Sécurisé (validation stricte de l'URL Google Sheets anti-SSRF + journalisation PlatformAuditEvent)
- Testable hors-ligne (paramètre `csv_text` accepté directement)
"""

import csv
import io
import random
import re
import urllib.parse
import urllib.request

from django.core.exceptions import ValidationError
from django.db import transaction

from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import SchoolAccessCode

from .models import TenantQuota
from .services import log_platform_audit

DEFAULT_GOOGLE_SHEET_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/e/"
    "2PACX-1vSta2kE0zTGh5SPHm7bGb-VM2QqsXS5OGQPsLKUR3clj_ehzBStMmTQFz8Yl-EpnA/"
    "pub?gid=1982149595&single=true&output=csv"
)

ALLOWED_SHEET_HOSTS = {
    "docs.google.com",
    "spreadsheets.google.com",
}


def normalize_google_sheet_csv_url(url):
    """
    Valide et normalise une URL de partage Google Sheets vers un flux CSV sécurisé.
    Empêche tout appel SSRF vers des hôtes internes ou non autorisés.
    """
    raw = (url or "").strip()
    if not raw:
        raise ValidationError("Veuillez renseigner l'URL du partage web Google Sheets.")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("https", "http"):
        raise ValidationError("L'URL doit commencer par https://.")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_SHEET_HOSTS:
        raise ValidationError(
            "Seuls les liens officiels Google Sheets (docs.google.com/spreadsheets/...) sont autorisés."
        )
    if "/spreadsheets/" not in parsed.path:
        raise ValidationError("Le lien fourni ne correspond pas à une feuille Google Sheets valide.")

    # Si lien classique /edit, convertir vers /export?format=csv
    if "/edit" in parsed.path and "output=csv" not in parsed.query:
        base_path = parsed.path.split("/edit")[0] + "/export"
        gid_match = re.search(r"gid=(\d+)", parsed.fragment or parsed.query)
        q = "format=csv" + (f"&gid={gid_match.group(1)}" if gid_match else "")
        return urllib.parse.urlunparse(("https", host, base_path, "", q, ""))

    # Si lien /pub sans output=csv, ajouter output=csv
    if "/pub" in parsed.path and "output=csv" not in parsed.query:
        sep = "&" if parsed.query else ""
        return urllib.parse.urlunparse(("https", host, parsed.path, "", f"{parsed.query}{sep}output=csv", ""))

    return raw


def fetch_google_sheet_csv_text(url, timeout=25):
    """Télécharge le contenu CSV depuis un lien Google Sheets validé."""
    safe_url = normalize_google_sheet_csv_url(url)
    req = urllib.request.Request(
        safe_url,
        headers={
            "User-Agent": "EcoleProAfrica-SuperAdmin-Importer/1.0",
            "Accept": "text/csv,text/plain,*/*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_bytes = resp.read()
    except Exception as exc:
        raise ValidationError(f"Impossible de télécharger le Google Sheet CSV : {exc}")
    return raw_bytes.decode("utf-8-sig", errors="replace")


def _norm_header(h):
    txt = (h or "").strip().upper()
    txt = re.sub(r"[.\s_\-']+", "", txt)
    return txt


def parse_schools_csv(csv_text, drena_filter="", type_filter=""):
    """
    Parse le CSV Google Sheets en liste structurée d'établissements.
    Gère les variantes d'en-têtes (DRENA, COMMUNE, CODE ETAB., ETABLISSEMENT, TYPE ETAB.).
    """
    if not csv_text or not csv_text.strip():
        raise ValidationError("Le fichier CSV récupéré est vide.")

    reader = csv.reader(io.StringIO(csv_text))
    rows = list(reader)
    if len(rows) < 2:
        raise ValidationError("Le Google Sheet ne contient aucune donnée d'établissement.")

    headers = rows[0]
    norm_headers = [_norm_header(h) for h in headers]

    def _find_col(candidates):
        for idx, nh in enumerate(norm_headers):
            for c in candidates:
                if c in nh:
                    return idx
        return None

    col_name = _find_col(["ETABLISSEMENT", "ECOLE", "NOM", "INSTITUTE"])
    col_code = _find_col(["CODEETAB", "CODE", "MATRICULE"])
    col_drena = _find_col(["DRENA", "REGION", "DIRECTION"])
    col_commune = _find_col(["COMMUNE", "VILLE", "LOCALITE"])
    col_type = _find_col(["TYPEETAB", "TYPE", "STATUT"])

    if col_name is None:
        raise ValidationError(
            f"Colonne 'ETABLISSEMENT' introuvable dans l'en-tête CSV : {headers}"
        )

    drena_f = (drena_filter or "").strip().upper()
    type_f = (type_filter or "").strip().upper()

    parsed_rows = []
    drenas_set = set()
    types_set = set()

    for line_no, row in enumerate(rows[1:], start=2):
        if not row or all(not (c or "").strip() for c in row):
            continue
        name = (row[col_name] if col_name < len(row) else "").strip()
        name = re.sub(r"\s+", " ", name)
        if not name:
            continue

        code_etab = (row[col_code] if (col_code is not None and col_code < len(row)) else "").strip()
        drena = (row[col_drena] if (col_drena is not None and col_drena < len(row)) else "").strip().upper()
        commune = (row[col_commune] if (col_commune is not None and col_commune < len(row)) else "").strip().upper()
        type_etab = (row[col_type] if (col_type is not None and col_type < len(row)) else "").strip().upper()

        if drena:
            drenas_set.add(drena)
        if type_etab:
            types_set.add(type_etab)

        if drena_f and drena != drena_f:
            continue
        if type_f and type_etab != type_f:
            continue

        parsed_rows.append({
            "line": line_no,
            "name": name[:255],
            "code_etab": code_etab[:20],
            "drena": drena,
            "commune": commune,
            "type_etab": type_etab,
        })

    return {
        "headers": headers,
        "total_csv_rows": len(rows) - 1,
        "matched_count": len(parsed_rows),
        "rows": parsed_rows,
        "drenas": sorted(drenas_set),
        "types": sorted(types_set),
    }


def _allocate_short_code(used_codes):
    """Alloue un code 4 chiffres unique (préservant les zéros initiaux) ou un code alternatif si saturé."""
    for _ in range(30):
        candidate = f"{random.randint(0, 9999):04d}"
        if candidate not in used_codes:
            used_codes.add(candidate)
            return candidate
    for i in range(10000):
        candidate = f"{i:04d}"
        if candidate not in used_codes:
            used_codes.add(candidate)
            return candidate
    # Capacité 4 chiffres saturée -> code alternatif 6 chiffres
    while True:
        candidate = f"E{random.randint(100000, 999999)}"
        if candidate not in used_codes:
            used_codes.add(candidate)
            return candidate


def extract_mena_code(description):
    """Extrait le Code Étab. officiel MENA stocké dans InstituteProfile.description."""
    if not description:
        return ""
    m = re.search(r"Code MENA:\s*([A-Za-z0-9\-]+)", str(description))
    if not m:
        return ""
    val = m.group(1).strip()
    return "" if val.upper() == "N/A" else val


def import_schools_from_google_sheet(
    actor,
    url=None,
    csv_text=None,
    code_mode="auto4",
    default_active=True,
    update_existing=True,
    drena_filter="",
    type_filter="",
    limit=None,
    dry_run=False,
):
    """
    Importe (ou prévisualise si `dry_run=True`) les établissements depuis un Google Sheet CSV.
    Règle métier stricte :
    - Le CODE ETAB. officiel (ex: '000190') est conservé comme référence ministérielle (Code MENA).
    - Le code d'accès unique de connexion est TOUJOURS un code de 4 chiffres distinct
      ('0000'..'9999', préservant les zéros initiaux, ou code alternatif si capacité 10 000 saturée).
    """
    if csv_text is None:
        csv_text = fetch_google_sheet_csv_text(url or DEFAULT_GOOGLE_SHEET_CSV_URL)

    parsed = parse_schools_csv(csv_text, drena_filter=drena_filter, type_filter=type_filter)
    rows = parsed["rows"]
    if limit and int(limit) > 0:
        rows = rows[: int(limit)]

    if dry_run:
        return {
            "dry_run": True,
            "total_csv_rows": parsed["total_csv_rows"],
            "matched_count": parsed["matched_count"],
            "preview_rows": rows[:25],
            "drenas": parsed["drenas"],
            "types": parsed["types"],
            "headers": parsed["headers"],
        }

    # Pré-charger les existants en mémoire pour éviter tout N+1 sur 3 557 lignes
    existing_by_mena = {}
    existing_by_name = {}
    used_codes = set()

    for inst in InstituteProfile.objects.all().only("id", "name", "school_code", "motto", "description", "active", "country"):
        if inst.school_code:
            used_codes.add(inst.school_code.strip())
        mena = extract_mena_code(inst.description)
        if mena:
            existing_by_mena[mena.upper()] = inst
        existing_by_name[inst.name.strip().upper()] = inst

    for c in SchoolAccessCode.objects.values_list("access_code", flat=True):
        if c:
            used_codes.add(c.strip())

    to_create_insts = []
    to_update_insts = []
    seen_in_batch_names = set()
    seen_in_batch_mena = set()

    created_count = 0
    updated_count = 0
    skipped_count = 0
    errors = []

    for r in rows:
        name = r["name"]
        name_key = name.upper()
        official_code = r["code_etab"]
        drena = r["drena"]
        commune = r["commune"]
        type_etab = r["type_etab"]

        meta_parts = [
            p for p in (
                f"Code Étab. {official_code}" if official_code else "",
                f"DRENA {drena}" if drena else "",
                commune,
                type_etab,
            ) if p
        ]
        motto = " • ".join(meta_parts)
        description = (
            f"Code MENA: {official_code or 'N/A'} | DRENA: {drena or 'N/A'} | "
            f"Commune: {commune or 'N/A'} | Type: {type_etab or 'N/A'}"
        )

        # Déterminer si l'école existe déjà (par Code MENA officiel ou par nom exact)
        existing = None
        if official_code and official_code.upper() in existing_by_mena:
            existing = existing_by_mena[official_code.upper()]
        elif name_key in existing_by_name:
            existing = existing_by_name[name_key]

        if existing is not None:
            if update_existing:
                changed = False
                if existing.name != name:
                    existing.name = name
                    changed = True
                if motto and existing.motto != motto:
                    existing.motto = motto
                    changed = True
                if existing.description != description:
                    existing.description = description
                    changed = True
                if not existing.country:
                    existing.country = "CI"
                    changed = True
                if changed:
                    to_update_insts.append(existing)
                    updated_count += 1
                else:
                    skipped_count += 1
            else:
                skipped_count += 1
            continue

        # Éviter les doublons au sein du même CSV
        if name_key in seen_in_batch_names or (official_code and official_code.upper() in seen_in_batch_mena):
            skipped_count += 1
            continue
        seen_in_batch_names.add(name_key)
        if official_code:
            seen_in_batch_mena.add(official_code.upper())

        # Le code d'accès unique de 4 chiffres est TOUJOURS distinct du Code Étab. MENA
        chosen_code = _allocate_short_code(used_codes)

        to_create_insts.append(
            InstituteProfile(
                name=name,
                school_code=chosen_code,
                country="CI",
                motto=motto,
                description=description,
                active=bool(default_active),
                created_by=actor if getattr(actor, "is_authenticated", False) else None,
            )
        )

    with transaction.atomic():
        if to_create_insts:
            InstituteProfile.objects.bulk_create(to_create_insts, batch_size=100)
            created_count = len(to_create_insts)

            # Récupérer les IDs fraîchement créés par lots (évite les requêtes IN géantes avec debug_toolbar)
            created_codes = [i.school_code for i in to_create_insts if i.school_code]
            fresh_insts = []
            for start in range(0, len(created_codes), 400):
                chunk = created_codes[start:start + 400]
                fresh_insts.extend(
                    InstituteProfile.objects.filter(school_code__in=chunk).only("id", "school_code", "active")
                )
            fresh_ids = [i.pk for i in fresh_insts]
            existing_code_inst_ids = set()
            existing_quota_inst_ids = set()
            for start in range(0, len(fresh_ids), 400):
                id_chunk = fresh_ids[start:start + 400]
                existing_code_inst_ids.update(
                    SchoolAccessCode.objects.filter(institute_id__in=id_chunk).values_list("institute_id", flat=True)
                )
                existing_quota_inst_ids.update(
                    TenantQuota.objects.filter(institute_id__in=id_chunk).values_list("institute_id", flat=True)
                )

            access_codes_bulk = []
            quotas_bulk = []
            for inst in fresh_insts:
                if inst.pk not in existing_code_inst_ids:
                    access_codes_bulk.append(
                        SchoolAccessCode(
                            institute=inst,
                            access_code=inst.school_code,
                            status=SchoolAccessCode.STATUS_ACTIVE if inst.active else SchoolAccessCode.STATUS_SUSPENDED,
                            created_by=actor if getattr(actor, "is_authenticated", False) else None,
                        )
                    )
                if inst.pk not in existing_quota_inst_ids:
                    quotas_bulk.append(TenantQuota(institute=inst))

            if access_codes_bulk:
                SchoolAccessCode.objects.bulk_create(access_codes_bulk, batch_size=100, ignore_conflicts=True)
            if quotas_bulk:
                TenantQuota.objects.bulk_create(quotas_bulk, batch_size=100, ignore_conflicts=True)

        if to_update_insts:
            InstituteProfile.objects.bulk_update(
                to_update_insts, ["name", "motto", "description", "country"], batch_size=100
            )

    log_platform_audit(
        actor=actor,
        action="tenant.import_google_sheet",
        scope="G",
        result="allowed",
        metadata={
            "url": (url or DEFAULT_GOOGLE_SHEET_CSV_URL)[:255],
            "code_mode": code_mode,
            "drena_filter": drena_filter,
            "type_filter": type_filter,
            "created": created_count,
            "updated": updated_count,
            "skipped": skipped_count,
            "total_processed": len(rows),
        },
    )

    return {
        "dry_run": False,
        "total_csv_rows": parsed["total_csv_rows"],
        "matched_count": parsed["matched_count"],
        "processed_count": len(rows),
        "created_count": created_count,
        "updated_count": updated_count,
        "skipped_count": skipped_count,
        "errors": errors,
        "drenas": parsed["drenas"],
        "types": parsed["types"],
    }


def normalize_all_access_codes_to_4_digits(actor):
    """
    Convertit en code d'accès unique de 4 chiffres ('0000'..'9999') tout établissement
    dont le school_code / SchoolAccessCode actuel n'est pas un code 4 chiffres
    (par exemple les établissements précédemment importés avec leur Code Étab. MENA à 6 chiffres),
    sans jamais toucher au Code MENA ni aux données scolaires.
    """
    all_insts = list(InstituteProfile.objects.select_related("access_code_entry").all())
    used_codes = set()
    for inst in all_insts:
        c = (inst.school_code or "").strip()
        if len(c) == 4 and c.isdigit():
            used_codes.add(c)
        entry = getattr(inst, "access_code_entry", None)
        if entry and entry.access_code:
            ec = entry.access_code.strip()
            if len(ec) == 4 and ec.isdigit():
                used_codes.add(ec)

    insts_to_update = []
    codes_to_update = []
    codes_to_create = []

    for inst in all_insts:
        c = (inst.school_code or "").strip()
        entry = getattr(inst, "access_code_entry", None)
        ec = (entry.access_code or "").strip() if entry else ""

        if len(c) == 4 and c.isdigit() and entry and ec == c:
            continue

        new_code = c if (len(c) == 4 and c.isdigit()) else _allocate_short_code(used_codes)
        if inst.school_code != new_code:
            inst.school_code = new_code
            inst._allow_school_code_change = True
            insts_to_update.append(inst)
        if entry:
            if entry.access_code != new_code:
                entry.access_code = new_code
                codes_to_update.append(entry)
        else:
            codes_to_create.append(
                SchoolAccessCode(
                    institute=inst,
                    access_code=new_code,
                    status=SchoolAccessCode.STATUS_ACTIVE if inst.active else SchoolAccessCode.STATUS_SUSPENDED,
                    created_by=actor if getattr(actor, "is_authenticated", False) else None,
                )
            )

    with transaction.atomic():
        if insts_to_update:
            InstituteProfile.objects.bulk_update(insts_to_update, ["school_code"], batch_size=100)
        if codes_to_update:
            SchoolAccessCode.objects.bulk_update(codes_to_update, ["access_code"], batch_size=100)
        if codes_to_create:
            SchoolAccessCode.objects.bulk_create(codes_to_create, batch_size=100, ignore_conflicts=True)

    fixed_count = len(set([i.pk for i in insts_to_update] + [c.institute_id for c in codes_to_update] + [c.institute_id for c in codes_to_create]))
    if fixed_count:
        log_platform_audit(
            actor=actor,
            action="school_code.normalize_4digits",
            scope="X",
            result="allowed",
            metadata={"updated_schools": fixed_count},
        )
    return fixed_count

