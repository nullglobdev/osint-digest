"""Self-signed TLS for explicitly requested, temporary LAN configuration."""
import ipaddress
import os
import socket
import ssl
import subprocess
import tempfile
from pathlib import Path

from .settings import SettingsError


def private_address(value):
    if value == 'auto':
        try:
            # UDP connect selects a route without sending any traffic.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
                route.connect(('192.0.2.1', 9))
                value = route.getsockname()[0]
        except OSError:
            raise SettingsError('Cannot detect LAN address; use --lan PRIVATE_IP.') from None
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        raise SettingsError('LAN mode requires a private IPv4 address.') from None
    if not any(address in ipaddress.ip_network(net) for net in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
        raise SettingsError('LAN mode requires an RFC1918 private IPv4 address.')
    return str(address)


def prepare_tls(root, value):
    address = private_address(value)
    directory = Path(root) / 'portal-tls'
    directory.mkdir(mode=0o700, exist_ok=True)
    bundle = directory / (address + '.pem')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        reusable = bundle.exists() and subprocess.run(
            ['openssl', 'x509', '-in', str(bundle), '-noout', '-checkend', '86400'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0
        if not reusable:
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                key, cert = Path(temp) / 'key.pem', Path(temp) / 'cert.pem'
                subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-sha256',
                    '-nodes', '-days', '365', '-subj', '/CN=OSINT Digest local portal',
                    '-addext', 'subjectAltName=IP:' + address,
                    '-addext', 'basicConstraints=critical,CA:FALSE',
                    '-keyout', str(key), '-out', str(cert)], check=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                combined = Path(temp) / 'bundle.pem'
                with combined.open('xb') as stream:
                    os.chmod(combined, 0o600)
                    stream.write(key.read_bytes() + cert.read_bytes())
                context.load_cert_chain(combined)
                os.replace(combined, bundle)
        context.load_cert_chain(bundle)
    except (OSError, subprocess.SubprocessError):
        raise SettingsError('Cannot prepare local HTTPS certificate. Check OpenSSL and data folder access.') from None
    return address, context
