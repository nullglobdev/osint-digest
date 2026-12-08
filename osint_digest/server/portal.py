"""Opt-in temporary configuration portal with loopback and explicit LAN TLS modes."""
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import ssl
import time
from urllib.parse import urlsplit

from osint_digest.server.portal_config import connection_view, apply_connection
from osint_digest.core.sources import make_source
from osint_digest.core import scopes
from osint_digest.server.settings import (BusyError, SettingsError, file_lock,
                                         load_config, save_config, require_ready)

FIELDS = ('enabled', 'interval_minutes', 'per_source_limit', 'sources',
          'services', 'selected_services', *scopes.LABELS)

HTML = '''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>OSINT Digest · Local settings</title><link rel="stylesheet" href="/portal.css">
<main><aside aria-label="Authorized use warning"><strong>WARNING — AUTHORIZED USE ONLY</strong><p>This system is restricted to authorized users. Unauthorized access or modification is prohibited. By continuing, you acknowledge that you are authorized to access and configure this system.</p></aside><header><p class="eyebrow">OSINT DIGEST / SERVER</p><h1>Local configuration</h1>
<p>Manage collection settings and the services your organization uses.</p></header>
<section id="login"><label for="token">Session access token</label>
<p>Copy the temporary token from the portal terminal. It expires when the portal stops.</p>
<input id="token" type="password" autocomplete="off"><button id="connect">Unlock settings</button></section>
<p id="status" role="status" aria-live="polite">Connect to load saved settings.</p>
<form id="settings" hidden autocomplete="off">
<section><h2>Collection</h2><label><input id="enabled" type="checkbox"> Automatic checks enabled</label>
<div class="grid"><label>Check every (minutes)<input id="interval_minutes" type="number" min="15" max="360" required></label>
<label>Articles per source<input id="per_source_limit" type="number" min="1" max="100" required></label></div>
<p>Normal collection uses the last 48 hours and skips delivered articles. Saving an enabled schedule may start the existing collector.</p></section>
<section><h2>Organization services</h2><p>Select any services to include articles mentioning at least one of them. No selections means <strong>all services</strong>. Keywords match literal whole words or phrases, ignoring case; they are relevance hints, not asset scans.</p>
<div id="services"></div><fieldset><legend>Add a custom service</legend><div class="grid">
<label>Name<input id="service-name" maxlength="80"></label><label>Keywords (one per line)<textarea id="service-keywords" rows="3"></textarea></label></div>
<button type="button" id="add-service">Add service</button><p>New services start unselected. Edits are saved only with Save settings.</p></fieldset></section>
<section><h2>Article scopes</h2><p>Every selected scope must also match the article.</p><div id="scopes" class="grid"></div></section>
<section><h2>Sources</h2><p>Enable, edit, add, or remove public HTTPS feeds. Existing names stay fixed to preserve their history.</p><div id="sources"></div>
<fieldset><legend>Add a source</legend><div class="grid"><label>Source name<input id="source-name" maxlength="80"></label>
<label>HTTPS feed URL<input id="source-feed" type="url"></label><label>Allowed article hosts (comma separated)<input id="source-hosts"></label></div>
<button type="button" id="add-source">Add source</button></fieldset></section>
<section><h2>Connection</h2><p>Saved credentials stay on the server. Keep preserves them; replace or remove requires an explicit choice. New secrets are never returned by the API.</p>
<div id="connection"></div><h3>Discord destinations</h3><div id="webhooks"></div>
<button type="button" id="add-webhook">Add Discord destination</button>
<p>Removing a destination takes effect only when you save. Previously recorded delivery history is retained.</p></section>
<footer><button type="submit" id="save">Save settings</button><button type="button" id="reload">Cancel changes / reload</button></footer>
</form><p class="muted">Temporary configuration session. Stop the portal when finished. Do not expose it to the internet.</p></main>
<script src="/portal.js"></script></html>'''

