"""Opt-in, loopback-only configuration portal. No collection or credential API."""
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import time

from osint_digest.core import scopes
from osint_digest.server.settings import (BusyError, SettingsError, file_lock,
                                         load_config, save_config, require_ready)

FIELDS = ('enabled', 'interval_minutes', 'per_source_limit', 'sources',
          'services', 'selected_services', *scopes.LABELS)

HTML = '''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>OSINT Digest · Local settings</title><link rel="stylesheet" href="/portal.css">
<main><header><p class="eyebrow">OSINT DIGEST / SERVER</p><h1>Local configuration</h1>
<p>Manage collection settings and the services your organization uses.</p></header>
<section id="login"><label for="token">Session access token</label>
<p>Copy the temporary token from the portal terminal. It expires when the portal stops.</p>
<input id="token" type="password" autocomplete="off"><button id="connect">Unlock settings</button></section>
<p id="status" role="status" aria-live="polite">Connect to load saved settings.</p>
<form id="settings" hidden>
<section><h2>Collection</h2><label><input id="enabled" type="checkbox"> Automatic checks enabled</label>
<div class="grid"><label>Check every (minutes)<input id="interval_minutes" type="number" min="15" max="360" required></label>
<label>Articles per source<input id="per_source_limit" type="number" min="1" max="100" required></label></div>
<p>Normal collection uses the last 48 hours and skips delivered articles. Saving an enabled schedule may start the existing collector.</p></section>
<section><h2>Organization services</h2><p>Select any services to include articles mentioning at least one of them. No selections means <strong>all services</strong>. Keywords match literal whole words or phrases, ignoring case; they are relevance hints, not asset scans.</p>
<div id="services"></div><fieldset><legend>Add a custom service</legend><div class="grid">
<label>Name<input id="service-name" maxlength="80"></label><label>Keywords (one per line)<textarea id="service-keywords" rows="3"></textarea></label></div>
<button type="button" id="add-service">Add service</button><p>New services start unselected. Edits are saved only with Save settings.</p></fieldset></section>
<section><h2>Article scopes</h2><p>Every selected scope must also match the article.</p><div id="scopes" class="grid"></div></section>
<section><h2>Sources</h2><p>Enable the feeds to check. Use the terminal Sources menu to add or edit feed addresses.</p><div id="sources"></div></section>
<section><h2>Connection</h2><p id="connection"></p><p>Manage AI credentials, Discord destinations, and billing consent using the existing terminal settings menu. Secrets are never returned by this portal.</p></section>
<footer><button type="submit" id="save">Save settings</button><button type="button" id="reload">Cancel changes / reload</button></footer>
</form><p class="muted">Local access only. Stop the portal when finished. Remote exposure requires a separate Authentik integration decision.</p></main>
<script src="/portal.js"></script></html>'''

CSS = '''body{margin:0;background:#f2f5f8;color:#192b3a;font:16px/1.5 system-ui,sans-serif}main{max-width:980px;margin:auto;padding:32px 20px}h1{font-size:36px;margin:4px 0}h2{font-size:23px;margin-top:0}.eyebrow{font-size:13px;letter-spacing:2px;color:#215c75}section{background:white;border:1px solid #cbd5df;border-radius:12px;padding:24px;margin:20px 0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}label{display:block;margin:10px 0}input:not([type=checkbox]),textarea,select{display:block;box-sizing:border-box;width:100%;padding:10px;border:1px solid #72869a;border-radius:5px;background:white;color:#192b3a;font:inherit}input[type=checkbox]{width:18px;height:18px;margin-right:8px}button{font:inherit;background:#145c77;color:white;border:0;border-radius:6px;padding:10px 16px;margin:6px 8px 6px 0;cursor:pointer}button:disabled{opacity:.55;cursor:wait}button:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible{outline:3px solid #b45900;outline-offset:3px}fieldset{border:1px solid #cbd5df;border-radius:8px;margin-top:16px}.service{border-bottom:1px solid #dbe2e9;padding:12px 0}.muted{color:#425b70}#status{padding:12px;background:#e0edf5;border-radius:6px}footer{position:sticky;bottom:0;background:#f2f5f8;padding:12px 0;border-top:1px solid #cbd5df}'''

