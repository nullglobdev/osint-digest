# Local configuration portal and organization services

The optional portal manages the server's existing `server.json`: scheduling,
article limits, source definitions and enablement, all seven article scopes, and custom services.
It also edits AI provider/model settings, explicit billing consent, credentials,
and Discord destinations. It does not run collections, send reports, or expose
saved credentials. Terminal configuration remains available. The collector picks up saved settings on its
next cycle. Enabling automatic checks can therefore start collection.

## Python source

Run from the repository root with Python 3.11 or newer (standard library only):

```sh
python server.py --data-dir /path/to/existing/server-data portal --port 8765
```

Open `http://127.0.0.1:8765` on that machine and paste the session token printed in
the terminal. Use the same data directory as the server to configure that server.
A fresh directory starts paused and has no credentials. Keep the terminal private;
the temporary token authorizes changes until the process stops. Ctrl+C stops it.
The port and token are not stored in configuration. Only one portal may use a data
folder at a time. The normal collector may continue running alongside it.

## Linux Docker server

Build the development image first using your normal review/test process. Start a
temporary configuration process using the existing named volume (verify the volume
name if your Compose project name differs):

```sh
docker run --rm -it --network host --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true --no-healthcheck \
  --mount type=volume,src=osint-digest_digest-data,dst=/data \
  osint-digest-server:local portal --port 8765
```

This is for native Linux Docker. Host networking makes the process's **127.0.0.1**
listener reachable from the host loopback; it does not bind to a LAN interface.
No `-p`, Compose port publication, firewall, proxy, credentials, or live service
settings need changing. The image continues running as its existing non-root user.
Do not start this command against a live volume until the feature is reviewed.

For administration from another computer, use an authenticated SSH tunnel:

```sh
ssh -N -L 8765:127.0.0.1:8765 user@your-server
```

Then open `http://127.0.0.1:8765` locally and enter the terminal token. Use the same
local port, since the portal enforces its exact Host and Origin. Stop both the
portal and tunnel when finished. Do not put this endpoint behind a public proxy.

For temporary direct LAN HTTPS without a login, see the LAN mode below.

## Services and matching

1. Add a name (for example `Acme Cloud`) and one or more keywords, one per line
   (`Acme Cloud`, `acme.example`). A name is a label; include it among the keywords
   if it should match articles.
2. Select the service's checkbox. You may select several services.
3. Choose optional existing article scopes and click **Save settings**.
4. Reload to verify persisted settings. **Cancel changes / reload** discards drafts,
   including added/removed services and edited keywords.

Any selected service may match (OR). Every selected article scope must also match
(AND). No selected services means unrestricted service coverage, preserving the
previous behavior. Services are organization-defined; no preselected vendor list
is imposed. Unselecting a service retains its definition. Removing it also removes
its selection; save to apply. Names must be unique; each service requires 1-30
unique printable keywords. Up to 100 services are supported.

Matching uses the article title and full extracted body, before AI or publishing.
Keywords are literal case-insensitive words/phrases with word boundaries; regexes
and wildcards are not interpreted. These are feed/article relevance filters, not
network vulnerability scans or proof that an organization is affected.

Selected services apply to normal server collections, previews, repeat tests, AI
tests, and every configured Discord destination. Unmatched articles do not consume
the article limit. Changed selections or keywords reconsider previous exclusions;
normal delivery history still prevents duplicate reports. Cached analysis is reused
only after full-body service revalidation. Report JSON includes selected service
names and matched keywords. Previously saved reports are not deleted or rewritten.
The desktop and standalone CLI keep their existing behavior.

Saves validate all fields and compare the loaded revision. A stale tab must reload
before saving, so another operator's settings are not overwritten. Failed saves
leave the previous settings intact. API keys and Discord URLs are never returned by the settings API. Each credential
uses an explicit keep, replace, or remove action; an empty replacement is rejected.
Removing a Discord row removes that destination when saved, without deleting its
delivery history. Provider models, billing consent and the Ollama endpoint are
editable. Public HTTPS feed definitions can be added, edited or removed. Existing
source names remain fixed in the UI to preserve their delivery-history identity.

## Offline checks

```sh
python -m unittest tests.test_bot tests.test_collection_window tests.test_scopes \
  tests.test_sectors tests.test_server tests.test_webhooks tests.test_portal_services -v
```

Tests use synthetic feeds, mocked AI/delivery, temporary data folders, and loopback
HTTP. They do not fetch third-party feeds or send external reports.

## Temporary session that closes after saving

Add `--close-after-save` to the portal command for a one-save session. The page
shows **Save and close portal**. A successful save returns confirmation and stops
the HTTP listener; the browser tab remains open with the confirmation. Validation
errors and stale-session conflicts leave the portal running so they can be fixed.
The normal collector continues independently. Cancel/reload still discards drafts
without saving; Ctrl+C closes the session without applying unfinished edits.

All portal sessions now expire after 15 minutes without an authenticated API
request. Override with `--idle-timeout SECONDS` (30-3600). Typing alone does not
refresh the timer; reload saved settings before the deadline if a session is idle.
This change retains loopback-only access and does not add LAN exposure.

For a tunnel that closes with the portal, run a single command from your laptop:

```powershell
ssh -t -o ExitOnForwardFailure=yes -L 8765:127.0.0.1:8765 user@your-server "docker run --rm -it --network host --read-only --cap-drop ALL --security-opt no-new-privileges:true --no-healthcheck --mount type=volume,src=osint-digest_digest-data,dst=/data osint-digest-server:local portal --close-after-save"
```

Open `http://127.0.0.1:8765` and enter the token printed by that command. Once the
portal process exits, the remote command and SSH tunnel exit too. For direct LAN access, use the explicit HTTPS LAN mode below; this tunnel command does not
change host networking policy or expose a listener to other LAN devices.

## Temporary HTTPS access from the LAN

On native Linux Docker, after building the reviewed image, run:

```sh
sh scripts/server.sh portal
```

The command detects the private IPv4 address, prints its HTTPS URL on port 8443,
and generates a self-signed certificate automatically in the existing data volume.
Open the printed URL, accept the browser certificate warning, edit settings, and
save. No client certificate installation, DNS, Authentik login, or session token is
required in this explicitly enabled LAN mode. The page displays an authorized-use
notice. Anyone able to reach this listener can change settings while it is open;
the notice does not enforce authorization. Do not forward this port to the internet.
HTTPS encrypts traffic, but accepting an unverified certificate does not establish
server identity against an active impersonator.

A successful save closes the listener. Invalid or stale saves keep it open for
correction. Cancel/reload discards draft changes; Ctrl+C closes without saving.
The default idle timeout is 15 minutes. The collector runs independently.
Certificates are retained across sessions and replaced when less than a day of
validity remains. Their private keys remain in the server data directory and must
be protected with its backups. No CA is installed on the server or clients.

For source installations, install OpenSSL and run:

```sh
python server.py --data-dir /path/to/server-data portal --lan --port 8443
```

On hosts with multiple interfaces, `--lan 192.168.1.10` selects a specific private
IPv4 interface. Only RFC1918 addresses are accepted. The listener binds that
interface, never all interfaces, and LAN mode always uses HTTPS and closes after
saving. `--external-origin` cannot be combined with `--lan`.
The existing loopback mode retains its token requirement. The external-origin
option is for a separately configured HTTPS proxy; it does not itself enable TLS.
