"""Secret-safe views and explicit credential edits for the local settings portal."""
from copy import deepcopy
from osint_digest.core.providers import PROVIDERS, KEY_ENV
from osint_digest.server.settings import SettingsError, webhook_id


def connection_view(config):
    return {
        'provider': config['provider'], 'ollama_url': config['ollama_url'],
        'providers': PROVIDERS,
        'profiles': {p: {'model': config['profiles'].get(p, {}).get('model', ''),
                         'allow_paid': config['profiles'].get(p, {}).get('allow_paid', False),
                         'key_saved': bool(config['profiles'].get(p, {}).get('api_key'))}
                     for p in (*KEY_ENV, 'ollama')},
        'webhooks': [{'id': webhook_id(w['url']), 'name': w['name'], 'enabled': w['enabled']}
                     for w in config['webhooks']],
    }


def secret_edit(action, value, current):
    if action not in ('keep', 'replace', 'remove') or not isinstance(value, str):
        raise SettingsError('Choose keep, replace, or remove for each credential.')
    if action == 'replace':
        if not value:
            raise SettingsError('Enter the replacement credential before saving.')
        return value
    if value:
        raise SettingsError('Select replace to save a newly entered credential.')
    return current if action == 'keep' else ''


def apply_connection(config, changes):
    """Return a new config; never expose old secrets or mutate before validation."""
    if not isinstance(changes, dict) or set(changes) != {'provider', 'ollama_url', 'profiles', 'webhooks'}:
        raise SettingsError('Invalid connection settings.')
    profiles, targets = changes['profiles'], changes['webhooks']
    if not isinstance(profiles, dict) or set(profiles) != {*KEY_ENV, 'ollama'} or not isinstance(targets, list):
        raise SettingsError('Invalid provider profiles or Discord destinations.')
    result = deepcopy(config)
    result['provider'], result['ollama_url'] = changes['provider'], changes['ollama_url']
    for provider, profile in profiles.items():
        if not isinstance(profile, dict) or set(profile) != {'model', 'allow_paid', 'key_action', 'key_value'}:
            raise SettingsError('Invalid provider profile edit.')
        old = result['profiles'].get(provider, {})
        key = secret_edit(profile['key_action'], profile['key_value'], old.get('api_key', ''))
        if provider == 'ollama' and key:
            raise SettingsError('Ollama does not use a cloud API key.')
        result['profiles'][provider] = {'model': profile['model'], 'allow_paid': profile['allow_paid'], 'api_key': key}
    existing = {webhook_id(w['url']): w for w in config['webhooks']}
    used, result['webhooks'] = set(), []
    for target in targets:
        if not isinstance(target, dict) or set(target) != {'id', 'name', 'enabled', 'url_action', 'url_value'}:
            raise SettingsError('Invalid Discord destination edit.')
        identity = target['id']
        if identity is not None and (not isinstance(identity, str) or identity not in existing or identity in used):
            raise SettingsError('Unknown or repeated Discord destination. Reload settings.')
        if identity is not None:
            used.add(identity)
        if target['url_action'] not in ('keep', 'replace'):
            raise SettingsError('Remove the destination row to remove a webhook.')
        url = secret_edit(target['url_action'], target['url_value'], existing.get(identity, {}).get('url', ''))
        result['webhooks'].append({'name': target['name'], 'enabled': target['enabled'], 'url': url})
    return result