CSS = '''.field-error{color:#9b1c1c;font-weight:600;margin:6px 0}[aria-invalid=true]{outline:2px solid #9b1c1c;outline-offset:2px}body{margin:0;background:#f2f5f8;color:#192b3a;font:16px/1.5 system-ui,sans-serif}main{max-width:980px;margin:auto;padding:32px 20px}h1{font-size:36px;margin:4px 0}h2{font-size:23px;margin-top:0}.eyebrow{font-size:13px;letter-spacing:2px;color:#215c75}section{background:white;border:1px solid #cbd5df;border-radius:12px;padding:24px;margin:20px 0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}label{display:block;margin:10px 0}input:not([type=checkbox]),textarea,select{display:block;box-sizing:border-box;width:100%;padding:10px;border:1px solid #72869a;border-radius:5px;background:white;color:#192b3a;font:inherit}input[type=checkbox]{width:18px;height:18px;margin-right:8px}button{font:inherit;background:#145c77;color:white;border:0;border-radius:6px;padding:10px 16px;margin:6px 8px 6px 0;cursor:pointer}button:disabled{opacity:.55;cursor:wait}button:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible{outline:3px solid #b45900;outline-offset:3px}fieldset{border:1px solid #cbd5df;border-radius:8px;margin-top:16px}.service{border-bottom:1px solid #dbe2e9;padding:12px 0}.muted{color:#425b70}#status{padding:12px;background:#e0edf5;border-radius:6px}footer{position:sticky;bottom:0;background:#f2f5f8;padding:12px 0;border-top:1px solid #cbd5df}'''

