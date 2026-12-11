"""Direct delivery labels survive reopening the client with only board history."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

fixture = runpy.run_path(str(Path(__file__).with_name('delivery-queue-browser.py')))


def projected_history(source, rows, events):
    if source is None:
        # The board projects the feed by delivery ID and recipient key.
        statuses = {(event['id'], event['to']): event['status'] for event in events}
        history = []
        for row in rows:
            status = statuses.get((row.get('deliveryId'), row.get('recipientKey')))
            history.append(dict(row, deliveryStatus=status) if status else row)
        return history

    # Read a throwaway journal with a fresh board process, as on App restart.
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        journal = root / 'owner-chat.jsonl'
        for path, records in ((journal, rows), (root / '.send-feed.jsonl', events)):
            path.write_text(''.join(json.dumps(record) + '\n' for record in records), encoding='utf-8')
        output = subprocess.check_output([sys.executable, '-B', '-c', '''
import json
import sys
from pathlib import Path

scripts, journal = map(Path, sys.argv[1:])
sys.path[:0] = [str(scripts / 'fleet-board'), str(scripts)]
from board import load_chat

print(json.dumps(load_chat(journal, root=journal.parent)))
''', str(source / 'scripts'), str(journal)])
        return json.loads(output)


def check(browser, lang, source):
    roster = [dict(fixture['ROSTER'][0], vendor='Claude'), *fixture['ROSTER'][1:]]
    text = '请确认收件' if lang == 'zh' else 'Confirm receipt'
    badge = fixture['WORDS'][lang][-1]
    page, errors = fixture['open_client'](browser, lang, roster)
    try:
        start = datetime(2000, 1, 1, tzinfo=timezone.utc)
        page.clock.install(time=start)
        for _ in range(2):
            page.locator('#sayInput').fill(text)
            page.locator('#sendBtn').click()
        first, second = [sent['id'] for sent in fixture['sends'](page)]
        assert first != second
        row = {'from': '负责人', 'to': 'Pilot', 'ts': int(start.timestamp()), 'text': text}
        # The second journal write and callback arrive first. An old identical
        # row has no ID and must never inherit either badge.
        rows = [row, dict(row, deliveryId=second, recipientKey='pilot'),
                dict(row, deliveryId=first, recipientKey='pilot')]
        bubbles = page.locator('#chatLog .bubble[data-id^="chat-"]')
        for ident, counts in ((second, [0, 1, 0]), (first, [0, 1, 1])):
            page.evaluate("id => Fleet.deliveryResult(id, 'delivered', null, 'pilot')", ident)
            fixture['board'](page, rows)
            expect(bubbles).to_have_count(3)
            for index, count in enumerate(counts):
                expect(bubbles.nth(index).locator('.delivery-tag')).to_have_count(count)
        expect(page.locator('#chatLog .bubble[data-id^="say-"]')).to_have_count(0)
        assert not errors, errors
    finally:
        page.context.close()

    events = [dict(id=ident, to='pilot', status='delivered', source='client', at=index)
              for index, ident in enumerate((first, second), 1)]
    history = projected_history(source, rows, events)
    reopened, errors = fixture['open_client'](browser, lang, roster)
    try:
        fixture['board'](reopened, history)
        bubbles = reopened.locator('#chatLog .bubble[data-id^="chat-"]')
        expect(bubbles.locator('.b-text')).to_have_text([text] * 3)
        expect(bubbles.first.locator('.delivery-tag')).to_have_count(0)
        for index in (1, 2):
            tag = bubbles.nth(index).locator('.delivery-tag')
            expect(tag).to_have_text(badge)
            expect(tag).to_be_visible()
        expect(reopened.locator('#chatLog .bubble[data-id^="say-"], .pp-plane')).to_have_count(0)
        assert fixture['sends'](reopened) == []
        assert not errors, errors
    finally:
        reopened.context.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lang', choices=['zh', 'en'])
    parser.add_argument('--project-from', type=Path, help='Use the board code from this source tree')
    args = parser.parse_args()
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        for lang in (args.lang,) if args.lang else ('zh', 'en'):
            check(browser, lang, args.project_from)
            print(f'{lang}: identical sends keep independent receipts; both history badges visible after reopening')
