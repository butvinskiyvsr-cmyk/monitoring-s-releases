"""Reassemble interrupted transfers. Only verified artifacts of an existing draft may change."""
import base64
import hashlib
import json
import os
import pathlib
import re
import subprocess
import urllib.request

repo = os.environ['GITHUB_REPOSITORY']
tag = os.environ['RELEASE_TAG']
release_id = os.environ['RELEASE_ID']
if not re.fullmatch(r'v\d+\.\d+\.\d+', tag) or not re.fullmatch(r'[1-9]\d+', release_id):
    raise ValueError('Invalid release tag')
version = tag[1:]
names = [f'Monitoring-S-Setup-{version}.exe', f'Monitoring-S-Portable-{version}.exe',
         f'Monitoring-S-Setup-{version}.exe.blockmap', 'latest.yml', 'SHA256SUMS.txt']

def gh(*args):
    return subprocess.check_output(['gh', *args], text=True)

def draft():
    value = json.loads(gh('api', f'repos/{repo}/releases/{release_id}'))
    if not value['draft'] or value['tag_name'] != tag:
        raise ValueError('Release must remain a draft')
    return value

release = draft()
incoming = pathlib.Path('transfer')
out = pathlib.Path('verified')
incoming.mkdir()
out.mkdir()
def download(name):
    matches = [a for a in release['assets'] if a['name'] == name and a['state'] == 'uploaded']
    if len(matches) != 1:
        raise ValueError('Missing transfer asset: ' + name)
    with (incoming / name).open('wb') as stream:
        subprocess.run(['gh', 'api', '-H', 'Accept: application/octet-stream', f'repos/{repo}/releases/assets/{matches[0]["id"]}'], stdout=stream, check=True)

download('transfer-manifest.json')
manifest = json.loads((incoming / 'transfer-manifest.json').read_text())
if manifest['version'] != version or manifest['releaseId'] != release['id'] or [f['name'] for f in manifest['files']] != names:
    raise ValueError('Manifest target mismatch')

def checked(file, expected):
    data = file.read_bytes()
    if len(data) != expected['size'] or hashlib.sha256(data).hexdigest() != expected['sha256']:
        raise ValueError('Checksum mismatch: ' + file.name)
    return data

for entry in manifest['files']:
    target = out / entry['name']
    if entry.get('parts'):
        with target.open('wb') as stream:
            seen = set()
            for part in entry['parts']:
                if not re.fullmatch(r'transfer-(setup|portable)-\d{3}\.part', part['name']) or part['name'] in seen:
                    raise ValueError('Invalid transfer part')
                seen.add(part['name'])
                download(part['name'])
                stream.write(checked(incoming / part['name'], part))
    else:
        download(entry['name'])
        target.write_bytes(checked(incoming / entry['name'], entry))
    checked(target, entry)
    print('Verified:', entry['name'], entry['sha256'], flush=True)

expected_sums = {entry['name']: entry['sha256'] for entry in manifest['files'][:-1]}
sums = {line.split()[1]: line.split()[0] for line in (out / 'SHA256SUMS.txt').read_text().splitlines() if line.strip()}
if sums != expected_sums:
    raise ValueError('Checksum manifest mismatch')
feed = (out / 'latest.yml').read_text()
sha512 = base64.b64encode(hashlib.sha512((out / names[0]).read_bytes()).digest()).decode()
if f'version: {version}\n' not in feed or f'path: {names[0]}\n' not in feed or re.findall(r'sha512: (\S+)', feed) != [sha512, sha512]:
    raise ValueError('Update feed mismatch')

for entry in manifest['files']:
    current = draft()
    existing = [a for a in current['assets'] if a['name'] == entry['name']]
    if len(existing) == 1 and existing[0]['state'] == 'uploaded' and existing[0]['size'] == entry['size'] and existing[0].get('digest') == 'sha256:' + entry['sha256']:
        continue
    for asset in existing:
        gh('api', '--method', 'DELETE', f'repos/{repo}/releases/assets/{asset["id"]}')
    url = f'https://uploads.github.com/repos/{repo}/releases/{release_id}/assets?name=' + entry['name']
    request = urllib.request.Request(url, data=(out / entry['name']).read_bytes(), method='POST', headers={
        'Authorization': 'Bearer ' + os.environ['GH_TOKEN'], 'Accept': 'application/vnd.github+json',
        'Content-Type': 'application/octet-stream', 'User-Agent': 'Monitoring-S-release'})
    with urllib.request.urlopen(request, timeout=180) as response:
        uploaded_asset = json.load(response)
    if uploaded_asset['state'] != 'uploaded' or uploaded_asset['size'] != entry['size'] or uploaded_asset.get('digest') != 'sha256:' + entry['sha256']:
        raise ValueError('Uploaded checksum mismatch')
    print('Uploaded:', entry['name'], flush=True)
uploaded = draft()
for entry in manifest['files']:
    matches = [a for a in uploaded['assets'] if a['name'] == entry['name']]
    if len(matches) != 1 or matches[0]['state'] != 'uploaded' or matches[0]['size'] != entry['size'] or matches[0].get('digest') != 'sha256:' + entry['sha256']:
        raise ValueError('Remote asset mismatch')
for asset in uploaded['assets']:
    if asset['name'] == 'transfer-manifest.json' or re.fullmatch(r'transfer-(setup|portable)-\d{3}\.part', asset['name']):
        gh('api', '--method', 'DELETE', f'repos/{repo}/releases/assets/{asset["id"]}')
print('Complete: verified release files uploaded; transfer parts removed. Release is still a draft.', flush=True)