JS = '''"use strict";
let token='', revision='', config=null, connection=null, busy=false;
const $=id=>document.getElementById(id);
const status=message=>{$('status').textContent=message;};
let errorSequence=0;
function clearFieldError(input){
 const id=input.dataset.errorId;if(id){$(id)?.remove();input.removeAttribute('aria-describedby');delete input.dataset.errorId;}
 input.removeAttribute('aria-invalid');
}
function fieldError(input,message){
 clearFieldError(input);const error=node('p',message);error.className='field-error';error.id='field-error-'+(++errorSequence);
 input.dataset.errorId=error.id;input.setAttribute('aria-invalid','true');input.setAttribute('aria-describedby',error.id);
 (input.closest('label')||input).insertAdjacentElement('afterend',error);
}
function focusError(){const first=document.querySelector('[aria-invalid="true"]');if(first){first.focus();first.scrollIntoView({block:'center'});}return !!first;}
document.addEventListener('input',event=>clearFieldError(event.target));
document.addEventListener('change',event=>clearFieldError(event.target));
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
 renderSources();
 connection={provider:data.connection.provider,ollama_url:data.connection.ollama_url,
  profiles:Object.fromEntries(Object.entries(data.connection.profiles).map(([name,p])=>[name,{model:p.model,allow_paid:p.allow_paid,key_action:'keep',key_value:''}])),
  webhooks:data.connection.webhooks.map(w=>({...w,url_action:'keep',url_value:''}))};
 renderConnection(data.connection);renderWebhooks();
 for(const id of ['source-name','source-feed','source-hosts'])$(id).value='';
 $('service-name').value='';$('service-keywords').value='';$('settings').hidden=false;$('login').hidden=true;
 $('save').textContent=data.close_after_save?'Save and close portal':'Save settings';
}
async function action(work){if(busy)return;busy=true;$('save').disabled=true;$('reload').disabled=true;$('connect').disabled=true;
 try{await work();}catch(error){status(error.message);}finally{busy=false;$('save').disabled=false;$('reload').disabled=false;$('connect').disabled=false;}}
$('connect').addEventListener('click',()=>action(async()=>{token=$('token').value;render(await request('GET'));$('token').value='';status('Saved settings loaded.');}));
$('reload').addEventListener('click',()=>action(async()=>{render(await request('GET'));status('Unsaved changes discarded. Saved settings reloaded.');}));
$('add-service').addEventListener('click',()=>{
 const name=$('service-name').value.trim(),keywords=$('service-keywords').value.split('\\n').map(s=>s.trim()).filter(Boolean);
 clearFieldError($('service-name'));clearFieldError($('service-keywords'));
 if(!name)fieldError($('service-name'),'Enter a service name.');
 if(!keywords.length)fieldError($('service-keywords'),'Enter at least one keyword, such as Docker.');
 if(!name||!keywords.length){focusError();return;}
 if(config.services.some(s=>s.name.toLowerCase()===name.toLowerCase())){fieldError($('service-name'),'A service with that name already exists.');focusError();return;}
 config.services.push({name,keywords});services();$('service-name').value='';$('service-keywords').value='';status('Service added to this draft. Select it and save to apply.');
});

function inputField(parent,label,value,change,type='text'){
 const wrap=node('label',label),input=node('input');input.type=type;input.value=value;input.autocomplete=type==='password'?'new-password':'off';
 input.addEventListener('input',()=>change(input.value));wrap.append(input);parent.append(wrap);return input;
}
function checkbox(parent,label,value,change){const wrap=node('label'),input=node('input');input.type='checkbox';input.checked=value;input.addEventListener('change',()=>change(input.checked));wrap.append(input,document.createTextNode(label));parent.append(wrap);return input;}
function choice(parent,label,choices,value,change){const wrap=node('label',label),select=node('select');Object.entries(choices).forEach(([key,text])=>{const option=node('option',text);option.value=key;select.append(option);});select.value=value;select.addEventListener('change',()=>change(select.value));wrap.append(select);parent.append(wrap);return select;}
function renderSources(){
 $('sources').replaceChildren();config.sources.forEach((source,index)=>{
  const row=node('fieldset');row.append(node('legend',source.name));checkbox(row,'Enable '+source.name,source.enabled!==false,v=>source.enabled=v);
  inputField(row,source.name+' feed URL',source.feed,v=>source.feed=v,'url');
  inputField(row,source.name+' allowed hosts',source.hosts.join(', '),v=>source.hosts=v.split(/[,;\\s]+/).filter(Boolean));
  const remove=node('button','Remove '+source.name);remove.type='button';remove.addEventListener('click',()=>{config.sources.splice(index,1);renderSources();});row.append(remove);$('sources').append(row);
 });
}
function renderConnection(view){
 const box=$('connection');box.replaceChildren();choice(box,'AI provider',Object.fromEntries(Object.entries(view.providers).map(([label,id])=>[id,label])),connection.provider,v=>connection.provider=v);
 inputField(box,'Ollama server URL',connection.ollama_url,v=>connection.ollama_url=v,'url');
 Object.entries(connection.profiles).forEach(([name,profile])=>{
  const row=node('fieldset');row.append(node('legend',name));inputField(row,name+' model ID',profile.model,v=>profile.model=v);
  if(name==='openai'||name==='anthropic')checkbox(row,'Allow usage billing for '+name,profile.allow_paid,v=>profile.allow_paid=v).id=name+'-billing';
  if(name!=='ollama'){
   row.append(node('p',view.profiles[name].key_saved?'An API key is saved.':'No API key is saved.'));
   choice(row,name+' API key action',{keep:'Keep saved key',replace:'Replace key',remove:'Remove saved key'},profile.key_action,v=>profile.key_action=v);
   inputField(row,name+' replacement API key','',v=>profile.key_value=v,'password').id=name+'-key';
  }
  box.append(row);
 });
}
function renderWebhooks(){
 const box=$('webhooks');box.replaceChildren();connection.webhooks.forEach((target,index)=>{
  const row=node('fieldset');row.append(node('legend','Discord destination '+(index+1)));
  inputField(row,'Destination '+(index+1)+' name',target.name,v=>target.name=v);
  checkbox(row,'Destination '+(index+1)+' enabled',target.enabled,v=>target.enabled=v);
  row.append(node('p',target.id?'Webhook URL is saved.':'Enter a new webhook URL.'));
  choice(row,'Destination '+(index+1)+' URL action',{keep:'Keep saved URL',replace:'Replace URL'},target.url_action,v=>target.url_action=v);
  inputField(row,'Destination '+(index+1)+' replacement webhook URL',target.url_value,v=>target.url_value=v,'password');
  const remove=node('button','Remove destination '+(index+1));remove.type='button';remove.addEventListener('click',()=>{connection.webhooks.splice(index,1);renderWebhooks();});row.append(remove);box.append(row);
 });
}
$('add-source').addEventListener('click',()=>{
 const name=$('source-name').value.trim(),feed=$('source-feed').value.trim(),hosts=$('source-hosts').value.split(/[,;\\s]+/).filter(Boolean);
 if(!name||!feed){status('Enter a source name and HTTPS feed URL.');return;}
 config.sources.push({name,feed,hosts,enabled:true});renderSources();for(const id of ['source-name','source-feed','source-hosts'])$(id).value='';status('Source added to this draft. Save to apply.');
});
$('add-webhook').addEventListener('click',()=>{connection.webhooks.push({id:null,name:'',enabled:true,url_action:'replace',url_value:''});renderWebhooks();});

$('settings').addEventListener('submit',event=>{event.preventDefault();action(async()=>{
 document.querySelectorAll('[aria-invalid="true"]').forEach(clearFieldError);
 const provider=connection.provider;
 if($('enabled').checked && ['openai','anthropic'].includes(provider) && !connection.profiles[provider].allow_paid)
  fieldError($(provider+'-billing'),'Enable usage billing to use this provider, or choose another AI provider.');
 for(const [name,profile] of Object.entries(connection.profiles)){
  if(name==='ollama')continue;
  if(profile.key_action==='replace'&&!profile.key_value)fieldError($(name+'-key'),'Enter a replacement API key, or choose Keep saved key.');
  else if(profile.key_action!=='replace'&&profile.key_value)fieldError($(name+'-key'),'Choose Replace key to save the key you entered.');
 }
 if(focusError()){status('Please correct the highlighted fields. Your changes have not been saved.');return;}
 const draft=JSON.parse(JSON.stringify(config));draft.enabled=$('enabled').checked;
 for(const key of ['interval_minutes','per_source_limit'])draft[key]=Number($(key).value);
 $('scopes').querySelectorAll('select').forEach(s=>{draft[s.id]=s.value;});
 const data=await request('POST',{revision,config:draft,connection});
 document.querySelectorAll('input[type=password]').forEach(input=>{input.value='';});
 if(data.closing){token='';config=null;connection=null;$('settings').hidden=true;status('Settings saved. The portal has shut down. You can close this tab.');}
 else{render(data);status('Settings saved. The collector reads them on its next cycle.');}
});});
if(document.documentElement.dataset.lan==='true'){
 $('login').hidden=true;action(async()=>{render(await request('GET'));status('Settings loaded. Saving closes this portal.');});
}
'''


