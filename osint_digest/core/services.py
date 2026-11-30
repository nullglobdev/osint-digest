"""Organization-defined, literal service relevance filters (not asset scanning)."""
import hashlib
import json
import re
import unicodedata


def selection(values):
    get = values.get if isinstance(values, dict) else lambda k, d: getattr(values, k, d)
    catalog, selected = get('services', []), get('selected_services', [])
    if not isinstance(catalog, list) or len(catalog) > 100:
        raise ValueError('Services must be a list of at most 100 entries.')
    names = set()
    for service in catalog:
        if not isinstance(service, dict) or set(service) != {'name', 'keywords'}:
            raise ValueError('Each service needs a name and keywords.')
        name, words = service['name'], service['keywords']
        if not valid_text(name, 80) or name.casefold() in names:
            raise ValueError('Service names must be unique, trimmed printable text (1-80 characters).')
        names.add(name.casefold())
        if (not isinstance(words, list) or not 1 <= len(words) <= 30
                or any(not valid_text(w, 100) for w in words)
                or len({w.casefold() for w in words}) != len(words)):
            raise ValueError('Each service needs 1-30 unique, trimmed keywords (1-100 characters each).')
    if (not isinstance(selected, list) or any(not isinstance(s, str) for s in selected)
            or len(set(selected)) != len(selected)
            or not set(selected).issubset({s['name'] for s in catalog})):
        raise ValueError('Select each service at most once, from the saved catalog.')
    return {'services': catalog, 'selected_services': selected}


def valid_text(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value == value.strip() and all(c.isprintable() for c in value)


def signature(values):
    values = selection(values)
    active = sorted((s for s in values['services'] if s['name'] in values['selected_services']), key=lambda s: s['name'])
    return hashlib.sha256(json.dumps(active, sort_keys=True).encode()).hexdigest() if active else ''


def classify(text, values):
    text = unicodedata.normalize('NFKC', text).casefold()
    return {s['name']: [w for w in s['keywords'] if re.search(r'(?<!\w)' + re.escape(unicodedata.normalize('NFKC', w).casefold()) + r'(?!\w)', text)]
            for s in values['services']}


def matches(found, values):
    return not values['selected_services'] or any(found.get(name) for name in values['selected_services'])
