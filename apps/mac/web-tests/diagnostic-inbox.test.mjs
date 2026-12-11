import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, mkdir, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const script = fileURLToPath(new URL('../scripts/publish-lan.sh', import.meta.url));
let home, inbox, server, address;
const sample = { computerName: '测试电脑-A', boardLog: 'TypeError: [redacted]' };

before(async () => {
    home = await mkdtemp(join(tmpdir(), 'starfix-diag-'));
    inbox = join(home, 'fleet-data', 'diag-inbox');
    const release = join(home, 'release');
    await mkdir(release);
    await writeFile(join(release, 'index.html'), 'download page');
    await writeFile(join(release, 'latest.json'), '{"build":7}');
    server = spawn('bash', [script, '--serve'], {
        env: { ...process.env, HOME: home, FLEET_RELEASE_DIR: release, FLEET_RELEASE_PORT: '0' },
        stdio: ['ignore', 'pipe', 'inherit'],
    });
    const lines = createInterface({ input: server.stdout });
    const line = await Promise.race([
        once(lines, 'line').then(([port]) => port),
        once(server, 'exit').then(() => { throw new Error('server exited before binding'); }),
    ]);
    assert.match(line, /^\d+$/);
    address = 'http://127.0.0.1:' + line;
});

after(async () => {
    if (server && server.exitCode === null && server.signalCode === null) {
        const exited = once(server, 'exit');
        server.kill();
        await exited;
    }
    if (home) await rm(home, { recursive: true, force: true });
});

function post(body, type = 'application/json', path = '/diag') {
    return fetch(address + path, { method: 'POST', headers: { 'Content-Type': type }, body });
}

test('parallel diagnostic posts create distinct private files outside downloads', async () => {
    const reports = [1, 2, 3].map(sequence => ({ ...sample, sequence }));
    const responses = await Promise.all(reports.map(report => post(JSON.stringify(report))));
    assert.deepEqual(responses.map(r => r.status), [201, 201, 201]);
    const names = await readdir(inbox);
    assert.equal(names.length, reports.length);
    const saved = [];
    for (const name of names) {
        assert.match(name, /^[\p{L}\p{N}-]+\.json$/u);
        assert.equal((await stat(join(inbox, name))).mode & 0o777, 0o600);
        saved.push(JSON.parse(await readFile(join(inbox, name), 'utf8')));
        assert.equal((await fetch(address + '/' + encodeURIComponent(name))).status, 404);
    }
    assert.deepEqual(saved.sort((a, b) => a.sequence - b.sequence), reports);
});

test('accepts the size limit and rejects the next byte', async () => {
    const json = JSON.stringify(sample);
    const body = json + ' '.repeat(1024 * 1024 - Buffer.byteLength(json));
    assert.equal((await post(body)).status, 201);
    const before = await readdir(inbox);
    assert.equal((await post(body + ' ')).status, 413);
    assert.deepEqual(await readdir(inbox), before);
});

test('rejects wrong media types, malformed JSON and non-object reports', async () => {
    const before = await readdir(inbox);
    assert.equal((await post(JSON.stringify(sample), 'text/plain')).status, 415);
    for (const body of ['{', '[]', '{}', '{"computerName":"A","n":NaN}']) {
        assert.equal((await post(body)).status, 400);
    }
    assert.deepEqual(await readdir(inbox), before);
});

test('rejects filename and endpoint injection without writing a report', async () => {
    const before = await readdir(inbox);
    for (const name of ['../outside', 'a/b', 'a\\b', 'a\nb', 'a\u0000b']) {
        assert.equal((await post(JSON.stringify({ computerName: name }))).status, 400);
    }
    assert.equal((await post(JSON.stringify(sample), 'application/json', '/other')).status, 404);
    assert.deepEqual(await readdir(inbox), before);
});

test('GET still serves only existing release files with the original headers', async () => {
    assert.equal(await (await fetch(address)).text(), 'download page');
    const response = await fetch(address + '/latest.json?check');
    assert.equal(response.headers.get('content-type'), 'application/json; charset=utf-8');
    assert.equal(response.headers.get('cache-control'), 'no-store');
    assert.equal(await response.text(), '{"build":7}');
    assert.equal((await fetch(address + '/diag')).status, 404);
});