def snapshot(root):
    config, revision = load_config(root)
    return {'revision': revision, 'config': {k: config[k] for k in FIELDS},
            'connection': connection_view(config),
            'scopes': {k: {'label': scopes.LABELS[k], 'choices': v} for k, v in scopes.CHOICES.items()}}


def make_server(root, port=8765, token=None, *, close_after_save=False, external_origin=None, lan_ip=None):
    if type(port) is not int or not 0 <= port <= 65535:
        raise SettingsError('Portal port must be between 0 and 65535.')
    if external_origin is not None:
        parsed = urlsplit(external_origin)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.path or parsed.query or parsed.fragment or any(c.isspace() for c in external_origin)):
            raise SettingsError('External origin must be an exact HTTPS origin with no path or credentials.')
        try:
            parsed.port
        except ValueError:
            raise SettingsError('External origin has an invalid port.') from None
    tls = None
    bind = '127.0.0.1'
    if lan_ip is not None:
        if external_origin is not None:
            raise SettingsError('LAN HTTPS cannot be combined with an external proxy origin.')
        from osint_digest.server.portal_tls import prepare_tls
        bind, tls = prepare_tls(root, lan_ip)
        external_origin = f'https://{bind}:{port}'
        close_after_save = True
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
            origin = external_origin or f'http://127.0.0.1:{self.server.server_port}'
            host = urlsplit(origin).netloc
            if self.headers.get('Host') != host or self.headers.get('Origin', origin) != origin:
                self.reply(403, {'error': 'Only the configured portal origin is allowed.'})
                return False
            if api and lan_ip is None and not hmac.compare_digest(self.headers.get('Authorization', '').encode('utf-8'), ('Bearer ' + token).encode('utf-8')):
                self.reply(401, {'error': 'Enter the current portal session token.'})
                return False
            if api:
                self.server.last_activity = time.monotonic()
            return True

        def do_GET(self):
            if not self.allowed(self.path == '/api/settings'):
                return
            if self.path == '/':
                self.reply(200, HTML.replace('<html lang="en">', '<html lang="en" data-lan="true">') if lan_ip is not None else HTML, 'text/html')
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
                if not isinstance(data, dict) or not {'revision', 'config'} <= set(data) <= {'revision', 'config', 'connection'} or not isinstance(data['config'], dict) or set(data['config']) != set(FIELDS):
                    raise SettingsError('Invalid settings request.')
                config, current = load_config(root)
                if data['revision'] != current:
                    self.reply(409, {'error': 'Settings changed in another session. Reload before saving.'})
                    return
                config.update(data['config'])
                checked = []
                for source in config['sources']:
                    checked.append(make_source(source['name'], source['feed'], ','.join(source['hosts']), checked,
                                               enabled=source.get('enabled', True)))
                config['sources'] = checked
                if 'connection' in data:
                    config = apply_connection(config, data['connection'])
                if config['enabled']:
                    require_ready(config)
                save_config(root, config, current)
                self.server.saved = close_after_save
                if close_after_save or lan_ip is not None:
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

    class PortalServer(HTTPServer):
        def get_request(self):
            sock, address = super().get_request()
            if tls is not None:
                sock.settimeout(5)
                try:
                    sock = tls.wrap_socket(sock, server_side=True)
                except (OSError, ValueError):
                    sock.close()
                    raise
            return sock, address

    server = PortalServer((bind, port), Handler)
    if tls is not None:
        external_origin = f'https://{bind}:{server.server_port}'
    server.portal_origin = external_origin or f'http://127.0.0.1:{server.server_port}'
    server.saved = False
    server.last_activity = time.monotonic()
    server.timeout = .5
    return server, token