JS = '''"use strict";
let token='', revision='', config=null, busy=false;
const $=id=>document.getElementById(id);
const status=message=>{$('status').textContent=message;};
function node(tag,text){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;}
async function request(method,body){
 const response=await fetch('/api/settings',{method,cache:'no-store',headers:{'Authorization':'Bearer '+token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
 const data=await response.json();if(!response.ok)throw Error(data.error||'Request failed.');return data;
}
function services(){
 $('services').replaceChildren();
 if(!config.services.length)$('services').append(node('p','No custom services yet. All services are included.'));
 config.services.forEach((s,index)=>{
  const row=node('div');row.className='service';const label=node('label');const check=node('input');check.type='checkbox';check.checked=config.selected_services.includes(s.name);
  check.addEventListener('change',()=>{config.selected_services=config.selected_services.filter(n=>n!==s.name);if(check.checked)config.selected_services.push(s.name);});
  label.append(check,document.createTextNode(s.name));row.append(label);
  const words=node('textarea');words.rows=2;words.value=s.keywords.join('\\n');words.setAttribute('aria-label',s.name+' keywords');
  words.addEventListener('input',()=>{s.keywords=words.value.split('\\n').map(w=>w.trim()).filter(Boolean);});row.append(words);
  const remove=node('button','Remove '+s.name);remove.type='button';remove.addEventListener('click',()=>{config.services.splice(index,1);config.selected_services=config.selected_services.filter(n=>n!==s.name);services();});row.append(remove);$('services').append(row);
 });
}
function render(data){
 revision=data.revision;config=data.config;$('enabled').checked=config.enabled;
 for(const key of ['interval_minutes','per_source_limit'])$(key).value=config[key];
 services();$('scopes').replaceChildren();
 Object.entries(data.scopes).forEach(([key,info])=>{const label=node('label',info.label);const select=node('select');select.id=key;Object.entries(info.choices).forEach(([value,text])=>{const option=node('option',text);option.value=value;select.append(option);});select.value=config[key];label.append(select);$('scopes').append(label);});
 $('sources').replaceChildren();config.sources.forEach(s=>{const label=node('label');const input=node('input');input.type='checkbox';input.checked=s.enabled!==false;input.addEventListener('change',()=>{s.enabled=input.checked;});label.append(input,document.createTextNode(s.name));$('sources').append(label);});
 $('connection').textContent='Provider: '+data.connection.provider+' · Enabled Discord destinations: '+data.connection.webhooks;
 $('service-name').value='';$('service-keywords').value='';$('settings').hidden=false;$('login').hidden=true;
 $('save').textContent=data.close_after_save?'Save and close portal':'Save settings';
}
async function action(work){if(busy)return;busy=true;$('save').disabled=true;$('reload').disabled=true;$('connect').disabled=true;
 try{await work();}catch(error){status(error.message);}finally{busy=false;$('save').disabled=false;$('reload').disabled=false;$('connect').disabled=false;}}
$('connect').addEventListener('click',()=>action(async()=>{token=$('token').value;render(await request('GET'));$('token').value='';status('Saved settings loaded.');}));
$('reload').addEventListener('click',()=>action(async()=>{render(await request('GET'));status('Unsaved changes discarded. Saved settings reloaded.');}));
$('add-service').addEventListener('click',()=>{
 const name=$('service-name').value.trim(),keywords=$('service-keywords').value.split('\\n').map(s=>s.trim()).filter(Boolean);
 if(!name||!keywords.length){status('Enter a service name and at least one keyword.');return;}
 if(config.services.some(s=>s.name.toLowerCase()===name.toLowerCase())){status('A service with that name already exists.');return;}
 config.services.push({name,keywords});services();$('service-name').value='';$('service-keywords').value='';status('Service added to this draft. Select it and save to apply.');
});
$('settings').addEventListener('submit',event=>{event.preventDefault();action(async()=>{
 const draft=JSON.parse(JSON.stringify(config));draft.enabled=$('enabled').checked;
 for(const key of ['interval_minutes','per_source_limit'])draft[key]=Number($(key).value);
 $('scopes').querySelectorAll('select').forEach(s=>{draft[s.id]=s.value;});
 const data=await request('POST',{revision,config:draft});
 if(data.closing){token='';config=null;$('settings').hidden=true;status('Settings saved. The portal has shut down. You can close this tab.');}
 else{render(data);status('Settings saved. The collector reads them on its next cycle.');}
});});
'''


def snapshot(root):
    config, revision = load_config(root)
    return {'revision': revision, 'config': {k: config[k] for k in FIELDS},
            'connection': {'provider': config['provider'], 'webhooks': sum(t['enabled'] for t in config['webhooks'])},
            'scopes': {k: {'label': scopes.LABELS[k], 'choices': v} for k, v in scopes.CHOICES.items()}}


