"""Reassemble interrupted transfers. Only verified artifacts of an existing draft may change."""
import base64
import hashlib
import json
import os
import pathlib
import re
import subprocess

repo = os.environ['GITHUB_REPOSITORY']
tag = os.environ['RELEASE_TAG']
if not re.fullmatch(r'v\d+\.\d+\.\d+', tag):
    raise ValueError('Invalid release tag')
version = tag[1:]
names = [f'Monitoring-S-Setup-{version}.exe', f'Monitoring-S-Portable-{version}.exe',
         f'Monitoring-S-Setup-{version}.exe.blockmap', 'latest.yml', 'SHA256SUMS.txt']

def gh(*args):
    return subprocess.check_output(['gh', *args], text=True)

def draft():
    value = json.loads(gh('api', f'repos/{repo}/releases/tags/{tag}'))
    if not value['draft'] or value['tag_name'] != tag:
        raise ValueError('Release must remain a draft')
    return value

release = draft()
incoming = pathlib.Path('transfer')
out = pathlib.Path('verified')
incoming.mkdir()
out.mkdir()
gh('release', 'download', tag, '--repo', repo, '--pattern', 'transfer-manifest.json', '--dir', str(incoming))
manifest = json.loads((incoming / 'transfer-manifest.json').read_text())
if manifest['version'] != version or manifest['releaseId'] != release['id'] or [f['name'] for f in manifest['files']] != names:
    raise ValueError('Manifest target mismatch')
gh('release', 'download', tag, '--repo', repo, '--pattern', 'transfer-*.part', '--pattern', names[2],
   '--pattern', 'latest.yml', '--pattern', 'SHA256SUMS.txt', '--dir', str(incoming))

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
                stream.write(checked(incoming / part['name'], part))
    else:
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

draft()
gh('release', 'upload', tag, '--repo', repo, '--clobber', *[str(out / name) for name in names])
uploaded = draft()
for entry in manifest['files']:
    matches = [a for a in uploaded['assets'] if a['name'] == entry['name']]
    if len(matches) != 1 or matches[0]['state'] != 'uploaded' or matches[0]['size'] != entry['size'] or matches[0].get('digest') != 'sha256:' + entry['sha256']:
        raise ValueError('Remote asset mismatch')
for asset in uploaded['assets']:
    if asset['name'] == 'transfer-manifest.json' or re.fullmatch(r'transfer-(setup|portable)-\d{3}\.part', asset['name']):
        gh('api', '--method', 'DELETE', f'repos/{repo}/releases/assets/{asset["id"]}')
print('Complete: verified release files uploaded; transfer parts removed. Release is still a draft.', flush=True)