def serve_portal(root, port, stop, *, close_after_save=False, idle_timeout=900, external_origin=None, lan_ip=None):
    if type(idle_timeout) is not int or not 30 <= idle_timeout <= 3600:
        raise SettingsError('Portal idle timeout must be 30-3600 seconds.')
    with file_lock(root / '.portal.lock'):
        server, token = make_server(root, port, close_after_save=close_after_save, external_origin=external_origin, lan_ip=lan_ip)
        with server:
            print('Settings URL: ' + server.portal_origin, flush=True)
            if lan_ip is None:
                print('Session access token: ' + token, flush=True)
            else:
                print('Temporary LAN access: anyone who can reach this address can edit settings while open.', flush=True)
                print('Self-signed HTTPS: your browser will display a certificate warning.', flush=True)
            print(f'Closes after {idle_timeout} seconds without settings activity. Do not publish this port.', flush=True)
            if close_after_save or lan_ip is not None:
                print('A successful save closes the portal automatically.', flush=True)
            while not stop.is_set() and not server.saved:
                if time.monotonic() - server.last_activity >= idle_timeout:
                    print('Portal closed after inactivity; unsaved changes were discarded.', flush=True)
                    break
                server.handle_request()
            if server.saved:
                print('Settings saved; portal closed.', flush=True)
    return 0