def make_server(root, port=8765, token=None, *, close_after_save=False):
    if type(port) is not int or not 0 <= port <= 65535:
        raise SettingsError('Portal port must be between 0 and 65535.')
    token = token or secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # Never log tokens, payloads, or URL query strings.

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def reply(self, code, value, mime='application/json'):
            body = json.dumps(value).encode() if mime == 'application/json' else value.encode()
            self.send_response(code)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def allowed(self, api=False):
            host = f'127.0.0.1:{self.server.server_port}'
            if self.headers.get('Host') != host or self.headers.get('Origin', 'http://' + host) != 'http://' + host:
                self.reply(403, {'error': 'Only the local portal origin is allowed.'})
                return False
            if api and not hmac.compare_digest(self.headers.get('Authorization', '').encode('utf-8'), ('Bearer ' + token).encode('utf-8')):
                self.reply(401, {'error': 'Enter the current portal session token.'})
                return False
            if api:
                self.server.last_activity = time.monotonic()
            return True

        def do_GET(self):
            if not self.allowed(self.path == '/api/settings'):
                return
            if self.path == '/':
                self.reply(200, HTML, 'text/html')
            elif self.path == '/portal.js':
                self.reply(200, JS, 'text/javascript')
            elif self.path == '/portal.css':
                self.reply(200, CSS, 'text/css')
            elif self.path == '/api/settings':
                try:
                    self.reply(200, {**snapshot(root), 'close_after_save': close_after_save})
                except (SettingsError, OSError):
                    self.reply(503, {'error': 'Cannot load settings. Check the server data folder.'})
            else:
                self.reply(404, {'error': 'Not found.'})

        def do_POST(self):
            if not self.allowed(True):
                return
            if self.path != '/api/settings':
                self.reply(404, {'error': 'Not found.'})
                return
            try:
                if self.headers.get('Content-Type') != 'application/json' or self.headers.get('Transfer-Encoding'):
                    raise SettingsError('Send a JSON settings request.')
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 262144:
                    raise SettingsError('Settings request is empty or too large.')
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict) or set(data) != {'revision', 'config'} or not isinstance(data['config'], dict) or set(data['config']) != set(FIELDS):
                    raise SettingsError('Invalid settings request.')
                config, current = load_config(root)
                if data['revision'] != current:
                    self.reply(409, {'error': 'Settings changed in another session. Reload before saving.'})
                    return
                # Feed definitions and credentials stay under existing terminal controls.
                old_sources = [{k: v for k, v in s.items() if k != 'enabled'} for s in config['sources']]
                new_sources = [{k: v for k, v in s.items() if k != 'enabled'} for s in data['config']['sources']]
                if old_sources != new_sources:
                    raise SettingsError('Use the terminal Sources menu to change feed definitions.')
                config.update(data['config'])
                if config['enabled']:
                    require_ready(config)
                save_config(root, config, current)
                self.server.saved = close_after_save
                if close_after_save:
                    self.reply(200, {'closing': True})
                else:
                    self.reply(200, {**snapshot(root), 'closing': False, 'close_after_save': False})
            except BusyError:
                self.reply(409, {'error': 'Settings are busy. Try again shortly.'})
            except SettingsError as error:
                self.reply(400, {'error': str(error)})
            except (ValueError, TypeError, KeyError, AttributeError):
                self.reply(400, {'error': 'Invalid settings values.'})
            except OSError:
                self.reply(503, {'error': 'Cannot save settings. Check storage access and reload.'})

    server = HTTPServer(('127.0.0.1', port), Handler)
    server.saved = False
    server.last_activity = time.monotonic()
    server.timeout = .5
    return server, token


def serve_portal(root, port, stop, *, close_after_save=False, idle_timeout=900):
    if type(idle_timeout) is not int or not 30 <= idle_timeout <= 3600:
        raise SettingsError('Portal idle timeout must be 30-3600 seconds.')
    with file_lock(root / '.portal.lock'):
        server, token = make_server(root, port, close_after_save=close_after_save)
        with server:
            print(f'Local settings: http://127.0.0.1:{server.server_port}', flush=True)
            print('Session access token: ' + token, flush=True)
            print(f'Closes after {idle_timeout} seconds without authenticated activity. Do not publish this port.', flush=True)
            if close_after_save:
                print('A successful save closes the portal automatically.', flush=True)
            while not stop.is_set() and not server.saved:
                if time.monotonic() - server.last_activity >= idle_timeout:
                    print('Portal closed after inactivity; unsaved changes were discarded.', flush=True)
                    break
                server.handle_request()
            if server.saved:
                print('Settings saved; portal closed.', flush=True)
    return 0
