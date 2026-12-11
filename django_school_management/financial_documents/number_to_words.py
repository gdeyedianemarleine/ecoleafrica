"""
Conversion automatique des montants numériques en toutes lettres (français — francs CFA)
et formatage des montants avec séparateur de milliers.
"""

from decimal import Decimal, InvalidOperation


_UNITS = [
    '', 'un', 'deux', 'trois', 'quatre', 'cinq', 'six', 'sept', 'huit', 'neuf',
    'dix', 'onze', 'douze', 'treize', 'quatorze', 'quinze', 'seize',
    'dix-sept', 'dix-huit', 'dix-neuf',
]

_TENS = [
    '', 'dix', 'vingt', 'trente', 'quarante', 'cinquante',
    'soixante', 'soixante', 'quatre-vingt', 'quatre-vingt',
]


def _under_100(n: int) -> str:
    if n < 20:
        return _UNITS[n]
    tens = n // 10
    unit = n % 10
    if tens in (7, 9):
        sub = 10 + unit
        if tens == 7 and unit == 1:
            return 'soixante et onze'
        return f"{_TENS[tens]}-{_UNITS[sub]}"
    if tens == 8:
        if unit == 0:
            return 'quatre-vingts'
        return f"quatre-vingt-{_UNITS[unit]}"
    if unit == 0:
        return _TENS[tens]
    if unit == 1:
        return f"{_TENS[tens]} et un"
    return f"{_TENS[tens]}-{_UNITS[unit]}"


def _under_1000(n: int) -> str:
    hundreds = n // 100
    rem = n % 100
    parts = []
    if hundreds == 1:
        parts.append('cent')
    elif hundreds > 1:
        if rem == 0:
            parts.append(f"{_UNITS[hundreds]} cents")
        else:
            parts.append(f"{_UNITS[hundreds]} cent")
    if rem > 0:
        parts.append(_under_100(rem))
    return ' '.join(parts)


def integer_to_french_words(n: int) -> str:
    """Convertit un entier positif ou nul en lettres françaises."""
    if n < 0:
        return f"moins {integer_to_french_words(-n)}"
    if n == 0:
        return 'zéro'

    parts = []
    billions = n // 1_000_000_000
    rem = n % 1_000_000_000
    millions = rem // 1_000_000
    rem = rem % 1_000_000
    thousands = rem // 1_000
    units = rem % 1_000

    if billions:
        label = 'milliard' if billions == 1 else 'milliards'
        parts.append(f"{_under_1000(billions)} {label}")
    if millions:
        label = 'million' if millions == 1 else 'millions'
        parts.append(f"{_under_1000(millions)} {label}")
    if thousands:
        if thousands == 1:
            parts.append('mille')
        else:
            # 'quatre-vingts' / 'deux cents' perdent leur 's' devant 'mille'
            t_words = _under_1000(thousands)
            if t_words.endswith('vingts'):
                t_words = t_words[:-1]
            elif t_words.endswith('cents'):
                t_words = t_words[:-1]
            parts.append(f"{t_words} mille")
    if units:
        parts.append(_under_1000(units))

    return ' '.join(parts).strip()


def amount_to_fcfa_words(amount, capitalize: bool = True) -> str:
    """Convertit un montant en francs CFA en toutes lettres."""
    try:
        val = int(Decimal(str(amount or 0)).to_integral_value())
    except (InvalidOperation, ValueError, TypeError):
        val = 0
    words = integer_to_french_words(abs(val))
    unit = 'franc CFA' if abs(val) <= 1 else 'francs CFA'
    text = f"{'moins ' if val < 0 else ''}{words} {unit}"
    if capitalize and text:
        text = text[0].upper() + text[1:]
    return text


def format_fcfa(amount, with_currency: bool = False) -> str:
    """Formate un montant avec séparateur d'espaces (ex: 75 000 ou 75 000 F CFA)."""
    try:
        val = int(Decimal(str(amount or 0)).to_integral_value())
    except (InvalidOperation, ValueError, TypeError):
        val = 0
    formatted = f"{val:,}".replace(',', ' ')
    return f"{formatted} F CFA" if with_currency else formatted
